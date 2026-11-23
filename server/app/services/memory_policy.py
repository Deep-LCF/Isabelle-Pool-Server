"""Memory policy shared by the session manager: capacity sanity checks and the
admission check for non-session work (big-step and heap-pool `isabelle build`).

Mixed into ``SessionManager`` (server/app/services/session_manager.py) like
``SessionManagerHelpersMixin``; every method reads ``self.memory`` /
``self.memory_management_enabled`` / ``self.pool_size`` created in
``SessionManager.__init__``. Kept in its own module because the manager is
at the source-size gate (tests/test_source_limits.py).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import contextvars
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from server.app.core import metrics
from server.app.core.config import Memory, Server
from server.app.core.logging import get_logger
from server.app.errors import MemoryPressure
from server.app.services import clean_start, fill_final
from server.app.services.session_ops import mid_operation
from server.app.services.memory_monitor import (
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
        # a memory suspension's mark, on every row the facts carry (second fix round B6)
        "suspended": (vars(session).get(clean_start.SUSPENSION_MARK) is not None
                      if hasattr(session, "__dict__") else False),
    }


def _parse_estimates(spec: str) -> Dict[str, int]:
    """``"HOL=2048,HOL-Analysis=4096"`` -> {field: MB}; bad entries are skipped."""
    out: Dict[str, int] = {}
    spec = spec.strip().strip(
        "\"'"
    )  # a loader may keep the .env quotes (review aa860ea S3)
    for item in spec.split(","):
        name, _, value = item.partition("=")
        name, value = name.strip(), value.strip()
        if not name or not value:
            continue
        try:
            out[name] = int(value)
        except ValueError:
            continue
    return out


SESSION_ESTIMATES_MB: Dict[str, int] = _parse_estimates(Memory.SESSION_ESTIMATES)


def estimate_session_mb(field: Optional[str]) -> int:
    """Expected resident size of a new session on ``field`` (static table,
    plan-review answer 5; SESSION_ESTIMATE_MB for unknown fields)."""
    if field and field in SESSION_ESTIMATES_MB:
        return SESSION_ESTIMATES_MB[field]
    return Memory.SESSION_ESTIMATE_MB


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


class MemoryPolicyMixin:
    """Capacity warnings, memory facts and build admission on top of
    ``MemoryMonitor``."""

    memory: MemoryMonitor
    memory_management_enabled: bool
    pool_size: int
    _lru: Any
    _lock: threading.Lock
    build_verifier: Any
    heap_pool: Any = None  # set by the app lifespan (builds-in-flight facts)
    creates_in_flight: int = 0  # backends being created right now (budget reservation)
    # build_admit's lock, with the event loop it belongs to (isolation B9)
    _build_admission: Optional[Tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = None
    # the threads build_admit's checks run on, made at the first check (round 2 E1)
    _admission_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None

    # ----- budget admission (batch 3) ---------------------------------------
    def reserved_bytes(self) -> int:
        """Memory the work already admitted but not yet resident will take:
        in-flight session creates (by field estimate... one generic estimate,
        the field is not tracked per create) and running builds."""
        builds = self.builds_in_flight()
        creates = max(0, int(getattr(self, "creates_in_flight", 0)))
        mb = (
            creates * Memory.SESSION_ESTIMATE_MB
            + sum(builds.values()) * Memory.BUILD_ESTIMATE_MB
        )
        return mb * 1024 * 1024

    def session_budget_bytes(self, field: Optional[str]) -> int:
        """Bytes a new session on ``field`` must fit on top of current usage:
        reserved in-flight work + the field's estimate (relief + admission)."""
        return self.reserved_bytes() + estimate_session_mb(field) * 1024 * 1024

    def admits_session(
        self,
        snapshot: MemorySnapshot,
        field: Optional[str],
        extra_bytes: Optional[int] = None,
        pending: Optional[int] = None,
    ) -> bool:
        """THE budget rule for a new session (single definition, review 4815c37
        S2): the plain rule, then used + ``extra_bytes`` (reserved in-flight
        work + the field's estimate; computed here unless the caller already
        has it) under the threshold and the floor. ``pending``: the release
        ledger's credit taken once for a whole answer (``admission_snapshot``)."""
        snapshot = self.admission_snapshot(snapshot, pending)  # ended sessions count as freed (B4)
        if not self.memory.can_admit(snapshot):
            return False
        extra = self.session_budget_bytes(field) if extra_bytes is None else extra_bytes
        return self.memory.can_admit(snapshot, extra_bytes=extra)

    # ----- pending releases (round 2 fixes B4, M5) --------------------------------------------

    def _ledger(self) -> "Tuple[threading.Lock, List[Tuple[int, Optional[int], float]]]":
        held = self.__dict__.get("_release_ledger")
        if held is None:
            held = self.__dict__["_release_ledger"] = (threading.Lock(), [])
        return held

    def note_release(self, session: Any) -> None:
        """A session ended: its last RSS reading counts as free for admission until the memory
        reading shows it freed (below the reading at its end by that much), at most
        ``Memory.RELEASE_LEDGER_S``. A session never measured adds nothing."""
        rss = getattr(session, "rss_bytes", None)
        if not rss:
            return
        last = getattr(self.memory, "last_snapshot", None)
        before = getattr(last, "used_bytes", None)
        lock, ledger = self._ledger()
        with lock:
            ledger.append((int(rss), before, time.time() + Memory.RELEASE_LEDGER_S))

    @staticmethod
    def _parts_of(ledger: List[Tuple[int, Optional[int], float]], snapshot: MemorySnapshot,
                  now: float) -> List[Tuple[int, Optional[int], float, int]]:
        """The entries ``snapshot`` does not yet show freed, with their pending part; the caller
        holds the ledger's lock."""
        out = []
        for rss, before, until in ledger:
            freed = max(0, before - snapshot.used_bytes) if before is not None else 0
            if now < until and rss - freed > 0:
                out.append((rss, before, until, rss - freed))
        return out

    def _pending_parts(self, snapshot: MemorySnapshot) -> List[Tuple[int, Optional[int], float, int]]:
        lock, ledger = self._ledger()
        with lock:
            return self._parts_of(ledger, snapshot, time.time())

    def pending_release_bytes(self, snapshot: MemorySnapshot) -> int:
        """The memory of ended sessions that ``snapshot`` does not yet show as freed: for each, its
        RSS less what the reading has dropped since its end (second fix round B2, MEM3-2: the
        credit used to stay whole until the whole drop showed, so a drop counted twice). A pure
        read (third fix round B1, MEM4-1): the admission facts' dry runs pass hypothetical
        readings, and a read that rewrote the ledger erased a real credit."""
        return sum(part for _r, _b, _u, part in self._pending_parts(snapshot))

    def prune_release_ledger(self, snapshot: MemorySnapshot) -> None:
        """Drop the entries a REAL reading shows freed or that expired (only a real path calls it:
        the create path, a build's admission, the memory facts before their dry runs). Read and
        written in one hold of the ledger's lock (fourth fix round B5, MEM5-1: in two holds, a close
        noted between them was lost)."""
        lock, ledger = self._ledger()
        with lock:
            kept = self._parts_of(ledger, snapshot, time.time())
            ledger[:] = [(rss, before, until) for rss, before, until, _p in kept]

    def admission_snapshot(self, snapshot: MemorySnapshot,
                           pending: Optional[int] = None) -> MemorySnapshot:
        """``snapshot`` with the pending releases counted as free: the reading admission uses.
        ``pending``: one ledger value for every reading of one answer (MEM4-1); None reads it
        against ``snapshot``, which must then be a real reading."""
        if pending is None:
            pending = self.pending_release_bytes(snapshot)
        if not pending:
            return snapshot
        return dataclasses.replace(snapshot, used_bytes=max(0, snapshot.used_bytes - pending))

    def admission_facts(self, snapshot: MemorySnapshot) -> Dict[str, Any]:
        """Whether the server's own admission rule would admit a new session (per field with an
        estimate, and the default field) or a build now, and the headroom in MB (round 2 fixes
        B3, M3): facts, no advice; the check under the lock still decides the real call."""
        room_of = getattr(self.memory, "headroom_bytes", None)  # a monitor without it: null
        self.prune_release_ledger(snapshot)  # a real reading (every caller's)
        pending = self.pending_release_bytes(snapshot)  # one ledger value for the answer (MEM4-1)
        seen = self.admission_snapshot(snapshot, pending)  # the reading admission uses (B4)

        def mb(extra: int) -> Optional[float]:
            room = room_of(seen, extra) if callable(room_of) else None
            return None if room is None else round(room / (1024.0 * 1024.0), 1)

        on = self.memory_management_enabled
        fields = sorted({*SESSION_ESTIMATES_MB, Server.DEFAULT_FIELD})
        build_extra = self.reserved_bytes() + Memory.BUILD_ESTIMATE_MB * 1024 * 1024
        dry = getattr(self, "would_admit_session", None)  # the create path's own rule (B3)
        sessions: Dict[str, Any] = {}
        for f in fields:
            if callable(dry):
                admit, after = dry(f, snapshot, pending)
                room = room_of(self.admission_snapshot(after, pending), self.session_budget_bytes(f)) \
                    if callable(room_of) else None
                sessions[f] = {"admit": admit, "headroom_mb": None if room is None
                               else round(room / (1024.0 * 1024.0), 1)}
            else:
                sessions[f] = {"admit": (not on) or self.admits_session(snapshot, f, pending=pending),
                               "headroom_mb": mb(self.session_budget_bytes(f))}
        return {
            "enforced": on,
            "sessions": sessions,
            "build": {"admit": (not on) or self.admits_build(snapshot, pending),
                      "headroom_mb": mb(build_extra)},
        }

    def admits_build(self, snapshot: MemorySnapshot, pending: Optional[int] = None) -> bool:
        """Budget rule for one more `isabelle build` process."""
        snapshot = self.admission_snapshot(snapshot, pending)  # ended sessions count as freed (B4)
        if not self.memory.can_admit(snapshot):
            return False
        extra = self.reserved_bytes() + Memory.BUILD_ESTIMATE_MB * 1024 * 1024
        return self.memory.can_admit(snapshot, extra_bytes=extra)

    def refuse_heavy_if_critical(self, kind: str) -> None:
        """Refuse heavy work (sledgehammer) while the tier is critical
        (plan-review answer 4: critical only, never warning). Light calls
        proceed. Raises MemoryPressure -> 503 with the facts."""
        if not self.memory_management_enabled:
            return
        snap = self.memory.read()
        if self.memory.state_for(snap) != "critical":
            return
        metrics.pool_exhausted.labels("memory_heavy").inc()
        facts = self.memory_facts(snap)
        raise MemoryPressure(
            f"cannot start {kind}: memory is critical "
            f"({snap.pressure_pct:.0f}%, {snap.available_mb:.0f}MB available); nothing ran. "
            f"Whether a retry helps is unknown: the facts here (GET /api/v1/memory) are for "
            f"the caller to decide; releasing idle sessions frees memory.",
            facts=facts,
        )

    # ----- size-aware eviction (batch 3) -------------------------------------
    def pick_evictable_locked(self, exclude: Any = ()) -> Optional[Any]:
        """Session id to evict under pressure: among idle UNLEASED sessions,
        the largest by attributed RSS when any is known, else the oldest
        (LRU). Leased sessions are never candidates (D3). Caller holds _lock.
        ``exclude``: ids a dry run has already counted as evicted (B3)."""
        candidates = [
            (sid, s) for sid, s in self._lru.items()
            if not s.in_use and not s.leased and sid not in exclude
        ]
        if not candidates:
            return None
        sized = [(sid, s) for sid, s in candidates if getattr(s, "rss_bytes", None)]
        if sized:
            return max(sized, key=lambda p: p[1].rss_bytes or 0)[0]
        return candidates[0][0]

    def discard_dead(self, session_id: Any, reason: str = "prover_died",
                     idle_only: bool = False) -> bool:
        """Remove a session whose ML process is gone (plan-review B2).

        Marking it CLOSED is not enough: a CLOSED session left in the LRU is
        skipped by the sweep, refused by close_session, keeps its lease and its
        pool slot. Pops under the lock, closes outside it (best effort — the
        backend has nothing to talk to), counts the eviction. Returns False
        when the id is unknown (already gone), or with ``idle_only`` (the sweep) when an
        operation runs on it: its request's own dead-prover check judges it (SRV-34)."""
        why = ENDED_WHY.get(reason, f"the server discarded it ({reason})")
        with self._lock:
            held = self._lru.get(session_id)
            if held is None or (idle_only and mid_operation(held)):
                return False
            # its fill job's last state outlives it (G18), read before the end forgets the job
            job = self.fill_status(session_id) if hasattr(self, "fill_status") else None
            if job is not None and job.get("status") in ("queued", "running"):  # no final check
                job = fill_final.ended_record(job, f"the job stopped: {why}")  # ran: A1, FILL4-1
            session = self._lru.pop(session_id)  # a dead prover's memory is already freed: no
            # ledger credit (second fix round B2, MEM3-2)
            if hasattr(self, "note_ended"):  # its next caller learns why (G22); the job stops and
                # is forgotten there (B2, J-N2); the job goes to the holder's lease only (J11b)
                self.note_ended(session_id, why, getattr(session, "lease_id", None),
                                **({"fill_job": job} if job is not None else {}))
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
        """Sweep-side attribution: one /proc scan for every session with a known
        pid; a pid that vanished means the prover died -> discard_dead."""
        now = time.time() if now is None else now
        with self._lock:
            pairs = [
                (sid, s) for sid, s in self._lru.items() if getattr(s, "ml_pid", None)
            ]
        scanned = {sid: s.ml_pid for sid, s in pairs}  # the pids the /proc scan looks at
        tree = rss_tree(set(scanned.values()))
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
        self, snapshot: Optional[MemorySnapshot] = None, include_sessions: bool = True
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
            "reserved_mb": round(self.reserved_bytes() / (1024.0 * 1024.0), 1),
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
        facts["admission"] = self.admission_facts(snap)  # B3
        oom = getattr(self.memory, "oom_kills", None)  # the OOM-kill baseline, where readable
        seen = oom() if callable(oom) else None
        if seen is not None:
            self._oom_kills_seen = seen  # memory_suspension._oom_rose compares with it (B1)
        return facts

    def create_refused(self, where: str, snap: MemorySnapshot) -> MemoryPressure:
        """The 503 for a session create/acquire the gate refused."""
        metrics.pool_exhausted.labels("memory").inc()
        facts = self.memory_facts(snap)
        return MemoryPressure(
            f"{where}: cannot create session: memory pressure too high "
            f"({snap.pressure_pct:.0f}%, {snap.available_mb:.0f}MB available) "
            f"and no idle sessions to evict; nothing was created. Whether a retry helps is "
            f"unknown: the caller decides from these facts (or raises the container memory "
            f"limit / ISABELLE_MEMORY_PRESSURE_THRESHOLD).",
            facts=facts,
        )

    def log_capacity_warnings(
        self, snapshot: Optional[MemorySnapshot] = None
    ) -> List[str]:
        """Log (and return) configuration warnings against the memory limit.

        Checked once at startup: a pool that cannot fit under the limit, an ML
        heap cap that lets two processes exceed the limit together, and a
        monitor that cannot measure anything (the gate would be inert).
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
        need_mb = self.pool_size * Memory.SESSION_ESTIMATE_MB + Memory.JVM_HEAP_MB
        if need_mb > limit_mb:
            warnings.append(
                f"pool_size={self.pool_size} x {Memory.SESSION_ESTIMATE_MB}MB per session "
                f"+ {Memory.JVM_HEAP_MB}MB gateway JVM = {need_mb}MB exceeds the memory "
                f"limit of {limit_mb:.0f}MB; lower ISABELLE_POOL_SIZE or raise the limit"
            )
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
        """Refuse a new `isabelle build` (big-step verification or heap build)
        while the container has no room for another session-sized process.

        Builds used to bypass the admission gate entirely. Idle sessions are
        NOT evicted for a build (a build is transient; the create path owns
        eviction). Raises ``MemoryPressure`` -> HTTP 503 with the facts.
        """
        if not self.memory_management_enabled:
            return
        snap = self.memory.read()
        self.prune_release_ledger(snap)  # a real reading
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
