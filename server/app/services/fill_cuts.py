"""Work of a fill job left untried, and the end that closes its rows (moved out of fill_stages.py
at its 600-line cap, fifth fix round; fill_stages re-exports every name): the job's budget
(``past_deadline``), why work was cut (``cut_why``), and the closing of the rows with their status
(``close_rows``)."""

from __future__ import annotations

import time
from typing import Any, Optional

from server.app.services import fill_checks
from server.app.services.fill_splits import DEADLINE, OUTCOME_SKIPPED, STAGE_SPLIT, reclose


def past_deadline(job: Any) -> bool:
    """The job's ``max_total_s`` has run out: no step, probe or reload starts now (verify J12)."""
    return bool(time.time() - job.created_at > job.max_total_s)


def cut_why(job: Any) -> Optional[str]:
    """Why work of the job was left untried: its error, a cancel, the budget; None when nothing
    cut it."""
    if job.error:
        return f"the job stopped ({job.error})"
    return "the job was cancelled" if job.cancelled else DEADLINE if past_deadline(job) else None


def close_rows(job: Any, why: Optional[str] = None) -> None:
    """End a fill job: its status, and a reason on every row that was not tried (caller-reporting
    G19, G30). A job stopped by a lost session, or one whose split-pass reload failed (IR-61),
    ends ``error``; one its caller cancelled, ``cancelled``; else ``done``."""
    if why is None and not getattr(job, "stopping", False):  # a stop sets it once its steps left
        job.status = "error" if job.error else "cancelled" if job.cancelled else "done"
    if why is None:
        why = (f"not tried: the job stopped ({job.error})" if job.error and job.cancelled
               else "cancelled before this sorry was tried" if job.cancelled else None)
    if not job.splits_closed:  # a cancel or an error came first: close each split row (FILL-1)
        for r in job.results:
            if r.stage == STAGE_SPLIT:
                reclose(job, r, cut_why(job) or "the job ended")
        job.splits_closed = True
    fill_checks.drop_unsupported(job)  # i = (a): only while the proofs it rests on stay (FILL2-10)
    for r in job.results:
        if r.outcome != OUTCOME_SKIPPED:
            continue
        if why is not None and r.reason is None:
            r.reason = why
        elif r.subgoals < 0:
            r.reason = r.reason or "max_total_s"
