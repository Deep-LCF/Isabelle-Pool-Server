"""The loop every runner's ``main`` runs (decision 9): the preflight (``common.preflight``: the
run does not start against a wrong setup), a run folder with its manifest (``common.rundir``),
then each problem x repeat, each attempt writing into the run folder.

An attempt is ``attempt(problem, repeat, results_path)``: the runner's ``run_attempt``. It writes
its final file and log beside ``results_path`` (the run folder). An attempt that raises before
its own handler is recorded here as setup failed (decision 9, re-audit EVAL2-2). An
``ArbiterStop`` ends the run: the manifest says ``stopped``, with the reason, and the attempt
being scored is kept as unscored (``pending.jsonl``).

``--resume <run_id>`` continues a run in its own folder: the preflight runs again, the run is
refused when the server's facts or the config differ from the manifest's (unless
``--allow-changed``), the unscored attempts are scored first, and then only the attempts with no
row run. A scored row is never scored again."""
from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import arbiter, preflight, rundir
from .attempt_end import finish_attempt
from .metrics import AttemptResult, append_result, load_results, write_pending, PENDING

Attempt = Callable[[Any, int, Path], Awaitable[None]]


def add_run_args(parser: argparse.ArgumentParser) -> None:
    """The run options every runner takes."""
    parser.add_argument("--resume", metavar="RUN_ID", default=None,
                        help="continue the run RUN_ID in its folder: score its unscored "
                             "attempts, then run only the attempts not yet run")
    parser.add_argument("--allow-changed", action="store_true",
                        help="with --resume: resume although the arbiter server's facts or the "
                             "config differ from the run's manifest (recorded in it)")


class _AppendLog:
    """The attempt's session log, reopened to append the verdict given on resume."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")  # pylint: disable=consider-using-with

    def log_text(self, label: str, text: str) -> None:
        self._fh.write(f"[{rundir.now_iso()}] {label} (on resume)\n    {text}\n{'-' * 72}\n\n")

    def close(self) -> None:
        self._fh.close()


async def score_pending(run: rundir.Run, problems: list[Any], gym_url: str) -> None:
    """Score each attempt a stop left unscored, once. A new stop keeps it unscored."""
    rows = load_results(run.dir / PENDING)
    by_name = {p.name: p for p in problems}
    kept = [r for r in rows if r.problem not in by_name]  # problems no longer selected: kept
    todo = [r for r in rows if r.problem in by_name]
    for i, k in enumerate(todo):
        print(f"scoring the unscored attempt {k.problem} rep{k.repeat} of run {run.run_id}")
        # it leaves pending.jsonl; a new stop puts it back (finish_attempt)
        write_pending(run.results_path, kept + todo[i + 1:])
        k.recorded_at = None
        final = run.dir / f"{k.problem}_rep{k.repeat}.thy"
        await finish_attempt(k, by_name[k.problem], final, gym_url=gym_url,
                             logger=_AppendLog(run.dir / "logs" / f"{k.problem}_rep{k.repeat}.log"),
                             results_path=run.results_path, agent_ran=True,
                             check=arbiter.check, record_verdict=arbiter.record_verdict)


def done_pairs(run: rundir.Run) -> set[tuple[str, int]]:
    """The attempts the run already has: a row (scored, no verdict or setup failed) or an
    unscored attempt."""
    rows = load_results(run.results_path) + load_results(run.dir / PENDING)
    return {(r.problem, r.repeat) for r in rows}


async def drive(  # pylint: disable=too-many-arguments,too-many-locals
    *,
    system: str,
    variant: str | None,
    prompt: str | None,
    cfg: Any,
    problems: list[Any],
    repeats: int,
    attempt: Attempt,
    resume: str | None = None,
    allow_changed: bool = False,
) -> rundir.Run:
    """Run every problem x repeat into a new run folder (or, with ``resume``, the missing ones
    into that run's folder); returns the run. A refused preflight or resume raises
    ``PreflightRefused`` before anything runs."""
    pre = await preflight.run_preflight(cfg.arbiter_gym_url, problems)
    config = rundir.config_facts(cfg, system=system, variant=variant, prompt=prompt,
                                 problems=problems, repeats=repeats)
    base = rundir.run_base(cfg.paths.runs_dir, system, variant)
    facts = {k: pre[k] for k in ("probes", "skipped", "light_host")}
    if resume:
        run = rundir.reopen_run(base, resume, config=config, server=pre["server"],
                                allow_changed=allow_changed, argv=sys.argv)
        run.manifest["resumes"][-1]["preflight"] = facts
        print(f"resuming run {run.run_id}: {run.dir}")
    else:
        run = rundir.create_run(base, system=system, variant=variant, config=config,
                                server=pre["server"], argv=sys.argv)
        run.manifest["preflight"] = facts
        print(f"run {run.run_id}: {run.dir}")
    run.save()
    try:
        with rundir.recording(run):
            await score_pending(run, problems, cfg.arbiter_gym_url)
            done = done_pairs(run)
            for problem in problems:
                for repeat in range(repeats):
                    if (problem.name, repeat) in done:
                        continue  # never run, nor scored, twice
                    await _one(attempt, problem, repeat, run, cfg, system, variant)
    except arbiter.ArbiterStop:
        print(f"\nrun {run.run_id} stopped; the attempt being scored is kept as unscored. Fix "
              f"the cause below, then continue the run with --resume {run.run_id}.",
              file=sys.stderr)
        raise
    return run


async def _one(attempt: Attempt, problem: Any, repeat: int, run: rundir.Run, cfg: Any,
               system: str, variant: str | None) -> None:
    try:
        await attempt(problem, repeat, run.results_path)
    except Exception as e:  # pylint: disable=broad-exception-caught
        traceback.print_exc()
        print(f"FAILED {problem.name} rep{repeat}: {e}")
        append_result(run.results_path, AttemptResult(
            system=system, problem=problem.name, repeat=repeat,
            model_id=cfg.model.model_id, model_provider=cfg.model.provider,
            model_temperature=cfg.model.temperature,
            variant=variant or "baseline", error=str(e),
            setup_failed=True,  # before the attempt's own handler: no agent round
        ))
