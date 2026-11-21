"""The end of one attempt, the same in the four runners: its score, its row, its log.

An attempt that crashed before the agent's first round (the runner's timer never started: the
MCP server did not come up, the I/Q token was refused, the IPS session could not be made) is
**setup failed** (owner, 2026-11-21, decision 9; re-audit EVAL2-2): the arbiter is not asked,
and the row is counted apart from pass@1, as a row with no verdict is. It says nothing about
the system's proving, and its final file (if any) is not the agent's work.

Every runner deletes its final file when the attempt starts, so a final file on disk here is
always this attempt's (before, an attempt that crashed was scored from an earlier run's file:
a false "solved")."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Awaitable, Callable

from .arbiter import ArbiterStop
from .metrics import AttemptResult, append_pending, append_result

SETUP_FAILED = "setup failed before the agent's first round"


def start_final_file(final_thy_path: Path) -> None:
    """Delete the attempt's final file before the attempt's first step that can fail (re-audit
    EVAL2-2): a final file is then only ever written by this attempt."""
    Path(final_thy_path).unlink(missing_ok=True)


async def finish_attempt(  # pylint: disable=too-many-arguments
    result: AttemptResult,
    problem: Any,
    final_thy_path: Path,
    *,
    gym_url: str,
    logger: Any,
    results_path: Path,
    agent_ran: bool,
    check: Callable[..., Awaitable[dict[str, Any]]],
    record_verdict: Callable[[Any, dict[str, Any]], None],
) -> None:
    """Score the attempt, write its row, close its log.

    - ``agent_ran`` False (the timer never started): setup failed, no arbiter call.
    - A final file: the arbiter's verdict, recorded with the server's mode (``record_verdict``,
      audit F7).
    - No final file: unsolved ("no final theory file").

    ``check`` and ``record_verdict`` are the runner's own names (``common.arbiter``'s), passed in
    so that a test that replaces the runner's ``check`` replaces the one called here.
    An ``ArbiterStop`` from ``check`` passes through: the attempt gets no row in
    ``results.jsonl``; it is kept as unscored in the run's ``pending.jsonl`` (decision 9)."""
    final_thy_path = Path(final_thy_path)
    if not agent_ran:
        result.setup_failed = True
        result.arbiter_solved = False
        if result.error is None:
            result.error = SETUP_FAILED
        logger.log_text("ARBITER_VERDICT", f"not scored: {SETUP_FAILED} (counted apart)")
    elif final_thy_path.exists():
        try:
            verdict = await check(problem, final_thy_path, gym_url=gym_url)
        except ArbiterStop:
            # The run stops (the setup is wrong); this attempt is kept as unscored, with its
            # final file, and ``--resume`` scores it (decision 9). Nothing is scored now.
            result.final_thy_path = str(final_thy_path)
            append_pending(results_path, result)
            logger.log_text("ARBITER_VERDICT", "not scored: the arbiter stopped the run; the "
                            "attempt is kept as unscored (pending.jsonl): --resume scores it")
            logger.close()
            raise
        logger.log_text("ARBITER_VERDICT", (
            f"solved={verdict['solved']} "
            f"error={verdict.get('error')} "
            f"build_log={verdict.get('build_log', '')}"
        ))
        record_verdict(result, verdict)  # the score with the server's mode (audit F7)
        if not result.arbiter_solved and result.error is None:
            result.error = verdict.get("error")
    else:
        result.arbiter_solved = False
        if result.error is None:
            result.error = "no final theory file available for arbiter"
    append_result(results_path, result)
    logger.close()
    verdict_word = "setup_failed" if result.setup_failed else result.arbiter_solved
    print(f"{problem.name} rep{result.repeat}: rounds={result.rounds} wall={result.wall_s}s "
          f"tok={result.total_tokens} arbiter={verdict_word}")
