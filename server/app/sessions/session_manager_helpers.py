"""Helper/lifecycle methods split out of session_manager.py to keep files modular.

`SessionManagerHelpersMixin` is mixed into `SessionManager`
(server/app/sessions/session_manager.py): gateway lifecycle/recovery, value
normalizers, dependency-key builders, memory-pressure relief, idle-cleanup loop, and
read-only info/reporting. All methods reference `self.*` (instance state created in
`SessionManager.__init__`) and are resolved via the MRO at runtime.
"""
from __future__ import annotations

import asyncio
import collections
import functools
import hashlib
import hmac
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Protocol, Tuple, Union

from server.app.gateway.backend_waits import (
    discard_if_poisoned, discard_state_unknown, effective_read_timeout_s, java_error_line)
from server.app.gateway.repl_backend_gateway import ReplBackendGatewayProcess
from server.app.core.config import Memory, Server
from server.app.core.logging import get_logger
from server.app.core import metrics
from server.app.errors import (
    GatewayUnavailable, PoolExhausted, Retry, SessionError, SessionGone, SessionNotFound, SessionStartError)
from server.app.smallstep.session import SessionStatus
from server.app.sessions import reap
from server.app.memory import memory_hooks, memory_plan, oom_ranking, prover_records
from server.app.memory.memory_error import facts_now
from server.app.memory.prover_judge import Facts, Trigger, judge
from server.app.memory.prover_records import Record
from server.app.smallstep import kept_runs, session_ops
from server.app.smallstep.session_ops import mid_operation
from server.app.fill.fill_ends import StoppedBy
from server.app.memory.session_memory import expiry_fields, memory_fields

from server.app.memory.memory_host import HookHost, MemoryHost

if TYPE_CHECKING:
    from server.app.gateway.backend_reaper import BackendReaper

# Single global lock guarding gateway (re)creation across all manager operations.
_gateway_lock = threading.Lock()
logger = get_logger(__name__)


def _lease_hash(lease_id: str) -> str:
    """What an ended-session record keeps of its lease: enough to recognise it, never the id."""
    return hashlib.sha256(lease_id.encode("utf-8")).hexdigest()


def _factory_call(gw, loaded_theories, session_dirs, field: str, tag: str):
    java_list = gw.gateway.jvm.java.util.ArrayList()
    for thy in loaded_theories:
        java_list.add(thy)
    java_dirs = gw.gateway.jvm.java.util.ArrayList()
    for d in session_dirs or []:
        java_dirs.add(d)
    # the tag is registered in the JVM before the prover starts (backend_reaper.py)
    return gw.get_repl_backend_tagged(
        tag, Server.SHOW_STATES, Server.ENABLE_CACHE, Server.MAX_CACHE_SIZE,
        java_list, field, java_dirs,
    )


# Why ``discard_dead`` ended a session, for its next caller (caller-reporting G22).
ENDED_WHY = {
    "prover_died": "its prover process died (error_kind prover_died), so the server discarded it",
    "session_poisoned": ("its state became unknown (error_kind session_poisoned: a backend "
                         "connection failed, or a rollback or reset failed), so the server "
                         "discarded it"),
}


class _Pool(MemoryHost, HookHost, Protocol):
    """What the sweep (``start_cleanup_task``, ``cleanup_idle_sessions``, ``cleanup_once``), the
    gateway's recovery, the dead-prover discard and the pool's info read of the pool they run on
    (``SessionManager``): it is the host of the memory components too."""

    _lock: threading.Lock
    _lru: Any
    _cleanup_task: Optional["asyncio.Task[Any]"]
    idle_timeout: float
    max_lease_age: float
    cleanup_interval: float
    max_concurrent_sledgehammer: int
    memory_management_enabled: bool
    gateway: Any
    thy_init: Any

    @property
    def reaper(self) -> "BackendReaper": ...

    def gateway_alive(self) -> bool: ...

    def _ensure_gateway(self) -> Any: ...

    def _recover_gateway_locked(self, cause: Optional[str] = None, memory: bool = False,
                                killed: bool = False) -> None: ...

    def note_ended(self, sid: uuid.UUID, reason: str, lease_id: Optional[str] = None, *,
                   facts: Optional[Dict[str, Any]] = None, **extra: Any) -> None: ...

    def _where(self, func_name: str) -> str: ...

    def sweep_interval(self) -> float: ...

    async def cleanup_idle_sessions(self) -> None: ...

    async def cleanup_once(self) -> List[uuid.UUID]: ...

    async def _stop_overdue_kept_runs(self, now: float) -> None: ...

    def _relieve_memory_pressure(self, where: str) -> Any: ...

    def close_session(self, session_id: Union[str, uuid.UUID], *, lease_id: Optional[str] = None,
                      require_lease: bool = True, reason: str = ...,
                      fill_job: Optional[Dict[str, Any]] = None,
                      still: Optional[Callable[[Any], bool]] = None) -> bool: ...


class SessionManagerHelpersMixin:
    # Created in SessionManager.__init__ / provided by MemoryPolicyMixin; declared
    # here for the memory-aware listing and sweep code (mypy strict).
    idle_timeout: float
    max_lease_age: float
    _lock: threading.Lock  # SessionManager.__init__
    _lru: Dict[uuid.UUID, Any]
    cleanup_interval: float

    # ----- ended sessions (caller-reporting G22) ---------------------------
    # A session the server ended answers its next call with when and why (404 session_gone),
    # not the 404 of an id that never existed. Bounded: the oldest records are forgotten.
    ENDED_KEEP = 2000

    def note_ended(self, sid: uuid.UUID, reason: str, lease_id: Optional[str] = None, *,
                   facts: Optional[Dict[str, Any]] = None, **extra: Any) -> None:
        """Record why a session ended; every end passes here (close, sweep, LRU and memory
        eviction, discard, gateway restart), so its fill job stops and is forgotten here too
        (J-N2). ``extra`` (a fill job's last state, G18) rides on the 404 of the lease that held
        the session, ``lease_id``, of which only a hash is kept. ``facts`` (a prover end's
        fields, ``prover_judge.Verdict.fields``) ride on every caller's 404."""
        for end_job in ("cancel_job_nowait", "forget_job"):  # every session end prunes the
            fn = getattr(self, end_job, None)                # fill registry here (J-N2)
            if fn is not None:
                fn(sid)
        ended = self.__dict__.setdefault("_ended", collections.OrderedDict())
        ended[sid] = (reason, time.time(), extra, _lease_hash(lease_id) if lease_id else None,
                      dict(facts or {}))
        ended.move_to_end(sid)
        while len(ended) > self.ENDED_KEEP:
            ended.popitem(last=False)

    def pop_ended_locked(self, sid: uuid.UUID, reason: str, lease_id: Optional[str] = None,
                         **extra: Any) -> Any:
        """Take a session out of the pool and record why (``extra`` for ``lease_id``'s 404 only,
        as ``note_ended``). Caller holds ``_lock``."""
        self.note_ended(sid, reason, lease_id, **extra)
        return self._lru.pop(sid, None)

    def missing(self, sid: uuid.UUID, lease_id: Optional[str] = None,
                ran: bool = False) -> SessionNotFound:
        """The 404 for an id not in the pool: why it ended, if this server ended it. Session ids
        are public, so the ended session's records go only to the lease that held it (J11b).
        ``ran``: the answer to a call that ran while the server ended the session (its result
        is lost), not to a later call."""
        record = self.__dict__.get("_ended", {}).get(sid)
        if record is None:
            return SessionNotFound(
                f"no session {sid}: it never existed here, or ended before the server's last "
                f"restart or more than {self.ENDED_KEEP} sessions ago; nothing was done")
        reason, at, extra, holder, facts = record
        own = bool(holder and lease_id and hmac.compare_digest(holder, _lease_hash(lease_id)))
        done = ("this call ran, and its result was lost with the session" if ran else
                "so nothing was done")
        return SessionGone(
            f"session {sid} ended {time.time() - at:.0f} s ago: {reason}; its document and "
            f"checkpoints are gone, {done}: open a new session",
            {**facts, **({"call_ran": True} if ran and facts else {}), **(extra if own else {})}
            or None)

    def discard_dead(self: _Pool, session_id: Any, reason: str = "prover_died",
                     idle_only: bool = False) -> bool:
        """Remove a session whose ML process is gone (plan-review B2).

        Marking it CLOSED is not enough: a CLOSED session left in the LRU is
        skipped by the sweep, refused by close_session, keeps its lease and its
        pool slot. Pops under the lock, closes outside it (best effort — the
        backend has nothing to talk to), counts the eviction. Returns False
        when the id is unknown (already gone), or with ``idle_only`` (the sweep) when an
        operation runs on it: its request's own dead-prover check judges it (SRV-34).

        A dead prover's ``why`` is the judge's: the verdict of the call whose hooks found the end
        (``ProverEndState.verdict``), else judged here from its records (``memory_hooks.record_of``,
        read before the close: the sweep's own finding); a prover that died of memory marks its
        fill job's end ``memory_error`` (``mark_job_memory_error``), and every caller's next 404
        carries the judge's fields. A session whose state became unknown while its gateway's
        process had ended is the gateway's end."""
        why = ENDED_WHY.get(reason, f"the server discarded it ({reason})")
        verdict = None
        if reason in ("prover_died", "session_poisoned"):
            with self._lock:
                held = self._lru.get(session_id)
            verdict = held.prover_end_state.verdict if held is not None else None
            if verdict is not None:  # a call judged this end: the next 404 says the same
                why = verdict.why
            elif held is not None and not (idle_only and mid_operation(held)):
                record = (memory_hooks.record_of(held, self) if reason == "prover_died" else
                          memory_hooks.gateway_ended(held, self))  # unknown, unless the gateway ended
                if record is not None:
                    memory = facts_now(self)
                    verdict = judge(record, Trigger(what="the server's sweep",
                                                    ran=record.window is not None),
                                    Facts(tier=memory.get("state"), memory=memory))
                    why = verdict.why
        with self._lock:
            held = self._lru.get(session_id)
            if held is None or (idle_only and mid_operation(held)):
                return False
            # its fill job's last state outlives it, read before the end forgets the job, a
            # memory end marked on it first; no final check ran
            extra = reap.ended_job(self, session_id, why, verdict)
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

    def _ensure_gateway(self: _Pool):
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
                    gw = self.gateway
                    self._recover_gateway_locked(gw.death_cause, gw.death_memory, gw.death_killed)
                if self.gateway is None:
                    logger.info("starting REPL gateway")
                    self.gateway = ReplBackendGatewayProcess(read_timeout=effective_read_timeout_s())
                    logger.info("REPL gateway started")
        except Exception as e:
            logger.exception("failed to start REPL gateway")
            raise GatewayUnavailable(f"{where}: failed to start REPL gateway: {e}") from e

    def create_raw_backend(self, loaded_theories, session_dirs, field: str, tag: str):
        """The Py4J factory call that starts one session backend (a worker thread),
        tagged with ``tag`` (backend_reaper.py). Sessions start one at a time:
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

    def _recover_gateway_locked(self: _Pool, cause: Optional[str] = None, memory: bool = False,
                                killed: bool = False) -> None:
        """Tear down a dead gateway and its now-invalid sessions so the next
        ``_ensure_gateway`` rebuilds. Caller holds ``_gateway_lock``. ``cause``: why the server
        judged it dead (``ReplBackendGatewayProcess.death_cause``); ``memory``: the JVM's own
        record says it ran out of memory; ``killed``: its process was killed by signal 9. Each
        session's end is judged as the gateway's (``prover_judge``; its kill against the
        session's last sighting alive, the same kill rule as a prover's): its ``why`` for the
        next call, and a fill job's record (``stopped_by: memory_error``, ``memory_scope:
        gateway`` after the gateway's memory end).

        The sessions' backends point at the dead JVM, so close() is best-effort
        only. thy_init is reset and recreated lazily on the next create.
        """
        metrics.gateway_restarts.inc()
        with self._lock:
            dead = list(self._lru.values())
            oom_now = prover_records.oom_count(self)
            for sid, held in list(self._lru.items()):  # a job's last state to its lease (FILLEND6-5)
                verdict = judge(Record(gateway_end="replaced", gateway_cause=cause,
                                       gateway_memory=memory, gateway_killed=killed,
                                       oom_before=held.prover_end_state.oom_seen,
                                       oom_after=oom_now),
                                Trigger("the gateway's replacement", ran=False), Facts())
                self.note_ended(sid, verdict.why, getattr(held, "lease_id", None),
                                facts=verdict.fields(),
                                **reap.ended_job(self, sid, verdict.why, verdict))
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
    def _relieve_memory_pressure(self: _Pool, where: str) -> Any:
        """The sweep's relief at critical: the one procedure a create runs too
        (``memory_plan.relieve``: idle sessions with no lease closed one at a time, the largest
        first, a fresh reading after each, until the reading admits). Returns the last reading,
        or None when another relief or admission was running (it reads after each of its closes;
        the sweep does not wait for it). Synchronous: call it in a worker thread. Leased sessions
        are never touched."""
        return memory_plan.relieve_unless_running(self, where, "sweep")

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

    async def cleanup_idle_sessions(self: _Pool) -> None:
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

    async def cleanup_once(self: _Pool) -> List[uuid.UUID]:
        """One idle/abandoned-lease sweep + memory relief + gateway recovery.

        EVERY blocking step runs in a worker thread (``asyncio.to_thread``): close, relief,
        liveness probe, gateway recovery; inline they froze the event loop, ``/healthz``
        included (docs/ISSUES.md Bug 16, audit SRV-1). A judged session is re-judged under
        the pool's lock before its cancel and in its close (``reap``, C1). Returns the
        ids that were closed (for tests/diagnostics).
        """
        # The gateway first: a gateway that died ends every session on it, each told with the
        # gateway's cause before any of its provers is judged; then the pool is empty.
        if self.gateway is not None and not await asyncio.to_thread(self.gateway_alive):
            logger.error("cleanup detected dead gateway; recovering")
            try:
                await asyncio.to_thread(self._ensure_gateway)
            except Exception:
                logger.exception("background gateway recovery failed")
            return []

        # The death scan next: a dead prover is told as its end, never reaped as idle nor reset
        # as a kept run with a false reason (one /proc scan for the known pids; attribution too).
        try:
            await asyncio.to_thread(self.memory_policy.sample_sessions_rss)
        except Exception:  # the sweep must never die
            logger.exception("rss sampling failed")

        now = time.time()
        to_close: List[Tuple[uuid.UUID, str, Optional[str], float, float]] = []  # why (G22), the judgment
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
                                              "(ISABELLE_MAX_LEASE_AGE), so the server closed it", session.lease_id, self.max_lease_age,
                                         session.last_activity))
                    continue
                if session.is_idle(self.idle_timeout, now=now):
                    to_close.append((sid, f"it was idle for over {self.idle_timeout:.0f} s "
                                          "(ISABELLE_IDLE_TIMEOUT), so the server closed it", None, self.idle_timeout,
                                     session.last_activity))

        closed: List[uuid.UUID] = []
        for sid, why, lease, bound, seen in to_close:
            if not reap.still_judged(self, sid, lease, bound, seen):  # taken or used since (C1)
                continue
            logger.info("closing idle session session_id=%s", sid)
            try:
                cancel = getattr(self, "cancel_job", None)
                extra: Dict[str, Any] = {}
                if cancel is not None:  # a reaped lease takes its fill job with it (B2)
                    if await cancel(sid, stopped_by=StoppedBy.REAP):  # its own end (C1)
                        with self._lock:  # the stopped job's last step is no use by the holder
                            seen = getattr(self._lru.get(sid), "last_activity", seen)
                    extra = reap.ended_job(self, sid, why)  # its last state rides on the
                    # holder's 404, as a discard's does (fourth fix round C1, FILLEND7-4)
                if not await asyncio.to_thread(  # re-judged under the pool's lock (C1)
                        self.close_session, sid, require_lease=False, reason=why,
                        still=functools.partial(reap.judged, lease=lease, bound=bound, seen=seen),
                        **extra):
                    continue
                metrics.sessions_evicted.labels("idle").inc()
                closed.append(sid)
            except Exception:
                logger.exception("failed to close idle session session_id=%s", sid)

        for session in poisoned:
            await asyncio.to_thread(discard_state_unknown, session, self, "poisoned and released")

        await self._stop_overdue_kept_runs(now)
        # The kernel's ranking follows the ladder (L10, F3): every session by its state, the
        # gateway's other provers and solvers. Best effort; never raises.
        await asyncio.to_thread(oom_ranking.rank_pool, self)
        # The tier, read here whatever the setting: the sweep's interval follows it; only the
        # relief depends on memory management, and it reads again. Never raises.
        read = getattr(getattr(self, "memory", None), "read", None)
        if callable(read):
            try:
                await asyncio.to_thread(read)
            except Exception:  # the sweep must never die
                logger.exception("memory read in the sweep failed")
        # The relief: reclaim idle sessions if the container is under memory pressure,
        # independent of the idle-timeout sweep above.
        if self.memory_management_enabled and not self.memory.can_admit():
            await asyncio.to_thread(
                self._relieve_memory_pressure, self._where("cleanup_once"))

        if self.gateway is not None:
            # Backstop, only on a gateway that just answered the liveness probe
            # (the reaper's own calls are time-bounded too): stop every JVM backend
            # (and its prover) that no registered session or creation in flight
            # owns (backend_reaper.py).
            await asyncio.to_thread(self.reaper.reap_orphan_backends)
        return closed

    def start_cleanup_task(self: _Pool) -> None:
        if self._cleanup_task is None:
            logger.info("starting idle session cleanup task")
            self._cleanup_task = asyncio.create_task(self.cleanup_idle_sessions())

    def get_lru_info(self: _Pool) -> Dict[str, Any]:
        with self._lock:
            sessions = list(self._lru.values())
            info: Dict[str, Any] = {
                "active_sessions": len(sessions),
                "max_pool_size": self.pool_size,
                "busy_sessions": sum(1 for s in sessions if s.in_use),
                "leased_sessions": sum(1 for s in sessions if s.leased),
            }
            info.update(self.memory_policy.rss_totals(sessions))
        # Read memory outside the lock (file reads, no shared state).
        info["memory_management_enabled"] = self.memory_management_enabled
        info.update(self.memory.status_dict())
        info["gateway_alive"] = self.gateway_alive()
        info["max_concurrent_sledgehammer"] = self.max_concurrent_sledgehammer
        return info
