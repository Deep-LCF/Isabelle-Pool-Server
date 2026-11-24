"""Helper/lifecycle methods split out of session_manager.py to keep files modular.

`SessionManagerHelpersMixin` is mixed into `SessionManager`
(server/app/services/session_manager.py): gateway lifecycle/recovery, value
normalizers, dependency-key builders, memory-pressure relief, idle-cleanup loop, and
read-only info/reporting. All methods reference `self.*` (instance state created in
`SessionManager.__init__`) and are resolved via the MRO at runtime.
"""
from __future__ import annotations

import asyncio
import collections
import dataclasses
import functools
import hashlib
import hmac
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from server.app.services.backend_waits import (
    discard_if_poisoned, discard_state_unknown, effective_read_timeout_s, java_error_line)
from server.repl.src.python.repl_backend_gateway import ReplBackendGatewayProcess
from server.app.core.config import Memory, Server
from server.app.core.logging import get_logger, logging_context
from server.app.core import metrics
from server.app.errors import (
    GatewayUnavailable, PoolExhausted, Retry, SessionError, SessionGone, SessionNotFound, SessionStartError)
from server.app.services.session import SessionStatus, _Isabelle_Session
from server.app.services import kept_runs, memory_gc, oom_ranking, prover_exit, reap, session_ops
from server.app.services.fill_ends import StoppedBy
from server.app.services.session_memory import expiry_fields, memory_fields

# Single global lock guarding gateway (re)creation across all manager operations.
_gateway_lock = threading.Lock()
logger = get_logger(__name__)


async def _gc_pass(manager: Any, budget: float) -> None:
    try:
        await memory_gc.sweep(manager, budget)
    except Exception:  # pylint: disable=broad-exception-caught  # the sweep must never die
        logger.exception("idle GC pass failed")


def _lease_hash(lease_id: str) -> str:
    """What an ended-session record keeps of its lease: enough to recognise it, never the id."""
    return hashlib.sha256(lease_id.encode("utf-8")).hexdigest()


def _factory_call(gw, loaded_theories, session_dirs, field: str, tag: Optional[str] = None):
    java_list = gw.gateway.jvm.java.util.ArrayList()
    for thy in loaded_theories:
        java_list.add(thy)
    java_dirs = gw.gateway.jvm.java.util.ArrayList()
    for d in session_dirs or []:
        java_dirs.add(d)
    if tag is not None:  # registered in the JVM before the prover starts (backend_reaper.py)
        return gw.get_repl_backend_tagged(
            tag, Server.SHOW_STATES, Server.ENABLE_CACHE, Server.MAX_CACHE_SIZE,
            java_list, field, java_dirs,
        )
    return gw.get_repl_backend_with_initial_theories(
        show_states=Server.SHOW_STATES,
        enable_cache=Server.ENABLE_CACHE,
        max_cache_size=Server.MAX_CACHE_SIZE,
        initial_thys=java_list,
        field=field,
        session_dirs=java_dirs,
    )


class SessionManagerHelpersMixin:
    # Created in SessionManager.__init__ / provided by MemoryPolicyMixin; declared
    # here for the memory-aware listing and sweep code (mypy strict).
    idle_timeout: float
    max_lease_age: float
    _lock: threading.Lock  # SessionManager.__init__
    _lru: Dict[uuid.UUID, Any]
    rss_totals: Callable[..., Dict[str, float]]
    sample_sessions_rss: Callable[..., Dict[str, int]]
    pick_evictable_locked: Callable[..., Any]
    reap_orphan_backends: Callable[[], List[str]]  # BackendReaperMixin
    cleanup_interval: float

    # ----- ended sessions (caller-reporting G22) ---------------------------
    # A session the server ended answers its next call with when and why (404 session_gone),
    # not the 404 of an id that never existed. Bounded: the oldest records are forgotten.
    ENDED_KEEP = 2000

    def note_ended(self, sid: uuid.UUID, reason: str, lease_id: Optional[str] = None,
                   **extra: Any) -> None:
        """Record why a session ended; every end passes here (close, sweep, LRU and memory
        eviction, discard, gateway restart), so its fill job stops and is forgotten here too
        (J-N2). ``extra`` (a fill job's last state, G18) rides on the 404 of the lease that held
        the session, ``lease_id``, of which only a hash is kept (J11b)."""
        for end_job in ("cancel_job_nowait", "forget_job"):  # every session end prunes the
            fn = getattr(self, end_job, None)                # fill registry here (J-N2)
            if fn is not None:
                fn(sid)
        ended = self.__dict__.setdefault("_ended", collections.OrderedDict())
        ended[sid] = (reason, time.time(), extra, _lease_hash(lease_id) if lease_id else None)
        ended.move_to_end(sid)
        while len(ended) > self.ENDED_KEEP:
            ended.popitem(last=False)

    def pop_ended_locked(self, sid: uuid.UUID, reason: str, lease_id: Optional[str] = None,
                         **extra: Any) -> Any:
        """Take a session out of the pool and record why (``extra`` for ``lease_id``'s 404 only,
        as ``note_ended``). Caller holds ``_lock``."""
        self.note_ended(sid, reason, lease_id, **extra)
        session = self._lru.pop(sid, None)
        note = getattr(self, "note_release", None)  # its memory counts as freed (round 2 fixes B4)
        if session is not None and note is not None:
            note(session)
        return session

    def missing(self, sid: uuid.UUID, lease_id: Optional[str] = None) -> SessionNotFound:
        """The 404 for an id not in the pool: why it ended, if this server ended it. Session ids
        are public, so the ended session's records go only to the lease that held it (J11b)."""
        record = self.__dict__.get("_ended", {}).get(sid)
        if record is None:
            return SessionNotFound(
                f"no session {sid}: it never existed here, or ended before the server's last "
                f"restart or more than {self.ENDED_KEEP} sessions ago; nothing was done")
        reason, at, extra, holder = record
        own = bool(holder and lease_id and hmac.compare_digest(holder, _lease_hash(lease_id)))
        return SessionGone(
            f"session {sid} ended {time.time() - at:.0f} s ago: {reason}; its document and "
            "checkpoints are gone, so nothing was done: open a new session", extra if own else None)

    def start_failed(self, where: str, exc: Exception) -> SessionError:
        """A creation that failed: the pool-full and gateway answers keep their 503 (G24); any
        other says that nothing was created, and whether a retry can help (G23)."""
        if isinstance(exc, (PoolExhausted, GatewayUnavailable)):
            return exc
        line = java_error_line(exc)
        logger.error("%s: the new session could not start: %s", where, line)
        return SessionStartError(  # Session_Manager.failed_load_message: the client's theories
            f"the new session could not start ({line}); nothing was created",
            retry=Retry.CHANGE_INPUT if "did not load" in line else Retry.SAFE)

    # ----- gateway lifecycle / recovery -----------------------------------
    def _where(self, func_name: str) -> str:
        return f"{__name__}.{self.__class__.__name__}.{func_name}"

    def _ensure_gateway(self):
        where = self._where("_ensure_gateway")
        try:
            with _gateway_lock:
                # If the gateway JVM died (e.g. OOM-killed under a sledgehammer
                # burst) or is wedged alive (Bug 9: Event_Timer cancelled), its
                # sessions are all invalid. Purge them and rebuild instead of
                # leaving the server bricked with 500s.
                if self.gateway is not None and not self.gateway.is_alive():
                    logger.error(
                        "REPL gateway is dead or wedged (probe failed); recovering"
                    )
                    self._recover_gateway_locked()
                if self.gateway is None:
                    logger.info("starting REPL gateway")
                    self.gateway = ReplBackendGatewayProcess(read_timeout=effective_read_timeout_s())
                    logger.info("REPL gateway started")
        except Exception as e:
            logger.exception("failed to start REPL gateway")
            raise GatewayUnavailable(f"{where}: failed to start REPL gateway: {e}") from e

    def create_raw_backend(self, loaded_theories, session_dirs, field: str, tag: Optional[str] = None):
        """The Py4J factory call that starts one session backend (a worker thread),
        tagged when ``tag`` is given (backend_reaper.py). Sessions start one at a time:
        the whole call holds the gateway lock. (The fork's parallel creation, its #1,
        is a merge decision and is not part of this pick.)"""
        with _gateway_lock:
            return _factory_call(self.gateway, loaded_theories, session_dirs, field, tag)

    #: Seconds a functional liveness result is cached, so health probes don't
    #: pay a Py4J round-trip per request.
    _ALIVE_PROBE_CACHE_S: float = 5.0

    def gateway_alive(self) -> bool:
        gw = self.gateway
        if gw is None:
            return False
        now = time.monotonic()
        if now - getattr(self, "_alive_probe_ts", 0.0) < self._ALIVE_PROBE_CACHE_S:
            return getattr(self, "_alive_probe", False)
        try:
            alive = gw.is_alive()
        except Exception as e:
            # Never swallow silently: a probe that ERRORS (rather than answers
            # False) is exactly the wedge signature we need to diagnose.
            logger.warning("gateway liveness probe raised: %s: %s", type(e).__name__, e)
            alive = False
        self._alive_probe, self._alive_probe_ts = alive, now
        return alive

    def _recover_gateway_locked(self) -> None:
        """Tear down a dead gateway and its now-invalid sessions so the next
        ``_ensure_gateway`` rebuilds. Caller holds ``_gateway_lock``.

        The sessions' backends point at the dead JVM, so close() is best-effort
        only. thy_init is reset and recreated lazily on the next create.
        """
        metrics.gateway_restarts.inc()
        with self._lock:
            dead = list(self._lru.values())
            why = "the server restarted its gateway (out of memory or unresponsive), and every session on it ended"
            for sid, held in list(self._lru.items()):  # a job's last state to its lease (FILLEND6-5)
                self.note_ended(sid, why, getattr(held, "lease_id", None), **reap.ended_job(self, sid, why))
            self._lru.clear()
        logger.error("purging %d session(s) belonging to the dead gateway", len(dead))
        for s in dead:
            try:
                s.close()
            except Exception:
                pass  # backend is dead; nothing to talk to
        old = self.gateway
        self.gateway = None
        self.thy_init = None
        if old is not None:
            try:
                old.terminate()
            except Exception:
                pass

    # ----- value normalizers / dependency keys ----------------------------
    def _normalize_field(self, field: Optional[str]) -> str:
        if field is None:
            return Server.DEFAULT_FIELD
        f = str(field).strip()
        if f == "" or f.lower() in {"null", "none", "default"}:
            return Server.DEFAULT_FIELD
        return f

    def _normalize_session_id(self, session_id: Union[str, uuid.UUID]) -> uuid.UUID:
        if isinstance(session_id, uuid.UUID):
            return session_id
        try:
            return uuid.UUID(str(session_id))
        except Exception as e:
            raise SessionNotFound(f"'{session_id}' is not a session id (a UUID); nothing was "
                                  "done") from e  # G27: it was a 500; no internal name (CR-5)

    def _normalize_theories(self, theories: Optional[List[str]]) -> List[str]:
        if not theories:
            return []
        cleaned = []
        for theory in theories:
            if theory is None:
                continue
            value = str(theory).strip()
            if value:
                cleaned.append(value)
        # keep the caller's order (duplicates dropped): the wrapper theory imports
        # them in this order, and the LATER import wins a shared short name
        # (Cartesian_Space: sorted, `transpose` was Transposition's, D15)
        return list(dict.fromkeys(cleaned))

    def build_dependency_key(self, theories: Optional[List[str]], field: Optional[str], extra: Optional[str] = None) -> str:
        normalized_field = self._normalize_field(field)
        normalized_theories = self._normalize_theories(theories)
        # extra: tenancy/heap versioning (task_group + heap fingerprint, Stage 3) —
        # pooling stays per group AND per heap-version. None keeps the legacy key.
        base = f"{normalized_field}::{'|'.join(normalized_theories)}"
        if extra:
            base += f"::{extra}"
        return hashlib.sha256(base.encode("utf-8")).hexdigest()

    def _build_wrapper_theory_name(self, theories: Optional[List[str]], field: Optional[str]) -> str:
        dep_key = self.build_dependency_key(theories, field)
        return f"wrap_{dep_key[:16]}"

    # ----- memory-pressure relief -----------------------------------------
    def _pop_evictable_locked(self) -> Optional[Tuple[uuid.UUID, _Isabelle_Session]]:
        """Pop the eviction candidate under memory pressure: the LARGEST idle
        unleased session when RSS is known (batch 3), else the oldest. Leased
        sessions are never touched (D3). Caller holds _lock."""
        sid = self.pick_evictable_locked()
        if sid is None:
            return None
        return sid, self.pop_ended_locked(  # G22
            sid, "the server evicted it under memory pressure (it was idle and unleased)")

    def _relieve_memory_pressure(self, where: str, extra_bytes: int = 0):
        """Evict idle UNLEASED sessions (largest first when sized) while the
        admission rule refuses — INCLUDING the budget projection
        ``extra_bytes`` (reserved in-flight work + the candidate's estimate,
        review aa860ea B1): a create refused only by the budget must still
        reclaim idle sessions, else the 503 lists `evictable` rows the server
        never touches and the client's "retry" advice loops.

        Returns the latest MemorySnapshot. Closes sessions outside the manager
        lock. Stops when memory can admit again or no idle session remains.
        Synchronous (closing a session blocks); call via asyncio.to_thread from
        async contexts. The sweep calls it with ``extra_bytes=0`` (plain rule).
        """
        def evict_one(snap: Any) -> Any:
            with self._lock:
                popped = self._pop_evictable_locked()
            if popped is None:
                return None  # nothing idle left to reclaim
            sid, sess = popped
            pid, start = getattr(sess, "ml_pid", None), getattr(sess, "ml_starttime", None)
            try:
                with logging_context(session_id=sid, field=sess.field):
                    logger.warning(
                        "evicting idle session under memory pressure "
                        "pressure=%.1f%% used=%.0fMB available=%.0fMB where=%s",
                        snap.pressure_pct, snap.used_mb, snap.available_mb, where,
                    )
                    sess.close()
                    metrics.sessions_evicted.labels("memory").inc()
            except Exception:
                logger.exception("failed to close session during memory eviction sid=%s", sid)
            # Wait until the evicted prover has exited, at most EVICTION_SETTLE_S, then read again
            # (fifth fix round B1, MEM6-1; owner Q4: earlyoom and lmkd wait for the killed
            # process's exit, not a fixed pause): one eviction at a time is enough for a slow
            # exit. A prover whose liveness cannot be read (no pid) is not waited for.
            prover_exit.wait_prover_exit(pid if isinstance(pid, int) else None,
                                         start if isinstance(start, int) else None,
                                         Memory.EVICTION_SETTLE_S, prover_exit.prover_alive)
            return self.memory.read()

        return self._relief_loop(self.memory.read(), extra_bytes, evict_one)

    def _relief_loop(self: Any, snap: Any, extra_bytes: int, evict_one: Callable[[Any], Any]) -> Any:
        """The relief's rule, for the real create path and its dry run alike: evict the next idle
        unleased candidate while the admission rule refuses; ``evict_one`` returns the reading
        after an eviction, or None when no candidate is left."""
        while not self.memory.can_admit(snap, extra_bytes=extra_bytes):
            after = evict_one(snap)
            if after is None:
                break
            snap = after
        return snap

    def would_admit_session(self: Any, field: Optional[str], snapshot: Any,
                            pending: Optional[int] = None) -> Tuple[bool, Any]:  # the mixin's peers
        """Whether a create of ``field`` would be admitted now, by the create path's own rule in a
        dry run (second fix round B3, MEM3-3): the relief (``_relief_loop``, each idle unleased
        candidate counted as freed by its last RSS reading, nothing closed), the budget rule with
        the release ledger (``admits_session``) and the pool size (one more session, the excess
        evicted from the idle unleased ones left). Returns the answer and the reading after the
        counted evictions. ``pending``: the release ledger's credit, read once from the real
        ``snapshot`` (third fix round B1, MEM4-1: never against a counted reading)."""
        extra = self.session_budget_bytes(field)
        if pending is None:
            pending = self.pending_release_bytes(snapshot)
        counted: Set[Any] = set()

        def count_one(snap: Any) -> Any:
            with self._lock:
                sid = self.pick_evictable_locked(exclude=counted)
                rss = getattr(self._lru.get(sid), "rss_bytes", None) or 0 if sid is not None else 0
            if sid is None:
                return None
            counted.add(sid)
            return dataclasses.replace(snap, used_bytes=max(0, snap.used_bytes - int(rss)))

        on = self.memory_management_enabled
        snap = self._relief_loop(snapshot, extra, count_one) if on else snapshot
        mem_ok = (not on) or self.admits_session(snap, field, extra, pending=pending)
        with self._lock:
            after = len(self._lru) - len(counted) + 1
            idle_left = sum(1 for sid, s in self._lru.items()
                            if sid not in counted and not s.in_use and not s.leased)
        return mem_ok and after - self.pool_size <= idle_left, snap

    # ----- read-only info / reporting + idle cleanup loop -----------------
    def list_sessions(self, *, include_lease: bool = False) -> List[Dict[str, Any]]:
        """Pool listing for the sessions endpoint.

        ``lease_id`` is an ownership proof for mutation endpoints, so it is
        NEVER included in the public listing (any caller can read it and then
        delete the session it belongs to — the lease leak). Only the
        token-gated admin endpoint passes ``include_lease=True``.
        """
        now = time.time()
        with self._lock:
            entries = []
            for sid, session in self._lru.items():
                entry = {
                    "session_id": str(sid),
                    "created_at": session.created_at,
                    "last_activity": session.last_activity,
                    "status": session.status.value,
                    "theories": session.theories,
                    "loaded_theories": session.loaded_theories,
                    "wrapper_theory": session.wrapper_theory,
                    "dependency_key": session.dependency_key,
                    "field": session.field,
                    "commands_executed": len(session.command_history),
                    "verified_theories": session.verified_theories,
                    "in_use": session.in_use,
                    "active_requests": session.active_request_count,
                    "leased": session.leased,
                    "label": session.label,
                    "task_group": session.task_group,
                    "background_since": getattr(session, "background_since", None),  # SRV-23
                }
                # Expiry + memory (plan §2.B): when the reaper would act, and
                # what the session's ML process holds. Never the pid or lease.
                entry.update(
                    expiry_fields(session, now, self.idle_timeout, self.max_lease_age)
                )
                entry.update(memory_fields(session))
                if include_lease:
                    entry["lease_id"] = session.lease_id
                entries.append(entry)
        return entries

    def sweep_interval(self) -> float:
        """Tiered (batch 3): the normal interval at ok/unknown, the short
        WARNING_SWEEP_INTERVAL_S while warning/critical so attribution,
        dead-prover discard and relief react faster."""
        state = getattr(self.memory, "last_state", "unknown")
        if state in ("warning", "critical"):
            return min(self.cleanup_interval, Memory.WARNING_SWEEP_INTERVAL_S)
        return self.cleanup_interval

    async def cleanup_idle_sessions(self) -> None:
        while True:
            await asyncio.sleep(self.sweep_interval())
            try:
                await self.cleanup_once()
            except Exception:  # the sweep must never die
                logger.exception("cleanup sweep failed")

    async def _stop_overdue_kept_runs(self, now: float) -> None:
        """Runs kept by an incremental document load: past the bound and idle, reset
        (SRV-23); a reset that finds the session poisoned discards it (SRV-28)."""
        with self._lock:
            overdue = [s for s in self._lru.values()
                       if s.status != SessionStatus.CLOSED and kept_runs.overdue(s, now)]
        for session in overdue:
            if session_ops.busy(session):
                continue  # an operation runs on it: the next sweep looks again (SRV-26)
            try:
                await session_ops.run_op(
                    session, functools.partial(kept_runs.stop_kept_run, session), wait_s=1.0)
            except Exception as exc:  # the sweep must never die (SessionBusyError included)
                if await asyncio.to_thread(discard_if_poisoned, exc, session, self, "kept-run reset"):
                    continue  # state unknown: discarded, not retried every sweep (SRV-28)
                logger.exception("stopping a kept run failed session_id=%s", session.session_id)

    async def _await_gc_pass(self) -> None:
        """Run this sweep's GC pass as a task and wait for it at most its budget (half the sweep
        interval; owner Q3 (a), fourth fix round B3, MEM5-2): the pass starts no GC past its
        budget, but a GC already running goes on to its own bound; the relief then runs on and
        skips that session, which is in use. A pass of an earlier sweep may still run: this sweep
        starts its own over the due sessions not already in a GC (``memory_gc.candidates`` skips a
        session in use), so L1 runs before L2 in every sweep; at most two passes run at once, so
        at most two GCs (owner Q8-2 (a), fifth fix round B2, MEM6-3). Never raises."""
        budget = 0.0
        try:
            budget = memory_gc.pass_budget_s(self.sweep_interval())
            passes = [t for t in getattr(self, "_gc_passes", []) if not t.done()]
            if len(passes) < 2:
                passes.append(asyncio.create_task(_gc_pass(self, budget)))
            self._gc_passes = passes
            self._gc_pass = passes[-1]
            await asyncio.wait_for(asyncio.shield(passes[-1]), timeout=max(0.0, budget))
        except asyncio.TimeoutError:
            logger.info("the relief does not wait longer for the idle GC pass (budget %.1f s)", budget)
        except Exception:  # pylint: disable=broad-exception-caught  # the sweep must never die
            logger.exception("idle GC pass failed")

    async def cleanup_once(self) -> List[uuid.UUID]:
        """One idle/abandoned-lease sweep + memory relief + gateway recovery.

        EVERY blocking step runs in a worker thread (``asyncio.to_thread``): close, relief,
        liveness probe, gateway recovery; inline they froze the event loop, ``/healthz``
        included (docs/ISSUES.md Bug 16, audit SRV-1). A judged session is re-judged under
        the pool's lock before its cancel and in its close (``reap``, C1). Returns the
        ids that were closed (for tests/diagnostics).
        """
        now = time.time()
        to_close: List[Tuple[uuid.UUID, str, Optional[str], float]] = []  # why (G22), the judgment (C1)
        poisoned: List[Any] = []

        with self._lock:
            for sid, session in list(self._lru.items()):
                if session.status == SessionStatus.CLOSED:
                    continue
                if getattr(session, "poisoned", False) and not session.leased and not session.in_use:
                    poisoned.append(session)  # released while poisoned (IR-29): its state is unknown
                    continue
                if session.leased:
                    if session.is_idle(self.max_lease_age, now=now):
                        logger.warning(
                            "force-closing abandoned leased session "
                            "session_id=%s lease_id=%s idle_for=%.0fs",
                            sid, session.lease_id, now - session.last_activity,
                        )
                        to_close.append((sid, f"its lease was idle for over {self.max_lease_age:.0f} s "
                                              "(ISABELLE_MAX_LEASE_AGE), so the server closed it", session.lease_id, self.max_lease_age))
                    continue
                if session.is_idle(self.idle_timeout, now=now):
                    to_close.append((sid, f"it was idle for over {self.idle_timeout:.0f} s "
                                          "(ISABELLE_IDLE_TIMEOUT), so the server closed it", None, self.idle_timeout))

        closed: List[uuid.UUID] = []
        for sid, why, lease, bound in to_close:
            if not reap.still_judged(self, sid, lease, bound):  # taken or used since (C1)
                continue
            logger.info("closing idle session session_id=%s", sid)
            try:
                cancel = getattr(self, "cancel_job", None)
                job = None
                if cancel is not None:  # a reaped lease takes its fill job with it (B2)
                    await cancel(sid, stopped_by=StoppedBy.REAP)  # its own end (C1)
                    status = getattr(self, "fill_status", None)
                    job = status(sid) if status is not None else None  # its last state rides on
                    # the holder's 404, as a discard's does (fourth fix round C1)
                if not await asyncio.to_thread(  # re-judged under the pool's lock (C1)
                        self.close_session, sid, require_lease=False, reason=why,
                        still=functools.partial(reap.judged, lease=lease, bound=bound),
                        **({"fill_job": job} if job is not None else {})):
                    continue
                metrics.sessions_evicted.labels("idle").inc()
                closed.append(sid)
            except Exception:
                logger.exception("failed to close idle session session_id=%s", sid)

        for session in poisoned:
            await asyncio.to_thread(discard_state_unknown, session, self, "poisoned and released")

        await self._stop_overdue_kept_runs(now)

        # Attribution + prover-death detection: one /proc scan for every session
        # with a known ML pid (no backend call); a vanished pid is discarded.
        try:
            await asyncio.to_thread(self.sample_sessions_rss)
        except Exception:  # the sweep must never die
            logger.exception("rss sampling failed")
        # The kernel's ranking follows the ladder (L10, F3): every session by its state, the
        # gateway's other provers and solvers. Best effort; never raises.
        await asyncio.to_thread(oom_ranking.rank_pool, self)
        # The tier, read once per sweep whatever the setting (third fix round B3, NET4-2 =
        # MEM4-9): L1 and the sweep's interval follow it with memory management off too (owner
        # Q8: L1 and L10 stay); only the relief depends on management. Never raises.
        read = getattr(getattr(self, "memory", None), "read", None)
        if callable(read):
            try:
                await asyncio.to_thread(read)
            except Exception:  # the sweep must never die
                logger.exception("memory read in the sweep failed")
        alive = self.gateway is None or await asyncio.to_thread(self.gateway_alive)
        if alive:
            # L1 (F1): a full GC in sessions with no operation, once per idle period; at warning
            # and above in every such session, the largest heap first. Before the relief's
            # evictions (L2), as the owner's ladder says (third fix round B2, NET4-4). No GC
            # pass in a sweep that found the gateway dead: its provers went with it.
            await self._await_gc_pass()

        # L2: reclaim idle sessions if the container is under memory pressure, on a reading
        # taken after the GCs, independent of the idle-timeout sweep above.
        if self.memory_management_enabled and not self.memory.can_admit():
            await asyncio.to_thread(
                self._relieve_memory_pressure, self._where("cleanup_once"))

        # Proactively recover a dead gateway (e.g. OOM-killed) so the server
        # doesn't sit bricked until the next create request comes in.
        if not alive:
            logger.error("cleanup detected dead gateway; recovering")
            try:
                await asyncio.to_thread(self._ensure_gateway)
            except Exception:
                logger.exception("background gateway recovery failed")
            return closed
        if self.gateway is not None:
            # Backstop, only on a gateway that just answered the liveness probe
            # (the reaper's own calls are time-bounded too): stop every JVM backend
            # (and its prover) that no registered session or creation in flight
            # owns (backend_reaper.py).
            await asyncio.to_thread(self.reap_orphan_backends)
        return closed

    def start_cleanup_task(self) -> None:
        if self._cleanup_task is None:
            logger.info("starting idle session cleanup task")
            self._cleanup_task = asyncio.create_task(self.cleanup_idle_sessions())

    def get_lru_info(self) -> Dict[str, Any]:
        with self._lock:
            sessions = list(self._lru.values())
            info = {
                "active_sessions": len(sessions),
                "max_pool_size": self.pool_size,
                "busy_sessions": sum(1 for s in sessions if s.in_use),
                "leased_sessions": sum(1 for s in sessions if s.leased),
            }
            info.update(self.rss_totals(sessions))
        # Read memory outside the lock (file reads, no shared state).
        info["memory_management_enabled"] = self.memory_management_enabled
        info.update(self.memory.status_dict())
        info["gateway_alive"] = self.gateway_alive()
        info["max_concurrent_sledgehammer"] = self.max_concurrent_sledgehammer
        return info
