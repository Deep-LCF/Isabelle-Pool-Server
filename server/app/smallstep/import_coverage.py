"""Do a session's theories cover the imports a client asks ``enter_theory`` for?

IPS fixes a session's theory context when the session is acquired: a node's
context comes from the wrapper theory that imports the session's theories,
and the imports in the node's own header only gate loading (Scala
``Edit_Utils.get_thy_header_edits``). A request for imports outside that
context used to be accepted silently, and the theory was then checked
without them (training-metrics review afd3de9: a corpus replay on ``Main``
sessions; the July HOL-Analysis small-step run, 2 of 93 files). The backend
answers from Isabelle's own import graph (``Repl_Session.uncovered_imports``);
the route turns a non-empty answer into a 409.
"""

from __future__ import annotations

import concurrent.futures

from typing import Any, List, Optional, Protocol, Sequence

from server.app.core import budgets
from server.app.core.config import Timeouts
from server.app.core.logging import get_logger
from server.app.errors import HeaderFailed, HeaderTimedOut, Refused, Retry, SessionError, State
from server.app.smallstep.success_checker import step_flags
from server.app.gateway.threaded_backend import ThreadedBackend

logger = get_logger(__name__)

HEADER_FAILED_PREFIX = "theory header failed"
UNJUDGED_PREFIX = "?unjudged"  # the backend could not complete the ancestry


class _BackendHolder(Protocol):  # pylint: disable=too-few-public-methods
    """What ``uncovered_imports`` needs of a session: its typed backend, so the
    backend call below is checked against the ``ReplBackend`` Protocol."""

    @property
    def backend(self) -> ThreadedBackend:
        """The session's worker-thread backend."""


def uncovered_imports(session: _BackendHolder, imports: Sequence[str]) -> List[str]:
    """The requested imports outside the session's context (empty when all are
    covered, or when the backend cannot judge them: unqualified project names,
    an ancestry it cannot complete). The backend walks the session's wrapper
    theory; ``session.theories`` are its fallback roots."""
    theories = [str(t) for t in (getattr(session, "theories", None) or [])]
    wanted = [str(i) for i in imports if str(i).strip()]
    if not wanted:
        return []
    raw = session.backend.raw
    fut = session.backend.submit(
        lambda: raw.uncovered_imports("\n".join(theories), "\n".join(wanted))
    )
    try:  # its own budget + the grace (D12); on expiry fail open, as an unjudged import
        out = fut.result(timeout=budgets.COVERAGE_TIMEOUT_S + Timeouts.BACKEND_GRACE_S)
    except concurrent.futures.TimeoutError:
        started = not fut.cancel()  # a job that never started will not run
        logger.warning(
            "import coverage not judged in time (enter_theory proceeds) session=%s "
            "imports=%s job=%s", getattr(session, "session_id", None), wanted,
            "running" if started else "cancelled before it started")
        return []
    lines = [line for line in str(out or "").split("\n") if line.strip()]
    for line in lines:
        if line.startswith(
            UNJUDGED_PREFIX
        ):  # fail-open: visible in the log (5a4ff3a S1)
            logger.warning(
                "import coverage not judged (enter_theory proceeds) session=%s "
                "theories=%s imports=%s: %s",
                getattr(session, "session_id", None),
                theories,
                wanted,
                line,
            )
    return [line for line in lines if not line.startswith(UNJUDGED_PREFIX)]


def header_failure(error: Optional[str], hdr: Any) -> SessionError:
    """The error of a header step that failed, carrying the step's own ``timed_out``, which the
    memory classifier reads (round 2 fixes A2)."""
    err = SessionError(error=f"{HEADER_FAILED_PREFIX}: {error}", execution_time=0.0)
    err.timed_out = step_flags(hdr)["timed_out"]
    return err


def is_header_failure(exc: BaseException) -> bool:
    """A server-built header's own failure (``header_failure``); a typed subclass
    (SessionNotFound, ...) keeps its own handling."""
    plain = type(exc) is SessionError  # pylint: disable=unidiomatic-typecheck  (exact type)
    return plain and str(getattr(exc, "error", None) or exc).startswith(HEADER_FAILED_PREFIX)


def as_header_failed(exc: SessionError, reset: bool = False) -> SessionError:
    """A header Isabelle rejected (an import it cannot load, a malformed name)
    becomes HeaderFailed (422); a header whose own step budget expired (its ``timed_out`` flag,
    never its text) becomes HeaderTimedOut (504); every typed subclass (SessionNotFound, ...)
    keeps its own handling. A memory error is decided by the
    prover's records before this (``routes/execution.header_answer`` reads Poly/ML's out-of-store
    line)."""
    msg = str(exc.error or exc)
    if not is_header_failure(exc):
        return exc
    if exc.timed_out:  # its own budget expired: the step was undone, not refused
        undone = ("the load reset the document first, so it is empty now" if reset else
                  "the header was rolled back, so no theory is begun")
        return HeaderTimedOut(f"{msg}; {undone}: retry with a larger timeout",
                              State.RESET if reset else State.ROLLED_BACK)
    if reset:  # a document load reset the document before its header failed (G13)
        return HeaderFailed(error=f"{msg}; the load reset the document first, so it is empty now: "
                                  "send the load again with corrected imports",
                            execution_time=exc.execution_time, state=State.RESET)
    return HeaderFailed(  # the backend inserts nothing for a rejected header (G9, G10)
        error=f"{msg}; the theory is entered but not begun: call enter_theory again with "
              "corrected imports", execution_time=exc.execution_time, state=State.UNCHANGED)


def begun_with(session: Any, thy_name: str, header: str, timeout: Optional[float]) -> bool:
    """Before ``enter_theory`` inserts its header (audit F14): False when the theory's node is
    empty (insert it); True when the node holds exactly this header, as after a retry whose
    first try ran (nothing to do); otherwise a 409 and nothing inserted. Isabelle refuses a
    second ``theory`` command, the permissive mode kept the refused one, and the answer's
    advice to call again failed the same way for ever."""
    res = session.get_source(timeout)
    text = (res.total_output() if hasattr(res, "total_output") else str(res or "")).strip()
    if not text:
        return False
    if text == header.strip():
        return True
    raise Refused(409, "theory_already_begun", f"theory {thy_name} already holds text, so no theory "
                  "header can begin it again; nothing was inserted: load a document (PUT …/document) "
                  "to replace it, call enter_theory without imports to continue it, or open a new "
                  "session", State.UNCHANGED, Retry.CHANGE_INPUT)
