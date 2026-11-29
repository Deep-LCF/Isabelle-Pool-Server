from __future__ import annotations

import asyncio
import hashlib
import hmac
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple, Union

from server.app.automation.sledgehammer_slots import SledgehammerSlots
from server.app.bigstep.build_verify import BuildVerifier
from server.app.core import metrics
from server.app.core.config import Memory, Server, Timeouts
from server.app.core.logging import get_logger, logging_context
from server.app.errors import (
    GatewayUnavailable,
    PoolExhausted,
    Retry,
    SessionBusyError,
    SessionError,
    SessionGone,
    SessionNotFound,
    SessionStartError,
)
from server.app.fill.fill_sorries import FillJobs
from server.app.gateway.backend_reaper import BackendReaper
from server.app.gateway.backend_waits import java_error_line
from server.app.gateway.repl_backend_gateway import ReplBackend, ReplBackendGatewayProcess
from server.app.gateway.threaded_backend import ThreadedBackend
from server.app.gateway.thy_init import DEFAULT_THEORY, Failure, ThyInit
from server.app.memory import memory_hooks, memory_plan, oom_ranking, prover_records
from server.app.memory.atp_attribution import AtpAttribution
from server.app.memory.memory_error import facts_now
from server.app.memory.memory_monitor import MemoryMonitor
from server.app.memory.memory_policy import MemoryPolicy
from server.app.memory.prover_judge import Facts, Trigger, judge
from server.app.memory.session_memory import expiry_fields, memory_fields, refresh_memory
from server.app.sessions import reap
from server.app.sessions.gateway_life import GatewayLife
from server.app.sessions.session_class import MemoryAwareSession
from server.app.sessions.sweep import Sweep
from server.app.smallstep import clean_start
from server.app.smallstep.internal_models import SessionStatus
from server.app.smallstep.session import _Isabelle_Session
from server.app.smallstep.session_ops import mid_operation

logger = get_logger(__name__)


def _lease_hash(lease_id: str) -> str:
    """What an ended-session record keeps of its lease: enough to recognise it, never the id."""
    return hashlib.sha256(lease_id.encode("utf-8")).hexdigest()


# Why ``discard_dead`` ended a session, for its next caller.
ENDED_WHY = {
    "prover_died": "its prover process died (error_kind prover_died), so the server discarded it",
    "session_poisoned": (
        "its state became unknown (error_kind session_poisoned: a backend "
        "connection failed, or a rollback or reset failed), so the server "
        "discarded it"
    ),
}


class SessionManager:
    """The session pool and the composition root: the sessions (``_lru``, under ``_lock``),
    their creation, leases, ends and listing; its components are the reaper, the ATP
    attribution, the memory policy, the fill job registry, the gateway's life and the sweep.

    A session the server ended answers its next call with when and why (404 session_gone), not
    the 404 of an id that never existed. Bounded: the oldest records are forgotten."""

    ENDED_KEEP = 2000

    def __init__(
        self,
        idle_timeout: float = Timeouts.SESSION_IDLE_TIMEOUT,
        pool_size: int = Server.DEFAULT_POOL_SIZE,
        cleanup_interval: float = Timeouts.CLEANUP_INTERVAL,
        initial_sessions: int = Server.INITIAL_SESSIONS,
    ):
        self.idle_timeout = idle_timeout
        self.max_lease_age = Server.MAX_LEASE_AGE
        self.pool_size = pool_size
        self.cleanup_interval = cleanup_interval
        self.initial_sessions = initial_sessions

        self.gateway: Optional[ReplBackendGatewayProcess] = None
        self.thy_init: Optional[ThyInit] = None

        self._lru: "OrderedDict[uuid.UUID, MemoryAwareSession]" = OrderedDict()
        self._lock = threading.Lock()
        # tags of the backend creations in flight (backend_reaper.py), under _lock
        self._creating_tags: Set[str] = set()
        self.reaper: BackendReaper = BackendReaper(self)  # tagged creation and the orphan reaper
        self.creates_in_flight = 0  # backends being created right now (the pool's count)
        # the ended sessions' records (note_ended), the oldest forgotten past ENDED_KEEP
        self._ended: "OrderedDict[uuid.UUID, Tuple[Any, ...]]" = OrderedDict()

        # Container-aware memory management. Gated by ENABLE_MEMORY_MANAGEMENT; the monitor itself
        # is cheap and always constructed so reporting works even when gating is off.
        self.memory_management_enabled: bool = Server.ENABLE_MEMORY_MANAGEMENT
        self.memory: MemoryMonitor = MemoryMonitor()
        # the admission, the relief, the memory facts and the sweep's death scan
        self.memory_policy: MemoryPolicy = MemoryPolicy(self)
        self.heap_pool: Any = None  # set by the app lifespan (builds-in-flight facts)

        # Bound concurrent sledgehammer (heavy ML) calls server-wide. Without
        # this, a burst of simultaneous sledgehammers spikes memory and can
        # OOM-kill the shared gateway JVM (see docs/ISSUES_ARCHIVE.md).
        self.max_concurrent_sledgehammer = Server.MAX_CONCURRENT_SLEDGEHAMMER
        self.slots = SledgehammerSlots(self, Server.MAX_CONCURRENT_SLEDGEHAMMER)
        self.atp = AtpAttribution(self)  # the solvers' memory, attributed to their session
        self.fill: FillJobs = FillJobs(self)  # the fill_sorries jobs, one per session
        # the gateway JVM's start, replacement and liveness
        self.gateway_life: GatewayLife = GatewayLife(self)
        # the periodic sweep: idle reap, death scan, kept runs, ranking, relief, orphan reaper
        self.sweep: Sweep = Sweep(self)

        # Big-step builds: bounded by their own knob (default 1) and gated by
        # memory in verify_big_step_build — not derived from the session pool.
        self.build_verifier = BuildVerifier(
            max_concurrent_builds=Server.MAX_CONCURRENT_BIGSTEP_BUILDS,
            temp_parent=Path("/tmp"),
            oom_kills=lambda: prover_records.oom_count(self),  # the kill rule's count
        )

    async def startup(self) -> None:
        initial_sessions = self.initial_sessions
        if initial_sessions < 0:
            logger.warning("invalid initial_sessions=%s; defaulting to 2", initial_sessions)
            initial_sessions = Server.INITIAL_SESSIONS

        if initial_sessions == 0:
            logger.info("skipping pool pre-warming because initial_sessions=0")

        self.memory_policy.log_capacity_warnings()

        try:
            self.gateway_life.ensure()
        except Exception as e:
            if isinstance(e, GatewayUnavailable):
                raise
            raise GatewayUnavailable(f"gateway startup failed: {e}") from e

        try:
            if self.thy_init is None:
                logger.info("initializing ThyInit")
                self.thy_init = ThyInit()
                logger.info("ThyInit initialized")
        except Exception as e:
            logger.exception("failed to initialize ThyInit")
            raise SessionStartError(f"failed to initialize ThyInit: {e}") from e

        for i in range(initial_sessions):
            try:
                logger.info("pre-warming session %s/%s", i + 1, initial_sessions)
                await self._create_session()
            except Exception as e:
                logger.exception("failed to pre-start session %s", i)
                raise SessionStartError(f"failed to pre-start session {i}: {e}") from e

    async def shutdown(self) -> None:
        logger.info("session manager shutdown started")
        await self.sweep.stop()

        with self._lock:
            sessions = list(self._lru.values())
            self._lru.clear()

        for session in sessions:
            try:
                with logging_context(session_id=session.session_id, field=session.field):
                    logger.info("closing session during shutdown")
                    session.close()
            except Exception:
                logger.exception("failed to close session during shutdown")

        if self.gateway is not None:
            try:
                logger.info("terminating REPL gateway")
                self.gateway.terminate()
            except Exception:
                logger.exception("failed to terminate REPL gateway")
            self.gateway = None

        if self.thy_init is not None:
            try:
                logger.info("cleaning up ThyInit generated files")
                for filename in list(self.thy_init.created_files):
                    try:
                        self.thy_init.cleanup(filename)
                    except Exception:
                        logger.exception("failed to cleanup ThyInit file=%s", filename)
            except Exception:
                logger.exception("failed to cleanup ThyInit")
            self.thy_init = None
        logger.info("session manager shutdown finished")

    async def _create_session(
        self,
        initial_thys: Optional[List[str]] = None,
        field: str = Server.DEFAULT_FIELD,
        lease_id: Optional[str] = None,
        session_dirs: Optional[List[str]] = None,
        task_group: Optional[str] = None,
        dependency_extra: Optional[str] = None,
    ) -> _Isabelle_Session:
        where = "SessionManager._create_session"  # names the asking function in log lines
        # Off the event loop: may spawn the gateway JVM (~40s) and holds a
        # threading lock — inline it and every other request stalls.
        await asyncio.to_thread(self.gateway_life.ensure)
        if self.thy_init is None:
            self.thy_init = ThyInit()

        normalized_field = self._normalize_field(field)
        dependency_theories = self._normalize_theories(initial_thys)
        dependency_key = self.build_dependency_key(
            dependency_theories, normalized_field, extra=dependency_extra
        )
        wrapper_theory: Optional[str] = None

        with logging_context(field=normalized_field):
            try:
                if not dependency_theories:
                    logger.info("creating base session with default %s theory", DEFAULT_THEORY)
                    default_result = self.thy_init.gen_default()
                    if isinstance(default_result, Failure):
                        raise RuntimeError(default_result.err)
                    loaded_theories = [f"$ISABELLE_REPL_HOME/thys/{DEFAULT_THEORY}"]
                else:
                    wrapper_name = self._build_wrapper_theory_name(
                        dependency_theories, normalized_field
                    )
                    logger.info(
                        "generating wrapper theory wrapper=%s dependency_key=%s theories=%s",
                        wrapper_name,
                        dependency_key[:12],
                        dependency_theories,
                    )
                    gen_result = self.thy_init.gen_file(wrapper_name, dependency_theories)
                    if not getattr(gen_result, "data", None):
                        raise RuntimeError(getattr(gen_result, "err", "unknown ThyInit error"))
                    wrapper_theory = f"$ISABELLE_REPL_HOME/thys/{gen_result.data}"
                    loaded_theories = [wrapper_theory]
            except Exception as e:
                logger.exception("failed to prepare initial theory file")
                raise RuntimeError(f"failed to generate initial theory file: {e}") from e

            # One create at a time (memory_plan.create_turn), from the admission until the new
            # session's prover runs and is registered, so the next create's reading includes
            # it; the admission on a fresh reading, before any prover starts; then reserve with
            # no await in between.
            async with memory_plan.create_turn(self):
                return await self._admit_and_create(
                    where,
                    normalized_field,
                    loaded_theories,
                    dependency_theories,
                    dependency_key,
                    wrapper_theory,
                    lease_id,
                    session_dirs,
                    task_group,
                )

    async def _admit_and_create(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        where: str,
        normalized_field: str,
        loaded_theories: List[str],
        dependency_theories: List[str],
        dependency_key: str,
        wrapper_theory: Optional[str],
        lease_id: Optional[str],
        session_dirs: Optional[List[str]],
        task_group: Optional[str],
    ) -> _Isabelle_Session:
        """The admission and the prover's start of one create (the caller holds its turn)."""
        await memory_plan.admit_create(self, where)
        session_id = uuid.uuid4()
        tag = str(session_id)  # the backend's tag in the JVM (backend_reaper.py)
        self.begin_backend_create(tag)
        # Reserved here, the line before the try whose finally releases it
        # (structural: nothing can leak the reservation).
        self.creates_in_flight += 1
        try:
            logger.info("creating raw backend for session_id=%s", session_id)

            def _create_backend() -> ReplBackend:
                # ALL Py4J traffic (including building the ArrayList) stays
                # in this worker thread: a synchronous gateway call on the
                # event loop froze the whole server when the JVM was busy.
                return self.reaper.create_tracked_backend(
                    tag, loaded_theories, session_dirs, normalized_field
                )

            try:
                raw_backend = await asyncio.wait_for(
                    asyncio.to_thread(_create_backend),
                    timeout=Timeouts.SESSION_CREATE,
                )
            except BaseException:  # timeout, error, cancelled request: the JVM may
                self.reaper.abandon_backend_soon(tag)  # still be starting this prover
                raise
            finally:
                # the backend exists (or creation failed): release the reservation
                self.creates_in_flight -= 1
        except TimeoutError:
            # asyncio.TimeoutError alias (3.11+): the request must not
            # outlive a wedged gateway — fail fast with a clean error.
            # The worker thread itself unblocks when the Py4J
            # read_timeout (Repl.PY4J_READ_TIMEOUT) fires.
            logger.error(
                "session backend creation timed out after %.0fs (gateway wedged?)",
                Timeouts.SESSION_CREATE,
            )
            raise GatewayUnavailable(
                "session creation timed out after "
                f"{Timeouts.SESSION_CREATE:.0f}s — gateway unresponsive"
            ) from None
        except Exception as e:
            logger.exception("failed to create raw backend for session_id=%s", session_id)
            raise RuntimeError(f"failed to create raw backend for session {session_id}: {e}") from e

        try:
            backend = ThreadedBackend(raw_backend, name=f"isabelle-{session_id.hex[:8]}")
        except Exception as e:
            self.reaper.abandon_backend_soon(tag)
            logger.exception("failed to create threaded backend for session_id=%s", session_id)
            raise RuntimeError(
                f"failed to create threaded backend for session {session_id}: {e}"
            ) from e

        try:
            session = MemoryAwareSession(  # _Isabelle_Session + memory facts
                session_id=session_id,
                session_theories=dependency_theories,
                loaded_theories=loaded_theories,
                dependency_key=dependency_key,
                wrapper_theory=wrapper_theory,
                session_field=normalized_field,
                backend=backend,
                task_group=task_group,
            )
        except Exception as e:
            try:
                await asyncio.to_thread(backend.close)
            finally:  # also when the request is cancelled during the close
                self.end_backend_create(tag)
            logger.exception("failed to create session object for session_id=%s", session_id)
            raise RuntimeError(
                f"failed to create session object for session {session_id}: {e}"
            ) from e
        # its prover's pid (asked at its start), heap and RSS from the start: never fails a
        # create. The prover runs and no registry owns it yet: any exit here (a cancel) hands
        # it to a closing thread with no await, so no prover is left running.
        try:
            await asyncio.to_thread(refresh_memory, session)
            await asyncio.to_thread(session.prover.read_rss)
            await asyncio.to_thread(memory_hooks.seen_alive, session, self)  # the first sighting
        except BaseException:
            self.reaper.close_unregistered_soon(session, tag)
            raise

        try:
            # The admission reserved this session's place in the pool before its prover
            # started (memory_plan.admit_create), so it is registered with no second check of
            # the pool's size (tests/memory/test_pool_bound.py).
            with self._lock:
                self._lru[session_id] = session
                self._creating_tags.discard(tag)  # owned by the registry from now on
                if lease_id is not None:
                    session.acquire_lease(lease_id)
                self._lru.move_to_end(session_id, last=True)
                oom_ranking.rank_session(session)  # its class now that its lease is attached
        except Exception as e:
            await asyncio.to_thread(session.close)
            logger.exception("failed to register session session_id=%s", session_id)
            raise RuntimeError(f"failed to add session {session_id} to session manager: {e}") from e

        logger.info(
            "session created session_id=%s dependency_key=%s wrapper_theory=%s",
            session_id,
            dependency_key[:12],
            wrapper_theory,
        )
        metrics.sessions_created.inc()
        return session

    # ----- ended sessions, the start failure ----------------------------------------------
    def note_ended(
        self,
        sid: uuid.UUID,
        reason: str,
        lease_id: Optional[str] = None,
        *,
        facts: Optional[Dict[str, Any]] = None,
        **extra: Any,
    ) -> None:
        """Record why a session ended; every end passes here (close, sweep, LRU and memory
        eviction, discard, gateway restart), so its fill job stops and is forgotten here too.
        ``extra`` (a fill job's last state) rides on the 404 of the lease that held
        the session, ``lease_id``, of which only a hash is kept. ``facts`` (a prover end's
        fields, ``prover_judge.Verdict.fields``) ride on every caller's 404."""
        self.fill.cancel_job_nowait(sid)  # every session end prunes the fill registry here
        self.fill.forget_job(sid)
        ended = self._ended
        ended[sid] = (
            reason,
            time.time(),
            extra,
            _lease_hash(lease_id) if lease_id else None,
            dict(facts or {}),
        )
        ended.move_to_end(sid)
        while len(ended) > self.ENDED_KEEP:
            ended.popitem(last=False)

    def pop_ended_locked(
        self, sid: uuid.UUID, reason: str, lease_id: Optional[str] = None, **extra: Any
    ) -> Any:
        """Take a session out of the pool and record why (``extra`` for ``lease_id``'s 404 only,
        as ``note_ended``). Caller holds ``_lock``."""
        self.note_ended(sid, reason, lease_id, **extra)
        return self._lru.pop(sid, None)

    def missing(
        self, sid: uuid.UUID, lease_id: Optional[str] = None, ran: bool = False
    ) -> SessionNotFound:
        """The 404 for an id not in the pool: why it ended, if this server ended it. Session ids
        are public, so the ended session's records go only to the lease that held it.
        ``ran``: the answer to a call that ran while the server ended the session (its result
        is lost), not to a later call."""
        record = self._ended.get(sid)
        if record is None:
            return SessionNotFound(
                f"no session {sid}: it never existed here, or ended before the server's last "
                f"restart or more than {self.ENDED_KEEP} sessions ago; nothing was done"
            )
        reason, at, extra, holder, facts = record
        own = bool(holder and lease_id and hmac.compare_digest(holder, _lease_hash(lease_id)))
        done = (
            "this call ran, and its result was lost with the session"
            if ran
            else "so nothing was done"
        )
        return SessionGone(
            f"session {sid} ended {time.time() - at:.0f} s ago: {reason}; its document and "
            f"checkpoints are gone, {done}: open a new session",
            {**facts, **({"call_ran": True} if ran and facts else {}), **(extra if own else {})}
            or None,
        )

    def discard_dead(
        self, session_id: Any, reason: str = "prover_died", idle_only: bool = False
    ) -> bool:
        """Remove a session whose ML process is gone.

        Marking it CLOSED is not enough: a CLOSED session left in the LRU is
        skipped by the sweep, refused by close_session, keeps its lease and its
        pool slot. Pops under the lock, closes outside it (best effort — the
        backend has nothing to talk to), counts the eviction. Returns False
        when the id is unknown (already gone), or with ``idle_only`` (the sweep) when an
        operation runs on it: its request's own dead-prover check judges it.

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
            verdict = held.prover.prover_end_state.verdict if held is not None else None
            if verdict is not None:  # a call judged this end: the next 404 says the same
                why = verdict.why
            elif held is not None and not (idle_only and mid_operation(held)):
                record = (
                    memory_hooks.record_of(held, self)
                    if reason == "prover_died"
                    else memory_hooks.gateway_ended(held, self)
                )  # unknown, unless the gateway ended
                if record is not None:
                    memory = facts_now(self)
                    verdict = judge(
                        record,
                        Trigger(what="the server's sweep", ran=record.window is not None),
                        Facts(tier=memory.get("state"), memory=memory),
                    )
                    why = verdict.why
        with self._lock:
            held = self._lru.get(session_id)
            if held is None or (idle_only and mid_operation(held)):
                return False
            # its fill job's last state outlives it, read before the end forgets the job, a
            # memory end marked on it first; no final check ran
            extra = reap.ended_job(self, session_id, why, verdict)
            session = self._lru.pop(session_id)
            # its next caller learns why; the job stops and is forgotten there; the job goes to
            # the holder's lease only
            facts = {**verdict.fields(), "call_ran": False} if verdict is not None else None
            self.note_ended(
                session_id, why, getattr(session, "lease_id", None), facts=facts, **extra
            )
        logger.error(
            "discarding dead session session_id=%s reason=%s pid=%s",
            session_id,
            reason,
            session.prover.ml_pid,
        )
        try:
            session.close()
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning("close of dead session %s raised (ignored)", session_id)
        metrics.sessions_evicted.labels(reason).inc()
        metrics.memory_failures.labels(reason).inc()
        return True

    def start_failed(self, where: str, exc: Exception) -> SessionError:
        """A creation that failed: the pool-full and gateway answers keep their 503; any other
        says that nothing was created, and whether a retry can help."""
        if isinstance(exc, (PoolExhausted, GatewayUnavailable)):
            return exc
        line = java_error_line(exc)
        logger.error("%s: the new session could not start: %s", where, line)
        return SessionStartError(  # Session_Manager.failed_load_message: the client's theories
            f"the new session could not start ({line}); nothing was created",
            retry=Retry.CHANGE_INPUT if "did not load" in line else Retry.SAFE,
        )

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
            raise SessionNotFound(
                f"'{session_id}' is not a session id (a UUID); nothing was done"
            ) from e  # a 404 that names no internal type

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
        # (sorted, Cartesian_Space's `transpose` would be Transposition's)
        return list(dict.fromkeys(cleaned))

    def build_dependency_key(
        self, theories: Optional[List[str]], field: Optional[str], extra: Optional[str] = None
    ) -> str:
        normalized_field = self._normalize_field(field)
        normalized_theories = self._normalize_theories(theories)
        # extra: tenancy/heap versioning (task_group + heap fingerprint) —
        # pooling stays per group AND per heap-version. None keeps the plain key.
        base = f"{normalized_field}::{'|'.join(normalized_theories)}"
        if extra:
            base += f"::{extra}"
        return hashlib.sha256(base.encode("utf-8")).hexdigest()

    def _build_wrapper_theory_name(
        self, theories: Optional[List[str]], field: Optional[str]
    ) -> str:
        dep_key = self.build_dependency_key(theories, field)
        return f"wrap_{dep_key[:16]}"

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
                    "background_since": getattr(session, "background_since", None),
                }
                # Expiry + memory: when the reaper would act, and
                # what the session's ML process holds. Never the pid or lease.
                entry.update(expiry_fields(session, now, self.idle_timeout, self.max_lease_age))
                entry.update(memory_fields(session))
                if include_lease:
                    entry["lease_id"] = session.lease_id
                entries.append(entry)
        return entries

    def get_lru_info(self) -> Dict[str, Any]:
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
        info["gateway_alive"] = self.gateway_life.alive()
        info["max_concurrent_sledgehammer"] = self.max_concurrent_sledgehammer
        return info

    # ----- creations in flight (backend_reaper.py) ------------------------------
    def begin_backend_create(self, tag: str) -> None:
        """A creation of the backend ``tag`` starts: the orphan reaper leaves it alone."""
        with self._lock:
            self._creating_tags.add(tag)

    def end_backend_create(self, tag: str) -> None:
        """The creation of ``tag`` is over (registered in ``_lru`` or failed)."""
        with self._lock:
            self._creating_tags.discard(tag)

    def creating(self, tag: str) -> bool:
        """The creation of ``tag`` is still in flight (not abandoned)."""
        with self._lock:
            return tag in self._creating_tags

    def live_tags(self) -> List[str]:
        """The registered sessions' ids and the creations in flight, read under one lock."""
        with self._lock:
            return [str(sid) for sid in self._lru] + list(self._creating_tags)

    # ----- the pool's sessions, for its components (memory_host) ------------------
    def pool_snapshot(self) -> List[Tuple[uuid.UUID, _Isabelle_Session]]:
        """``(session id, session)`` of every session in the pool, read under its lock."""
        with self._lock:
            return list(self._lru.items())

    def idle_and_excess(
        self, size: Callable[[Any], int], adding: int = 1
    ) -> Tuple[List[Tuple[uuid.UUID, int]], int]:
        """Under one hold of the pool's lock: every idle session with no lease, as ``(id,
        size(session))`` in the pool's order, and how many sessions the pool is over
        ``pool_size`` with ``adding`` more (``memory_plan``)."""
        with self._lock:
            idle = [(sid, size(s)) for sid, s in self._lru.items() if not s.in_use and not s.leased]
            return idle, self._excess_locked(adding)

    def pool_excess(self, adding: int = 1) -> int:
        """How many sessions the pool is over ``pool_size`` with ``adding`` more."""
        with self._lock:
            return self._excess_locked(adding)

    def _excess_locked(self, adding: int) -> int:
        """The sessions in the pool, the creations in flight and ``adding``, over ``pool_size``.
        Caller holds ``_lock``."""
        return len(self._lru) + int(self.creates_in_flight) + adding - int(self.pool_size)

    def take_if_idle(self, sid: uuid.UUID, why: str) -> Optional[_Isabelle_Session]:
        """Under the pool's lock: take ``sid`` out of the pool, its end recorded with ``why``
        (``pop_ended_locked``), when it is still idle with no lease; else None (a session taken
        or busy meanwhile is left as it is)."""
        with self._lock:
            sess = self._lru.get(sid)
            if sess is None or sess.in_use or sess.leased:
                return None
            self.pop_ended_locked(sid, why)
            return sess

    def prover_pids(self) -> List[int]:
        """The known provers' pids, read under the pool's lock."""
        with self._lock:
            return [pid for s in self._lru.values() if (pid := s.prover.ml_pid)]

    async def verify_big_step_build(
        self,
        *,
        theory_name: str,
        theory: str,
        dependencies: Optional[List[str]] = None,
        field: Optional[str],
        timeout: float,
    ):
        normalized_field = self._normalize_field(field)

        def admit(within: Optional[float] = None) -> Awaitable[None]:  # bounded
            return self.memory_policy.build_admit("bigstep", within)

        # The memory gate runs inside verify, only on a cache miss (a theory
        # already verified is served from the cache even under pressure).
        return await self.build_verifier.verify(
            theory_name=theory_name,
            theory_text=theory,
            dependencies=dependencies,
            field=normalized_field,
            timeout=timeout,
            admit=admit,
        )

    async def create_leased_session(
        self,
        theories: Optional[List[str]] = None,
        field: str = Server.DEFAULT_FIELD,
        task_group: Optional[str] = None,
        session_dirs: Optional[List[str]] = None,
        dependency_extra: Optional[str] = None,
    ) -> Tuple[_Isabelle_Session, str]:
        lease_id = uuid.uuid4().hex[:12]
        try:
            session = await self._create_session(
                theories,
                field,
                lease_id=lease_id,
                session_dirs=session_dirs,
                task_group=task_group,
                dependency_extra=dependency_extra,
            )
            return session, lease_id
        except Exception as e:  # pool full, memory and gateway keep their 503
            raise self.start_failed("SessionManager.create_leased_session", e) from e

    def _find_and_lease_session_locked(
        self,
        *,
        lease_id: str,
        theories: Optional[List[str]] = None,
        field: Optional[str] = None,
        reuse_dirty: bool = True,
        dependency_extra: Optional[str] = None,
    ) -> Optional[_Isabelle_Session]:
        """Find a matching session and atomically attach the lease while holding the manager
        lock."""
        target_key = self.build_dependency_key(theories, field, extra=dependency_extra)
        for sid, session in reversed(self._lru.items()):
            if session.status != SessionStatus.ACTIVE or getattr(session, "poisoned", False):
                continue  # a poisoned session is never handed out again; the sweep discards it
            if session.leased:
                continue
            if session.dependency_key != target_key:
                continue
            if not reuse_dirty and (
                session.command_history or getattr(session, "__dict__", {}).get("used")
            ):
                continue  # history, or any call under a lease
            if not session.try_acquire_lease(lease_id):
                continue
            clean_start.new_lease(session, self.fill.forget_job)  # the previous holder's state goes
            oom_ranking.rank_session(session)  # leased: 500
            self._lru.move_to_end(sid, last=True)
            logger.info(
                "found existing session and leased it atomically session_id=%s "
                "dependency_key=%s lease_id=%s",
                sid,
                target_key[:12],
                lease_id,
            )
            return session
        return None

    async def acquire_session(
        self,
        theories: Optional[List[str]] = None,
        field: Optional[str] = None,
        reuse_dirty: bool = True,
        task_group: Optional[str] = None,
        session_dirs: Optional[List[str]] = None,
        dependency_extra: Optional[str] = None,
    ) -> Tuple[_Isabelle_Session, bool, str]:
        lease_id = uuid.uuid4().hex[:12]

        with self._lock:
            existing = self._find_and_lease_session_locked(
                lease_id=lease_id,
                theories=theories,
                field=field,
                reuse_dirty=reuse_dirty,
                dependency_extra=dependency_extra,
            )
        if existing is not None:
            logger.info(
                "session leased (reused) session_id=%s lease_id=%s",
                existing.session_id,
                lease_id,
            )
            return existing, True, lease_id

        try:  # a creation that fails says so, not "Internal server error"
            new_session = await self._create_session(
                initial_thys=theories,
                field=field,
                lease_id=lease_id,
                session_dirs=session_dirs,
                task_group=task_group,
                dependency_extra=dependency_extra,
            )
        except Exception as e:
            raise self.start_failed("SessionManager.acquire_session", e) from e
        logger.info(
            "session leased (new) session_id=%s lease_id=%s",
            new_session.session_id,
            lease_id,
        )
        return new_session, False, lease_id

    def release_session(self, session_id: Union[str, uuid.UUID], lease_id: str) -> bool:
        """Release the exclusive lease so the session returns to the pool
        for reuse by a future ``acquire_session`` call.

        Unlike ``close_session``, the backend is kept alive.
        """
        sid = self._normalize_session_id(session_id)
        with self._lock:
            session = self._lru.get(sid)
            if session is None:
                raise self.missing(sid, lease_id)
            if session.status == SessionStatus.CLOSED:
                raise self.missing(sid, lease_id)
            session.require_lease(lease_id)
            if session.in_use:
                raise SessionBusyError(f"Session {sid} is busy and cannot be released")
            self.fill.cancel_job_nowait(
                sid
            )  # after lease + busy checks: a refused release stops no job
            self.fill.forget_job(sid)  # the job was this lease's: the next holder never reads it
            session.release_lease()
            self._lru.move_to_end(sid, last=True)
            oom_ranking.rank_session(session)  # no lease: 800
        with logging_context(session_id=sid, field=session.field):
            logger.info("releasing session lease back to pool")
        return True

    def get_session(
        self,
        session_id: Union[str, uuid.UUID],
        *,
        lease_id: Optional[str] = None,
        require_lease: bool = False,
    ) -> _Isabelle_Session:
        sid = self._normalize_session_id(session_id)
        with self._lock:
            if sid not in self._lru:
                raise self.missing(sid, lease_id)

            session = self._lru[sid]
            if session.status == SessionStatus.CLOSED:
                raise self.missing(sid, lease_id)
            if require_lease:
                session.require_lease(lease_id)

            self._lru.move_to_end(sid, last=True)
            return session

    def close_session(
        self,
        session_id: Union[str, uuid.UUID],
        *,
        lease_id: Optional[str] = None,
        require_lease: bool = True,
        reason: str = "it was closed by its client",
        fill_job: Optional[Dict[str, Any]] = None,
        still: Optional[Callable[[Any], bool]] = None,
    ) -> bool:
        sid = self._normalize_session_id(session_id)
        with self._lock:
            session = self._lru.get(sid)
            if session is None:
                raise self.missing(sid, lease_id)
            if session.status == SessionStatus.CLOSED:
                raise self.missing(sid, lease_id)
            if still is not None and not still(session):  # the reaper's judgment no longer holds
                return False
            if require_lease:
                session.require_lease(lease_id)
            if session.in_use:
                raise SessionBusyError(f"Session {sid} is busy and cannot be closed")
            # after lease + busy checks (a refused close stops no job): the end stops and forgets
            # its fill job
            self.pop_ended_locked(  # its next caller is told why; a reaped job's
                sid,
                reason,
                getattr(session, "lease_id", None),  # last state to its lease only
                **({"fill_job": fill_job} if fill_job is not None else {}),
            )
            if session.in_use:
                self._lru[sid] = session
                self._lru.move_to_end(sid)
                raise SessionBusyError(f"Session {sid} became busy between in_use check and pop")
            if session.leased:
                session.release_lease()
        with logging_context(session_id=sid, field=session.field):
            logger.info("closing session")
            session.close()
        return True
