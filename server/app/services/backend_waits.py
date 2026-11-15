"""Python waits on backend calls, derived from the call's JVM budgets (REPL-11; decision D1
R2 and D12, the narrow commit), and the one "state unknown -> discard" rule.

Every Python wait on a backend call must outlast the JVM's own budgets for that call, or
Python gives up first and reports an error for work the JVM then completes (REPL-11: a
verify_chunk kept a chunk and still answered with an error). The rule, one place:

    wait = request budget + the call's probe budgets + Timeouts.BACKEND_GRACE_S

Narrow commit: the three report calls, whose JVM work is the request budget plus at most
two post-report probes (``in_proof``, then ``open_subgoals``), each bounded by the probe
budget Python passes (``probe_budget_ms``). The widened commit (D12) adds the other calls.
"""

from __future__ import annotations

import concurrent.futures
from typing import Any, Callable, Dict, Optional

from server.app.core.config import Repl, Timeouts
from server.app.core.logging import get_logger
from server.app.errors import BackendTimeout, SessionNotFound
from server.app.services.threaded_backend import T, ThreadedBackend

logger = get_logger(__name__)

ERROR_KIND_PROBE_FAILED = "probe_failed"
ERROR_KIND_SESSION_POISONED = "session_poisoned"


def probe_budget_s() -> float:
    """The budget of one post-report probe (s): Repl.SUBGOALS_TIMEOUT_S."""
    return float(Repl.SUBGOALS_TIMEOUT_S)


def probe_budget_ms() -> int:
    """What Python passes to the report calls as ``probe_budget_ms``."""
    return int(probe_budget_s() * 1000)


def report_call_wait_s(timeout: float) -> float:
    """The wait for a report call: its budget, two probes, the grace."""
    return max(0.0, timeout) + 2 * probe_budget_s() + Timeouts.BACKEND_GRACE_S


# The calls this module covers, with the JVM budgets their wait accounts for.
WAITS: Dict[str, str] = {
    "verify_chunk": "request budget + in_proof + open_subgoals (probe_budget_ms each)",
    "step_chunk_report": "request budget + in_proof + open_subgoals (probe_budget_ms each)",
    "sync_document": "request budget + in_proof + open_subgoals (probe_budget_ms each)",
}


def call_backend(backend: ThreadedBackend, session_id: Any, fn: Callable[[], T],
                 timeout: Optional[float] = None) -> T:
    """Run ``fn`` on the session's worker and wait at most ``timeout`` (s)."""
    fut: concurrent.futures.Future[T] = backend.submit(fn)
    try:
        return fut.result(timeout=timeout)
    except TimeoutError:
        raise BackendTimeout(f"Backend call timed out after {timeout:.1f}s") from None
    except RuntimeError as e:
        # A session looked up via get_session can be closed/evicted before the
        # operation reaches the worker; report that truthfully as a retryable 404.
        if "shutting down" in str(e) or "shut down before job executed" in str(e):
            raise SessionNotFound(
                f"Session {session_id} was closed while the request was in flight"
            ) from None
        raise


def discard_state_unknown(session: Any, session_manager: Any, why: str) -> None:
    """The session's state is unknown (a failed rollback; later also a Py4J error, D11):
    discard it on the prover-died path, so the next call gets 404. The response carries
    error_kind ``session_poisoned`` (owner, 2026-11-15)."""
    logger.error("session state unknown session_id=%s (%s); discarding", session.session_id, why)
    try:
        session_manager.discard_dead(session.session_id, reason=ERROR_KIND_SESSION_POISONED)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("discard of session %s failed", session.session_id)
