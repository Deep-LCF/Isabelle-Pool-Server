"""The loop every runner's ``main`` runs (decision 9): the preflight (``common.preflight``: the
run does not start against a wrong setup), a run folder with its manifest (``common.rundir``),
then each problem x repeat, each attempt writing into the run folder.

An attempt is ``attempt(problem, repeat, results_path)``: the runner's ``run_attempt``. It writes
its final file and log beside ``results_path`` (the run folder). An attempt that raises before
its own handler is recorded here as setup failed (decision 9, re-audit EVAL2-2). An
``ArbiterStop`` ends the run: the manifest says ``stopped``, with the reason."""
from __future__ import annotations

import sys
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import preflight, rundir
from .metrics import AttemptResult, append_result

Attempt = Callable[[Any, int, Path], Awaitable[None]]


async def drive(  # pylint: disable=too-many-arguments
    *,
    system: str,
    variant: str | None,
    prompt: str | None,
    cfg: Any,
    problems: list[Any],
    repeats: int,
    attempt: Attempt,
) -> rundir.Run:
    """Run every problem x repeat into a new run folder; returns the run. A refused preflight
    raises ``PreflightRefused`` before any folder is made."""
    pre = await preflight.run_preflight(cfg.arbiter_gym_url, problems)
    config = rundir.config_facts(cfg, system=system, variant=variant, prompt=prompt,
                                 problems=problems, repeats=repeats)
    run = rundir.create_run(rundir.run_base(cfg.paths.runs_dir, system, variant), system=system,
                            variant=variant, config=config, server=pre["server"], argv=sys.argv)
    run.manifest["preflight"] = {k: pre[k] for k in ("probes", "skipped", "light_host")}
    run.save()
    print(f"run {run.run_id}: {run.dir}")
    with rundir.recording(run):
        for problem in problems:
            for repeat in range(repeats):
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
    return run
