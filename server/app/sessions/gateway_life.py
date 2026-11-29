"""The gateway's life (``SessionManager.gateway_life``): the gateway JVM started on first use
and replaced when it died or is wedged (every session on it ends then, each told the gateway's
cause), the factory call that starts one session backend, and the liveness probe with its short
cache. The process itself stays the pool's attribute (``SessionManager.gateway``): every reader
sees a replacement at once.
"""

# pylint: disable=protected-access  # the pool's registry and lock: this module is part of the pool
from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any, List, Optional

import py4j.protocol

from server.app.core import metrics
from server.app.core.config import Server
from server.app.core.logging import get_logger
from server.app.errors import BackendError, GatewayUnavailable
from server.app.gateway.backend_waits import effective_read_timeout_s, java_error_line
from server.app.gateway.repl_backend_gateway import ReplBackendGatewayProcess
from server.app.memory import prover_records
from server.app.memory.prover_judge import Facts, Trigger, judge
from server.app.memory.prover_records import Record
from server.app.sessions import reap

if TYPE_CHECKING:
    from server.app.sessions.session_manager import SessionManager

# Single global lock guarding gateway (re)creation across all manager operations.
_gateway_lock = threading.Lock()
logger = get_logger(__name__)


def _factory_call(
    gw: Any, loaded_theories: List[str], session_dirs: Optional[List[str]], field: str, tag: str
) -> Any:
    java_list = gw.gateway.jvm.java.util.ArrayList()
    for thy in loaded_theories:
        java_list.add(thy)
    java_dirs = gw.gateway.jvm.java.util.ArrayList()
    for d in session_dirs or []:
        java_dirs.add(d)
    # the tag is registered in the JVM before the prover starts (backend_reaper.py)
    return gw.get_repl_backend_tagged(
        tag,
        Server.SHOW_STATES,
        Server.ENABLE_CACHE,
        Server.MAX_CACHE_SIZE,
        java_list,
        field,
        java_dirs,
    )


class GatewayLife:
    """The gateway's start, replacement and liveness for one pool (see the module docstring)."""

    #: Seconds a functional liveness result is cached, so health probes don't
    #: pay a Py4J round-trip per request.
    _ALIVE_PROBE_CACHE_S: float = 5.0

    def __init__(self, pool: "SessionManager") -> None:
        self.pool = pool
        self._alive_probe = False  # the last liveness answer and its time (the cache)
        self._alive_probe_ts = 0.0

    def ensure(self) -> None:
        """Start the gateway JVM when there is none, and replace it first when it is dead or
        wedged (``recover_locked``). Blocking (it may start a JVM): a worker thread."""
        try:
            with _gateway_lock:
                # If the gateway JVM died (e.g. OOM-killed under a sledgehammer
                # burst) or is wedged alive (its Event_Timer cancelled), its
                # sessions are all invalid. Purge them and rebuild instead of
                # leaving the server bricked with 500s.
                if self.pool.gateway is not None and not self.pool.gateway.is_alive():
                    logger.error("REPL gateway is dead or wedged (probe failed); recovering")
                    gw = self.pool.gateway
                    self.recover_locked(gw.death_cause, gw.death_memory, gw.death_killed)
                if self.pool.gateway is None:
                    logger.info("starting REPL gateway")
                    self.pool.gateway = ReplBackendGatewayProcess(
                        read_timeout=effective_read_timeout_s()
                    )
                    logger.info("REPL gateway started")
        except Exception as e:
            logger.exception("failed to start REPL gateway")
            raise GatewayUnavailable(f"failed to start REPL gateway: {e}") from e

    def create_raw_backend(
        self, loaded_theories: List[str], session_dirs: Optional[List[str]], field: str, tag: str
    ) -> Any:
        """The Py4J factory call that starts one session backend (a worker thread),
        tagged with ``tag`` (backend_reaper.py). Sessions start one at a time:
        the whole call holds the gateway lock."""
        with _gateway_lock:
            return _factory_call(self.pool.gateway, loaded_theories, session_dirs, field, tag)

    def read_theory_header(self, text: str) -> str:
        """Isabelle's read of a theory header through the gateway, as its JSON (Scala
        ``Thy_Parsing.header_json``; no session). Blocking: a worker thread. While no gateway
        answers (it starts, or is being replaced) nothing is read: 503 ``gateway_unavailable``
        with ``Retry-After``."""
        gw = self.pool.gateway
        if gw is None or not self.alive():
            raise GatewayUnavailable(
                "the gateway is starting or being replaced, so the header "
                "was not read: retry after a few seconds"
            )
        try:
            return gw.read_theory_header(text)
        except py4j.protocol.Py4JNetworkError:
            raise GatewayUnavailable(
                "the gateway did not answer, so the header was not read: retry after a few seconds"
            ) from None
        except py4j.protocol.Py4JJavaError as e:
            raise BackendError(f"the backend failed: {java_error_line(e)}") from None

    def alive(self) -> bool:
        """The gateway answers its liveness probe (cached ``_ALIVE_PROBE_CACHE_S``)."""
        gw = self.pool.gateway
        if gw is None:
            return False
        now = time.monotonic()
        if now - self._alive_probe_ts < self._ALIVE_PROBE_CACHE_S:
            return self._alive_probe
        try:
            alive = gw.is_alive()
        except Exception as e:
            # Never swallow silently: a probe that ERRORS (rather than answers
            # False) is exactly the wedge signature we need to diagnose.
            logger.warning("gateway liveness probe raised: %s: %s", type(e).__name__, e)
            alive = False
        self._alive_probe, self._alive_probe_ts = alive, now
        return alive

    def recover_locked(
        self, cause: Optional[str] = None, memory: bool = False, killed: bool = False
    ) -> None:
        """Tear down a dead gateway and its now-invalid sessions so the next
        ``ensure`` rebuilds. Caller holds ``_gateway_lock``. ``cause``: why the server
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
        with self.pool._lock:
            dead = list(self.pool._lru.values())
            oom_now = prover_records.oom_count(self.pool)
            for sid, held in list(self.pool._lru.items()):  # a job's last state to its lease
                verdict = judge(
                    Record(
                        gateway_end="replaced",
                        gateway_cause=cause,
                        gateway_memory=memory,
                        gateway_killed=killed,
                        oom_before=held.prover.prover_end_state.oom_seen,
                        oom_after=oom_now,
                    ),
                    Trigger("the gateway's replacement", ran=False),
                    Facts(),
                )
                self.pool.note_ended(
                    sid,
                    verdict.why,
                    getattr(held, "lease_id", None),
                    facts=verdict.fields(),
                    **reap.ended_job(self.pool, sid, verdict.why, verdict),
                )
            self.pool._lru.clear()
        logger.error("purging %d session(s) belonging to the dead gateway", len(dead))
        for s in dead:
            try:
                s.close()
            except Exception:
                pass  # backend is dead; nothing to talk to
        old = self.pool.gateway
        self.pool.gateway = None
        self.pool.thy_init = None
        if old is not None:
            try:
                old.terminate()
            except Exception:
                pass
