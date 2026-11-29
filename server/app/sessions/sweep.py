"""The pool's sweep (``SessionManager.sweep``): every ``cleanup_interval`` (shorter at warning
and critical), the gateway's recovery, the death scan, the idle and abandoned-lease reap, the
kept-run bound, the OOM ranking, the memory relief and the orphan backend reaper, each blocking
step in a worker thread.
"""

# pylint: disable=protected-access  # the pool's registry and lock: this module is part of the pool
from __future__ import annotations

import asyncio
import functools
import time
import uuid
from typing import TYPE_CHECKING, Any, List, Optional, Tuple

from server.app.core import metrics
from server.app.core.config import Memory
from server.app.core.logging import get_logger
from server.app.fill.fill_ends import StoppedBy
from server.app.gateway.backend_waits import discard_if_poisoned, discard_state_unknown
from server.app.memory import memory_plan, oom_ranking
from server.app.sessions import reap
from server.app.smallstep import kept_runs, session_ops
from server.app.smallstep.internal_models import SessionStatus

if TYPE_CHECKING:
    from server.app.sessions.session_manager import SessionManager

logger = get_logger(__name__)


class Sweep:
    """The pool's periodic sweep (see the module docstring)."""

    def __init__(self, pool: "SessionManager") -> None:
        self.pool = pool
        self._task: Optional["asyncio.Task[None]"] = None

    def interval(self) -> float:
        """Tiered: the normal interval at ok/unknown, the short
        WARNING_SWEEP_INTERVAL_S while warning/critical so attribution,
        dead-prover discard and relief react faster."""
        state = self.pool.memory.last_state
        if state in ("warning", "critical"):
            return min(self.pool.cleanup_interval, Memory.WARNING_SWEEP_INTERVAL_S)
        return self.pool.cleanup_interval

    async def run(self) -> None:
        """The sweep's loop: one pass every ``interval()``; a failed pass is logged."""
        while True:
            await asyncio.sleep(self.interval())
            try:
                await self.cleanup_once()
            except Exception:  # the sweep must never die
                logger.exception("cleanup sweep failed")

    async def _stop_overdue_kept_runs(self, now: float) -> None:
        """Runs kept by an incremental document load: past the bound and idle, reset; a
        reset that finds the session poisoned discards it."""
        with self.pool._lock:
            overdue = [
                s
                for s in self.pool._lru.values()
                if s.status != SessionStatus.CLOSED and kept_runs.overdue(s, now)
            ]
        for session in overdue:
            if session_ops.busy(session):
                continue  # an operation runs on it: the next sweep looks again
            try:
                await session_ops.run_op(
                    session, functools.partial(kept_runs.stop_kept_run, session), wait_s=1.0
                )
            except Exception as exc:  # the sweep must never die (SessionBusyError included)
                if await asyncio.to_thread(
                    discard_if_poisoned, exc, session, self.pool, "kept-run reset"
                ):
                    continue  # state unknown: discarded, not retried every sweep
                logger.exception("stopping a kept run failed session_id=%s", session.session_id)

    async def cleanup_once(self) -> List[uuid.UUID]:
        """One idle/abandoned-lease sweep + memory relief + gateway recovery.

        EVERY blocking step runs in a worker thread (``asyncio.to_thread``): close, relief,
        liveness probe, gateway recovery; inline they would freeze the event loop,
        ``/healthz`` included. A judged session is re-judged under the pool's lock before its
        cancel and in its close (``reap``). Returns the ids that were closed (for
        tests/diagnostics).
        """
        # The gateway first: a gateway that died ends every session on it, each told with the
        # gateway's cause before any of its provers is judged; then the pool is empty.
        if self.pool.gateway is not None and not await asyncio.to_thread(
            self.pool.gateway_life.alive
        ):
            logger.error("cleanup detected dead gateway; recovering")
            try:
                await asyncio.to_thread(self.pool.gateway_life.ensure)
            except Exception:
                logger.exception("background gateway recovery failed")
            return []

        # The death scan next: a dead prover is told as its end, never reaped as idle nor reset
        # as a kept run with a false reason (one scan of the process table for the known pids;
        # attribution too).
        try:
            await asyncio.to_thread(self.pool.memory_policy.sample_sessions_rss)
        except Exception:  # the sweep must never die
            logger.exception("rss sampling failed")

        now = time.time()
        to_close: List[Tuple[uuid.UUID, str, Optional[str], float, float]] = []  # why, the judgment
        poisoned: List[Any] = []

        with self.pool._lock:
            for sid, session in list(self.pool._lru.items()):
                if session.status == SessionStatus.CLOSED:
                    continue
                if (
                    getattr(session, "poisoned", False)
                    and not session.leased
                    and not session.in_use
                ):
                    poisoned.append(session)  # released while poisoned: its state is unknown
                    continue
                if session.leased:
                    if session.is_idle(self.pool.max_lease_age, now=now):
                        logger.warning(
                            "force-closing abandoned leased session "
                            "session_id=%s lease_id=%s idle_for=%.0fs",
                            sid,
                            session.lease_id,
                            now - session.last_activity,
                        )
                        to_close.append(
                            (
                                sid,
                                f"its lease was idle for over {self.pool.max_lease_age:.0f} s "
                                "(ISABELLE_MAX_LEASE_AGE), so the server closed it",
                                session.lease_id,
                                self.pool.max_lease_age,
                                session.last_activity,
                            )
                        )
                    continue
                if session.is_idle(self.pool.idle_timeout, now=now):
                    to_close.append(
                        (
                            sid,
                            f"it was idle for over {self.pool.idle_timeout:.0f} s "
                            "(ISABELLE_IDLE_TIMEOUT), so the server closed it",
                            None,
                            self.pool.idle_timeout,
                            session.last_activity,
                        )
                    )

        closed: List[uuid.UUID] = []
        for sid, why, lease, bound, seen in to_close:
            if not reap.still_judged(self.pool, sid, lease, bound, seen):  # taken or used since
                continue
            logger.info("closing idle session session_id=%s", sid)
            try:
                # a reaped lease takes its fill job with it
                if await self.pool.fill.cancel_job(sid, stopped_by=StoppedBy.REAP):  # its own end
                    with self.pool._lock:  # the stopped job's last step is no use by the holder
                        seen = getattr(self.pool._lru.get(sid), "last_activity", seen)
                extra = reap.ended_job(self.pool, sid, why)  # its last state rides on the holder's
                # 404, as a discard's does
                if not await asyncio.to_thread(  # re-judged under the pool's lock
                    self.pool.close_session,
                    sid,
                    require_lease=False,
                    reason=why,
                    still=functools.partial(reap.judged, lease=lease, bound=bound, seen=seen),
                    **extra,
                ):
                    continue
                metrics.sessions_evicted.labels("idle").inc()
                closed.append(sid)
            except Exception:
                logger.exception("failed to close idle session session_id=%s", sid)

        for session in poisoned:
            await asyncio.to_thread(
                discard_state_unknown, session, self.pool, "poisoned and released"
            )

        await self._stop_overdue_kept_runs(now)
        # The kernel's ranking follows the relief's order (docs/MEMORY.md §9): every session by
        # its state, the gateway's other provers and solvers. Best effort; never raises.
        await asyncio.to_thread(oom_ranking.rank_pool, self.pool)
        # The tier, read here whatever the setting: the sweep's interval follows it; only the
        # relief depends on memory management, and it reads again. Never raises.
        try:
            await asyncio.to_thread(self.pool.memory.read)
        except Exception:  # the sweep must never die
            logger.exception("memory read in the sweep failed")
        # The relief: reclaim idle sessions if the container is under memory pressure,
        # independent of the idle-timeout sweep above.
        # The one relief procedure a create runs too (``memory_plan.relieve``: idle sessions with
        # no lease closed one at a time, the largest first, a fresh reading after each, until the
        # reading admits); skipped while another relief or admission runs. Leased sessions are
        # never touched.
        if self.pool.memory_management_enabled and not self.pool.memory.can_admit():
            await asyncio.to_thread(
                memory_plan.relieve_unless_running, self.pool, "Sweep.cleanup_once", "sweep"
            )

        if self.pool.gateway is not None:
            # Backstop, only on a gateway that just answered the liveness probe
            # (the reaper's own calls are time-bounded too): stop every JVM backend
            # (and its prover) that no registered session or creation in flight
            # owns (backend_reaper.py).
            await asyncio.to_thread(self.pool.reaper.reap_orphan_backends)
        return closed

    def start(self) -> None:
        """Start the sweep's loop as a task on the running event loop (once)."""
        if self._task is None:
            logger.info("starting idle session cleanup task")
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Cancel the sweep's task and wait for it (the pool's shutdown)."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("error awaiting cancelled cleanup task")
            self._task = None
