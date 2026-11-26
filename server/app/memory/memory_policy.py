"""Memory policy shared by the session manager: capacity sanity checks and the
admission check for non-session work (big-step and heap-pool `isabelle build`).

Mixed into ``SessionManager`` (server/app/services/session_manager.py) like
``SessionManagerHelpersMixin``; every method reads ``self.memory`` /
``self.memory_management_enabled`` / ``self.pool_size`` created in
``SessionManager.__init__``. Split off the manager by size under the former 600-line gate (removed
2026-11-25); the restructure moves it into the memory package.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from server.app.core import metrics
from server.app.core.config import Memory, Server
from server.app.core.logging import get_logger
from server.app.errors import MemoryPressure
from server.app.services import reap
from server.app.gateway.repl_backend_gateway import ReplBackendGatewayProcess, exit_cause
from server.app.memory import memory_hooks, memory_plan, prover_records, safety_net
from server.app.memory.memory_error import facts_now
from server.app.memory.prover_judge import Facts, Trigger, judge
from server.app.smallstep.session_ops import mid_operation
from server.app.memory.session_memory import refresh_memory
from server.app.memory.memory_monitor import (
    SOURCE_FALLBACK,
    MemoryMonitor,
    MemorySnapshot,
    rss_tree,
)

logger = get_logger(__name__)


def _mb(value: Optional[int]) -> Optional[float]:
    return None if value is None else round(value / (1024.0 * 1024.0), 1)


def session_facts_row(session: Any, now: float) -> Dict[str, Any]:
    """One session as the memory facts show it: the fields the public listing
    already exposes plus memory. NEVER the lease id (an ownership proof)."""
    return {
        "session_id": str(session.session_id),
        "label": getattr(session, "label", None),
        "task_group": getattr(session, "task_group", None),
        "field": getattr(session, "field", None),
        "leased": bool(session.leased),
        "in_use": bool(session.in_use),
        "idle_s": round(max(0.0, now - float(session.last_activity)), 1),
        "rss_mb": _mb(getattr(session, "rss_bytes", None)),
        "heap_mb": _mb(getattr(session, "heap_bytes", None)),
        "sledgehammer_mb": _mb(getattr(session, "sledgehammer_rss_bytes", 0) or 0)
        or 0.0,
        "sledgehammer_shared_with": int(
            getattr(session, "sledgehammer_shared_with", 0) or 0
        ),
        "background_since": getattr(session, "background_since", None),  # SRV-23 (C4)
    }


def _capped(rows: List[Dict[str, Any]], cap: int) -> Tuple[List[Dict[str, Any]], bool]:
    rows = sorted(rows, key=lambda r: r.get("rss_mb") or 0.0, reverse=True)
    return rows[:cap], len(rows) > cap


# Why ``discard_dead`` ended a session, for its next caller (caller-reporting G22).
ENDED_WHY = {
    "prover_died": "its prover process died (error_kind prover_died), so the server discarded it",
    "session_poisoned": ("its state became unknown (error_kind session_poisoned: a backend "
                         "connection failed, or a rollback or reset failed), so the server "
                         "discarded it"),
}


def gateway_end_why(manager: Any) -> Optional[str]:
    """The gateway's end, when its process has exited (``exit_cause``): a call whose state became
    unknown then lost its session to the gateway, not to its own prover."""
    gw = manager.gateway
    if gw is None or not gw.has_terminated():
        return None
    return (f"its gateway ended ({exit_cause(gw.process.returncode)}), and every session on it "
            "ended")


class MemoryPolicyMixin:
    """Capacity warnings, memory facts and build admission on top of
    ``MemoryMonitor``."""

    memory: MemoryMonitor
    gateway: Optional[ReplBackendGatewayProcess]  # SessionManager.__init__
    memory_management_enabled: bool
    pool_size: int
    _lru: Any
    _lock: threading.Lock
    build_verifier: Any
    heap_pool: Any = None  # set by the app lifespan (builds-in-flight facts)
    creates_in_flight: int = 0  # backends being created right now (the pool's count)
    # build_admit's lock, with the event loop it belongs to (isolation B9)
    _build_admission: Optional[Tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = None
    # the threads build_admit's checks run on, made at the first check (round 2 E1)
    _admission_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None

    def admission_facts(self, snapshot: MemorySnapshot, field: Optional[str] = None) -> Dict[str, Any]:
        """Whether a new session would be admitted now, for the default field and ``field`` if
        asked, and whether a build would: ``admit`` and ``reason`` (``pool_full``, ``host_floor``
        or ``memory``; None when admitted), read from this reading alone, closing nothing
        (``memory_plan.refusal_reason``). Facts, no advice: a create decides on its own fresh
        reading, and when that refuses it runs the relief first (``memory_plan.relieve``)."""
        on = self.memory_management_enabled
        reason = memory_plan.refusal_reason(self, snapshot)
        fields = sorted({Server.DEFAULT_FIELD, *([field] if field else [])})
        build_ok = (not on) or self.admits_build(snapshot)
        return {
            "enforced": on,
            "sessions": {f: {"admit": reason is None, "reason": reason} for f in fields},
            "build": {"admit": build_ok, "reason": None if build_ok else memory_plan.REFUSED_MEMORY},
        }

    def admits_build(self, snapshot: MemorySnapshot) -> bool:
        """The admission rule for one more `isabelle build` process: the fresh reading alone."""
        return self.memory.can_admit(snapshot)

    # ----- size-aware eviction (batch 3) -------------------------------------
    def discard_dead(self, session_id: Any, reason: str = "prover_died",
                     idle_only: bool = False) -> bool:
        """Remove a session whose ML process is gone (plan-review B2).

        Marking it CLOSED is not enough: a CLOSED session left in the LRU is
        skipped by the sweep, refused by close_session, keeps its lease and its
        pool slot. Pops under the lock, closes outside it (best effort — the
        backend has nothing to talk to), counts the eviction. Returns False
        when the id is unknown (already gone), or with ``idle_only`` (the sweep) when an
        operation runs on it: its request's own dead-prover check judges it (SRV-34).

        A dead prover's ``why`` is the judge's, from its records (``memory_hooks.record_of``: read
        by the call's hooks, else here, before the close); a prover that died of memory marks its
        fill job's end ``memory_error`` (``mark_job_memory_error``), and every caller's next 404
        carries the judge's fields. A session whose state became unknown while its gateway's
        process had ended is the gateway's end."""
        why = ENDED_WHY.get(reason, f"the server discarded it ({reason})")
        verdict = None
        if reason == "prover_died":
            with self._lock:
                held = self._lru.get(session_id)
            if held is not None and not (idle_only and mid_operation(held)):
                record = memory_hooks.record_of(held, self)
                memory = facts_now(self)
                verdict = judge(record, Trigger(what="the server's sweep",
                                                ran=record.window is not None),
                                Facts(tier=memory.get("state"), memory=memory))
                why = verdict.why
        elif reason == "session_poisoned":
            why = gateway_end_why(self) or why
        with self._lock:
            held = self._lru.get(session_id)
            if held is None or (idle_only and mid_operation(held)):
                return False
            if verdict is not None and verdict.stopped_by == "memory_error" and hasattr(
                    self, "mark_job_memory_error"):
                self.mark_job_memory_error(session_id, verdict)  # before its record is read
            # its fill job's last state outlives it (G18), read before the end forgets the job;
            extra = reap.ended_job(self, session_id, why)  # no final check ran (A1, FILL4-1)
            session = self._lru.pop(session_id)
            if hasattr(self, "note_ended"):  # its next caller learns why (G22); the job stops and
                # is forgotten there (B2, J-N2); the job goes to the holder's lease only (J11b)
                facts = {**verdict.fields(), "call_ran": False} if verdict is not None else None
                self.note_ended(session_id, why, getattr(session, "lease_id", None), facts=facts,
                                **extra)
            else:  # a manager without the ended record still stops and forgets the job
                for end_job in ("cancel_job_nowait", "forget_job"):
                    getattr(self, end_job, lambda _sid: None)(session_id)
        logger.error(
            "discarding dead session session_id=%s reason=%s pid=%s",
            session_id,
            reason,
            getattr(session, "ml_pid", None),
        )
        try:
            session.close()
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning("close of dead session %s raised (ignored)", session_id)
        metrics.sessions_evicted.labels(reason).inc()
        metrics.memory_failures.labels(reason).inc()
        return True

    def sample_sessions_rss(self, now: Optional[float] = None) -> Dict[str, int]:
        """Sweep-side attribution: every session's pid (while unknown) and heap figures read
        from the JVM (``refresh_memory``), then one /proc scan for every session with a known
        pid; a pid that vanished means the prover died -> discard_dead."""
        now = time.time() if now is None else now
        with self._lock:
            every = list(self._lru.values())
        for session in every:
            if mid_operation(session):  # a reset may be replacing its prover: its request reads
                continue                # the new prover's pid and heap after the operation
            try:
                refresh_memory(session, now)
            except Exception:  # pylint: disable=broad-exception-caught  # never fails the sweep
                logger.exception("memory read failed session_id=%s", getattr(session, "session_id", "?"))
        with self._lock:
            pairs = [
                (sid, s) for sid, s in self._lru.items() if getattr(s, "ml_pid", None)
            ]
        scanned = {sid: s.ml_pid for sid, s in pairs}  # the pids the /proc scan looks at
        tree = rss_tree(set(scanned.values()))
        oom = prover_records.oom_count(self)  # the count of this sweep's sightings
        dead = []
        for sid, session in pairs:
            if mid_operation(session):  # a reset replaces the prover (a parked step runs none),
                continue  # so its old pid is gone (SRV-34); the request's own check judges it
            if session.ml_pid is None or session.ml_pid != scanned[sid]:
                continue  # a reset began and ended inside the scan (reviewer C): next sweep
            rss = tree.get(scanned[sid])
            # prover_alive is start-time aware: a reused pid is NOT the session's poly.
            if rss is None or session.prover_alive() is False:
                dead.append(sid)
            else:
                session.set_rss(rss, now)
                memory_hooks.seen_alive(session, self, oom)
        dead = [sid for sid in dead if self.discard_dead(sid, idle_only=True)]
        return {"sampled": len(pairs) - len(dead), "dead": len(dead)}

    @staticmethod
    def rss_totals(sessions: List[Any]) -> Dict[str, float]:
        """Pool RSS totals in MB, split by lease state (metrics S5)."""
        leased = unleased = 0
        for s in sessions:
            rss = getattr(s, "rss_bytes", None) or 0
            if s.leased:
                leased += rss
            else:
                unleased += rss
        return {
            "sessions_rss_mb": _mb(leased + unleased) or 0.0,
            "sessions_rss_leased_mb": _mb(leased) or 0.0,
            "sessions_rss_unleased_mb": _mb(unleased) or 0.0,
        }

    def builds_in_flight(self) -> Dict[str, int]:
        """Running big-step builds and heap builds (facts + reservations)."""
        heap = 0
        pool = getattr(self, "heap_pool", None)
        if pool is not None:
            try:
                heap = sum(1 for e in pool.list() if e.get("status") == "building")
            except Exception:  # pylint: disable=broad-exception-caught
                heap = 0
        return {
            "bigstep": int(getattr(self.build_verifier, "inflight", 0)),
            "heap": heap,
        }

    def memory_facts(
        self, snapshot: Optional[MemorySnapshot] = None, include_sessions: bool = True,
        field: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The structured facts behind a memory 503 and ``GET /api/v1/memory``
        (plan §3.1): snapshot + tier, builds in flight, and the pool's sessions
        split into ``evictable`` (idle, unleased — the server may reclaim them)
        and ``leased`` (client-owned — never evicted, only reported), each
        capped at Memory.FACTS_LIST_CAP by RSS. Facts only, no advice.

        Takes ``_lock`` (non-reentrant): NEVER call while holding it — compute
        under the lock, call this outside (review a96f76d S2)."""
        snap = snapshot if snapshot is not None else self.memory.read()
        now = time.time()
        facts: Dict[str, Any] = {
            "state": self.memory.state_for(snap),
            "memory": {
                "used_mb": round(snap.used_mb, 1),
                "limit_mb": round(snap.limit_mb, 1),
                "available_mb": round(snap.available_mb, 1),
                "pressure_pct": round(snap.pressure_pct, 1),
                "source": snap.source,
            },
            "builds_in_flight": self.builds_in_flight(),
            "sledgehammer_inflight": int(metrics.sledgehammer_inflight_value()),
            "external_pressure": snap.external_pressure,
            "host_available_mb": _mb(snap.host_available_bytes),
            "host_others_used_mb": _mb(snap.host_others_used_bytes),
        }
        if include_sessions:
            with self._lock:
                sessions = list(self._lru.values())
            rows = [session_facts_row(s, now) for s in sessions]
            evictable, ev_cut = _capped(
                [r for r in rows if not r["leased"] and not r["in_use"]],
                Memory.FACTS_LIST_CAP,
            )
            leased, le_cut = _capped(
                [r for r in rows if r["leased"]], Memory.FACTS_LIST_CAP
            )
            facts.update(
                evictable=evictable,
                evictable_truncated=ev_cut,
                leased=leased,
                leased_truncated=le_cut,
            )
        facts["admission"] = self.admission_facts(snap, field)
        # the last relief that stopped because a close failed to stop its prover (M2)
        facts["relief_stopped"] = safety_net.latest("relief_stopped")
        oom = getattr(self.memory, "oom_kills", None)  # the OOM-kill baseline, where readable
        seen = oom() if callable(oom) else None
        if seen is not None:
            self._oom_kills_seen = seen  # memory_error._oom_rose compares with it
        return facts

    def create_refused(self, where: str, snap: MemorySnapshot) -> MemoryPressure:
        """The 503 for a session create/acquire the gate refused."""
        metrics.pool_exhausted.labels("memory").inc()
        facts = self.memory_facts(snap)
        return MemoryPressure(
            f"{where}: cannot create session: memory pressure too high "
            f"({snap.pressure_pct:.0f}%, {snap.available_mb:.0f}MB available) "
            f"after closing the idle sessions it could; nothing was created. Whether a retry helps is "
            f"unknown: the caller decides from these facts (or raises the container memory "
            f"limit / ISABELLE_MEMORY_PRESSURE_THRESHOLD).",
            facts=facts,
        )

    def log_capacity_warnings(
        self, snapshot: Optional[MemorySnapshot] = None
    ) -> List[str]:
        """Log (and return) configuration warnings against the memory limit.

        Checked once at startup: an ML heap cap that lets two processes exceed the
        limit together, a warning threshold not below the pressure threshold, and a
        monitor that cannot measure anything (the gate would be inert). No session
        size is estimated: admission reads the memory.
        Never raises — a warning must not stop the server.
        """
        warnings: List[str] = []
        try:
            snap = snapshot if snapshot is not None else self.memory.read()
        except Exception:  # pylint: disable=broad-exception-caught
            # never stop startup
            logger.exception("capacity check could not read memory")
            return warnings
        limit_mb = snap.limit_mb
        if Memory.ML_MAXHEAP_MB > limit_mb / 2:
            warnings.append(
                f"ISABELLE_ML_MAXHEAP_MB={Memory.ML_MAXHEAP_MB} is more than half the "
                f"memory limit ({limit_mb:.0f}MB): two ML processes at the cap can exceed "
                f"the limit together"
            )
        if Memory.WARNING_THRESHOLD >= Memory.PRESSURE_THRESHOLD:
            warnings.append(
                f"ISABELLE_MEMORY_WARNING_THRESHOLD={Memory.WARNING_THRESHOLD} is not below "
                f"ISABELLE_MEMORY_PRESSURE_THRESHOLD={Memory.PRESSURE_THRESHOLD}: the "
                f"'warning' tier can never be reported"
            )
        if self.memory_management_enabled and snap.source == SOURCE_FALLBACK:
            warnings.append(
                "memory management is enabled but neither cgroup accounting nor "
                "/proc/meminfo is readable: memory_used_mb reads 0 and the admission "
                "gate never fires on this host"
            )
        for text in warnings:
            logger.warning("capacity check: %s", text)
        return warnings

    def require_memory_for_build(self, kind: str) -> None:
        """Refuse a new `isabelle build` (big-step verification or heap build) when a fresh
        reading refuses (the admission rule, nothing estimated; the builds' own slots bound how
        many run). Idle sessions are NOT closed for a build (a build is transient). Raises
        ``MemoryPressure`` -> HTTP 503 with the facts."""
        if not self.memory_management_enabled:
            return
        snap = self.memory.read()
        if self.admits_build(snap):
            return
        metrics.pool_exhausted.labels("memory_build").inc()
        facts = self.memory_facts(snap)
        raise MemoryPressure(
            f"cannot start {kind} build: memory pressure too high "
            f"({snap.pressure_pct:.0f}%, {snap.available_mb:.0f}MB available); nothing was "
            f"built. Whether a retry helps is unknown: the caller decides from these facts "
            f"(closing idle sessions frees memory; or raise the container memory limit / "
            f"ISABELLE_MEMORY_PRESSURE_THRESHOLD).",
            facts=facts,
        )

    def _admission_executor(self) -> concurrent.futures.ThreadPoolExecutor:
        """The threads the build admission checks run on, apart from the default pool: that
        pool runs every session operation, and a full one held a check past the request's
        deadline with the build slot and the admission lock held (isolation round 2 E1,
        BIG-2). Two threads: the checks run one at a time (the admission lock); the second
        thread serves the next check while an abandoned one still reads."""
        if self._admission_pool is None:
            self._admission_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="ips-build-admit")
        return self._admission_pool

    async def build_admit(self, kind: str, within: Optional[float] = None) -> None:
        """Async form of the gate for ``BuildVerifier.verify(admit=...)`` and
        ``HeapPool.build(admit=...)``: runs the file reads off the event loop
        (Bug 16 rule), on the admission threads (``_admission_executor``). One check
        at a time, server-wide (isolation B9, P5): its caller counts its build
        (``BuildVerifier.inflight``, a heap entry's ``building``) as soon as this
        returns, with no await between, so the next check counts it and two builds
        never pass on the same room.

        ``within`` (seconds; big-step passes what is left of the request's timeout)
        bounds the wait for the admission lock and the check together: past it this
        raises ``asyncio.TimeoutError`` and admits nothing (round 2 E1, BIG-2). Heap
        builds pass none (no request timeout). The bound is set on the lock wait and on
        the check's future, never on this coroutine as a whole, so the return to the
        caller stays in its task (a wrapping task let the next check run first)."""
        loop = asyncio.get_running_loop()
        held = self._build_admission
        if held is None or held[0] is not loop:  # one lock per event loop (tests run several)
            held = self._build_admission = (loop, asyncio.Lock())
        deadline = None if within is None else loop.time() + within

        async def bounded(aw: Any) -> Any:
            if deadline is None:
                return await aw
            return await asyncio.wait_for(aw, max(0.0, deadline - loop.time()))

        await bounded(held[1].acquire())
        try:  # the request's log context goes with the check, as asyncio.to_thread did
            await bounded(loop.run_in_executor(self._admission_executor(),
                                               contextvars.copy_context().run,
                                               self.require_memory_for_build, kind))
        finally:
            held[1].release()
