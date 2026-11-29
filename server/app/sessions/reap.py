"""The server's own ends of a session: the reaper's re-check, and the fill job record of an end
that runs no check.

The reaper's re-check. The sweep judges a session idle, then cancels its fill job and closes it
later, in a worker thread. Meanwhile its holder may release it and another client acquire it. So,
under the pool's lock, before the cancel and again in the close, the reaper acts only if the
session still holds the lease it judged idle, or is still unleased and idle; otherwise it skips the
session this sweep. The close's record is then bound to the judged lease only. In both, the session
must not have been used since the judgment (its activity time): a holder who came back keeps its
session and its new job, and the reason "idle for over N s" stays true."""

from __future__ import annotations

from typing import Any, Dict, Optional

from server.app.fill import fill_rows
from server.app.fill.fill_ends import StoppedBy
from server.app.memory.prover_judge import Verdict


def judged(session: Any, lease: Optional[str], bound: float, seen: float) -> bool:
    """True while ``session`` is as the reaper judged it: holding ``lease``, or unleased (``lease``
    None) and idle for over ``bound`` seconds, and not used since the judgment (its activity time
    is still ``seen``)."""
    if getattr(session, "last_activity", None) != seen:
        return False  # used since the judgment
    if lease is not None:
        return bool(session.leased) and session.lease_id == lease
    return not session.leased and session.is_idle(bound)


def still_judged(manager: Any, sid: Any, lease: Optional[str], bound: float, seen: float) -> bool:
    """The re-check before the cancel, under the pool's lock."""
    with manager._lock:  # pylint: disable=protected-access
        session = manager._lru.get(sid)  # pylint: disable=protected-access
        return session is not None and judged(session, lease, bound, seen)


def ended_job(
    manager: Any, sid: Any, why: str, verdict: Optional[Verdict] = None
) -> Dict[str, Any]:
    """The ``extra`` of an end that leaves no job to read (a discard, a gateway restart, the
    reaper): the session's fill job's last state as ``fill_job``, as ``fill_rows.ended_record``
    gives it, or nothing without a job. Read before the end forgets the job;
    the caller binds the record to the session's lease (the reaper's close re-checks the judged
    lease under the pool's lock, ``judged``). ``verdict``: the judged end of the session's
    prover or gateway; a memory end marks a running job ``memory_error`` first
    (``FillJobs.mark_job_memory_error``), so its record says so."""
    job = manager.fill.fill_status(sid)
    if job is None:
        return {}
    if verdict is not None and verdict.stopped_by == StoppedBy.MEMORY_ERROR.value:
        manager.fill.mark_job_memory_error(sid, verdict)
        job = manager.fill.fill_status(sid) or job
    running = job.get("status") in ("queued", "running")  # a finished job's record says the
    # gone session's document holds no patched_text
    return {"fill_job": fill_rows.ended_record(job, f"the job stopped: {why}" if running else why)}
