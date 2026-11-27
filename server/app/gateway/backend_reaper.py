"""No prover outlives its session: tagged backend creation and the orphan reaper.

Every session backend is created with a tag (its session id) that the gateway
JVM registers BEFORE the prover starts (repl_backend_gateway.scala, "Tagged
backends and the reaper"). That gives three guarantees the untagged factory did
not have:

- A creation the server gives up on (``Timeouts.SESSION_CREATE``, an error) is
  stopped in the JVM by its tag (``abandon_backend``), even while it is still
  starting; a backend that arrives after the server gave up is exited at once.
- The cleanup sweep calls ``reap_orphan_backends``: the JVM stops every tagged
  backend whose tag is neither in the session registry (``_lru``) nor in a
  creation in flight. This is the backstop for any path that drops a session
  without stopping its prover.
- Race freedom of the reaper: the JVM numbers registrations; the sweep reads the
  fence (the current number) BEFORE it reads the live set, and the JVM reaps only
  registrations at or before the fence. A creation adds its tag to the pool's
  creations in flight before the factory call registers it, and the tag leaves
  them only after it is in the pool's registry (or the creation failed), so a live
  backend is never reaped.

``BackendReaper`` is a component of the pool (``SessionManager.reaper``); it reads the pool
through ``ReaperHost`` at call time.
"""
from __future__ import annotations

import concurrent.futures
import threading
from typing import Any, List, Optional, Protocol, runtime_checkable

from server.app.core.logging import get_logger
from server.app.gateway.repl_backend_gateway import ReplBackendGatewayProcess

logger = get_logger(__name__)


@runtime_checkable
class BackendFactory(Protocol):  # pylint: disable=too-few-public-methods
    """The factory call that starts one tagged session backend (the pool's gateway life)."""

    def create_raw_backend(self, loaded_theories: Any, session_dirs: Any, field: str,
                           tag: str) -> Any: ...


@runtime_checkable
class ReaperHost(Protocol):
    """What the reaper reads of the pool (``SessionManager``): its gateway, the factory call
    (``gateway_life``), and the creations in flight with the registered sessions, each read
    under the pool's lock."""

    @property
    def gateway(self) -> Optional[ReplBackendGatewayProcess]: ...

    @property
    def gateway_life(self) -> BackendFactory: ...

    def end_backend_create(self, tag: str) -> None: ...

    def creating(self, tag: str) -> bool: ...

    def live_tags(self) -> List[str]: ...


class BackendReaper:
    """Tagged creation and the orphan reaper (see the module docstring)."""

    #: Bound on the reaper's Py4J round trip (seconds).
    REAP_CALL_TIMEOUT_S: float = 10.0

    def __init__(self, host: ReaperHost) -> None:
        self.host = host

    def create_tracked_backend(self, tag: str, loaded_theories, session_dirs, field: str):
        """Worker-thread body of a session creation: the tagged factory call. When
        the server gave up on this creation meanwhile (``abandon_backend``), the
        backend that arrives late is exited here and the call fails."""
        raw = self.host.gateway_life.create_raw_backend(loaded_theories, session_dirs, field,
                                                        tag=tag)
        if not self.host.creating(tag):  # abandoned
            logger.warning("backend %s arrived after its creation was abandoned; exiting it", tag)
            try:
                raw.exit()
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("exit of abandoned backend %s failed", tag)
            raise RuntimeError(f"backend {tag} was abandoned during creation")
        return raw

    def abandon_backend(self, tag: str) -> None:
        """Give up on the creation of ``tag``: forget it and stop it in the JVM
        (also while it is still starting). Best effort; blocking (Py4J)."""
        self.host.end_backend_create(tag)
        gw = self.host.gateway
        if gw is None:
            return
        try:
            if gw.close_backend(tag):
                logger.warning("stopped abandoned backend %s", tag)
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.warning("could not stop abandoned backend %s: %s: %s", tag, type(e).__name__, e)

    def abandon_backend_soon(self, tag: str) -> None:
        """``abandon_backend`` without blocking the caller (an event-loop path,
        possibly a cancelled request): the tag is forgotten at once, the JVM call
        runs on a daemon thread."""
        self.host.end_backend_create(tag)
        threading.Thread(
            target=self.abandon_backend, args=(tag,), name=f"abandon-{tag[:8]}", daemon=True
        ).start()

    def close_unregistered_soon(self, session: Any, tag: str) -> None:
        """Close a session whose prover runs but which no registry owns yet (a create cancelled
        after its prover started), without blocking the caller: the close runs on a daemon
        thread, so the cancel is neither delayed nor replaced by the close's own error. The tag
        stays a creation in flight until the close returns, so the orphan reaper leaves the
        backend to this close."""
        def run() -> None:
            try:
                session.close()
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("closing an unregistered session failed tag=%s", tag)
            finally:
                self.host.end_backend_create(tag)

        threading.Thread(target=run, name=f"close-{tag[:8]}", daemon=True).start()

    def reap_orphan_backends(self) -> List[str]:
        """Stop every JVM backend that no registered session and no creation in
        flight owns. Blocking (Py4J); the sweep runs it in a worker thread."""
        gw = self.host.gateway
        if gw is None:
            return []
        def reap() -> List[str]:
            fence = gw.reap_fence()  # BEFORE the live set (see module docstring)
            live = self.host.live_tags()
            return list(gw.reap_backends(live, fence))

        # Bounded: a wedged JVM answers a Py4J call only at PY4J_READ_TIMEOUT
        # (15 min), which must not hold up the sweep (gateway recovery, idle and
        # memory reclaim). The call thread is left to finish on its own.
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            reaped = pool.submit(reap).result(timeout=self.REAP_CALL_TIMEOUT_S)
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.warning("orphan backend reaper failed: %s: %s", type(e).__name__, e)
            return []
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        for tag in reaped:
            logger.error(
                "reaped orphan backend %s: its session is no longer registered, "
                "but its prover was still running", tag,
            )
        return reaped
