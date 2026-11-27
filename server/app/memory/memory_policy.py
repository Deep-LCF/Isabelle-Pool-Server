"""The pool's memory policy: capacity sanity checks, the memory facts, the sweep's death scan
and attribution, and the admission check for non-session work (big-step and heap-pool
`isabelle build`).

``MemoryPolicy`` is a component of the pool (``SessionManager.memory_policy``). It reads the
pool through ``memory_host.MemoryHost`` at call time (the monitor ``memory`` and the flag
``memory_management_enabled`` stay the pool's configuration), and it owns the state of the
admission: the lock of one admission or relief at a time (``relief_lock``), the create turn, the
build admission's lock and threads, and the OOM-kill baseline that ``memory_facts`` sets.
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
from server.app.memory import memory_hooks, memory_plan, prover_records, safety_net
from server.app.memory.memory_host import MemoryHost
from server.app.smallstep.session_ops import mid_operation
from server.app.memory.session_memory import refresh_memory
from server.app.memory.memory_monitor import (
    SOURCE_FALLBACK,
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


class MemoryPolicy:
    """Capacity warnings, memory facts and build admission on top of the pool's
    ``MemoryMonitor`` (see the module docstring)."""

    def __init__(self, host: MemoryHost) -> None:
        self.host = host
        # one admission or relief at a time (memory_plan): held by the worker thread that runs
        # it; taken before the pool's lock, never after
        self.relief_lock = threading.RLock()
        # the cgroup's OOM-kill count at the last memory facts (oom_rose compares with it)
        self.oom_kills_seen: Optional[int] = None
        # the create turn's lock and build_admit's lock, each with the event loop it belongs to
        self._create_turn: Optional[Tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = None
        self._build_admission: Optional[Tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = None
        # the threads build_admit's checks run on, made at the first check (round 2 E1)
        self._admission_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None

    def create_lock(self) -> asyncio.Lock:
        """The lock of one create at a time (``memory_plan.create_turn``), one per event loop
        (the tests run several)."""
        loop = asyncio.get_running_loop()
        held = self._create_turn
        if held is None or held[0] is not loop:
            held = self._create_turn = (loop, asyncio.Lock())
        return held[1]

    def oom_rose(self) -> bool:
        """The cgroup's OOM-kill count rose since the server last read it (``memory_facts``),
        where it can be read; else False. Blocks on a file read: a worker thread."""
        try:
            now = self.host.memory.oom_kills()
        except Exception:  # pylint: disable=broad-exception-caught
            now = None
        prev = self.oom_kills_seen
        if now is not None:
            self.oom_kills_seen = now
        return prev is not None and now is not None and now > prev

    def admission_facts(self, snapshot: MemorySnapshot, field: Optional[str] = None) -> Dict[str, Any]:
        """Whether a new session would be admitted now, for the default field and ``field`` if
        asked, and whether a build would: ``admit`` and ``reason`` (``pool_full``, ``host_floor``
        or ``memory``; None when admitted), read from this reading alone, closing nothing
        (``memory_plan.refusal_reason``). Facts, no advice: a create decides on its own fresh
        reading, and when that refuses it runs the relief first (``memory_plan.relieve``)."""
        on = self.host.memory_management_enabled
        reason = memory_plan.refusal_reason(self.host, snapshot)
        fields = sorted({Server.DEFAULT_FIELD, *([field] if field else [])})
        build_ok = (not on) or self.admits_build(snapshot)
        return {
            "enforced": on,
            "sessions": {f: {"admit": reason is None, "reason": reason} for f in fields},
            "build": {"admit": build_ok, "reason": None if build_ok else memory_plan.REFUSED_MEMORY},
        }

    def admits_build(self, snapshot: MemorySnapshot) -> bool:
        """The admission rule for one more `isabelle build` process: the fresh reading alone."""
        return self.host.memory.can_admit(snapshot)

    # ----- size-aware eviction (batch 3) -------------------------------------
    def sample_sessions_rss(self, now: Optional[float] = None) -> Dict[str, int]:
        """Sweep-side attribution: every session's pid (while unknown) and heap figures read
        from the JVM (``refresh_memory``), then one /proc scan for every session with a known
        pid; a pid that vanished means the prover died -> discard_dead."""
        now = time.time() if now is None else now
        every = [s for _sid, s in self.host.pool_snapshot()]
        for session in every:
            if mid_operation(session):  # a reset may be replacing its prover: its request reads
                continue                # the new prover's pid and heap after the operation
            try:
                refresh_memory(session, now)
            except Exception:  # pylint: disable=broad-exception-caught  # never fails the sweep
                logger.exception("memory read failed session_id=%s", getattr(session, "session_id", "?"))
        pairs = [(sid, s) for sid, s in self.host.pool_snapshot() if getattr(s, "ml_pid", None)]
        scanned = {sid: s.ml_pid for sid, s in pairs}  # the pids the /proc scan looks at
        tree = rss_tree(set(scanned.values()))
        oom = prover_records.oom_count(self.host)  # the count of this sweep's sightings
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
                memory_hooks.seen_alive(session, self.host, oom)
        dead = [sid for sid in dead if self.host.discard_dead(sid, idle_only=True)]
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
        pool = self.host.heap_pool
        if pool is not None:
            try:
                heap = sum(1 for e in pool.list() if e.get("status") == "building")
            except Exception:  # pylint: disable=broad-exception-caught
                heap = 0
        return {
            "bigstep": int(self.host.build_verifier.inflight),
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
        monitor = self.host.memory
        snap = snapshot if snapshot is not None else monitor.read()
        now = time.time()
        facts: Dict[str, Any] = {
            "state": monitor.state_for(snap),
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
            sessions = [s for _sid, s in self.host.pool_snapshot()]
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
        seen = monitor.oom_kills()  # the OOM-kill baseline, where readable
        if seen is not None:
            self.oom_kills_seen = seen  # oom_rose compares with it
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
            snap = snapshot if snapshot is not None else self.host.memory.read()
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
        if self.host.memory_management_enabled and snap.source == SOURCE_FALLBACK:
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
        if not self.host.memory_management_enabled:
            return
        snap = self.host.memory.read()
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
