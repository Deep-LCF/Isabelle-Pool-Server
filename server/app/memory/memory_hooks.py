"""Request-path memory hooks for the execution routes and the fill job (plan §2.B part 3).

Lives in ``services`` so the fill job (a service) can use it without importing the
API layer (fill_sorries plan review S2); ``api/v1/memory_hooks.py`` re-exports it.

``run_with_memory_hooks`` wraps a backend call IN THE SAME WORKER THREAD
(never on the event loop — plan-review f1fb31a B2): the call, then the
dead-prover check (``/proc`` + start time when the pid is known, else
Isabelle's ``Session.phase`` — B1), then a read of the prover's pid (while unknown) and heap
figures from the JVM (``refresh_memory``; skipped on a corpse). A dead prover can answer a step with
stale output, so its result is overridden to a failure with
``error_kind="prover_died"`` and the session is discarded (next call 404). Before the discard the
prover's own records of its death are read and kept on the session (``prover_records``: Poly/ML's
out-of-store line since the call began, else Isabelle's return code; and whether the cgroup's
OOM-kill count rose during the call), for the call's answer and the discard's ``why``.
Error texts are labelled with ``classify_error_kind`` so a client can tell
"out of memory" from a proof error.
"""

from __future__ import annotations

import contextlib
import time
from typing import Any, Callable, Optional, Tuple, TypeVar

from server.app.core.logging import get_logger
from server.app.errors import SessionGone, SessionPoisoned
from server.app.gateway.backend_waits import (
    POISONED_TEXT,
    discard_state_unknown,
)
from server.app.errors import ERROR_KIND_SESSION_POISONED
from server.app.memory import prover_records
from server.app.memory.session_memory import (
    check_prover_dead,
    refresh_memory,
    prover_dead,
)
from server.app.smallstep.success_checker import (
    classify_error_kind,
)
from server.app.errors import ERROR_KIND_PROVER_DIED

logger = get_logger(__name__)

T = TypeVar("T")

def died_text(session: Any) -> str:
    """The answer of a call whose prover died (``error_kind prover_died``): how it ended, in
    Isabelle's words, or that the server could not read it."""
    death = prover_records.death_of(session) or prover_records.ProverDeath()
    return death.died_text()


def _discard(session: Any, session_manager: Any, began: Optional[float] = None,
             oom_before: Optional[int] = None) -> None:
    """Read the dead prover's records (kept on the session), then discard the session."""
    try:
        prover_records.remember(session, prover_records.read_death(
            session, began, session_manager, oom_before))
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("reading the dead prover's records failed for %s", session.session_id)
    logger.error("prover died session_id=%s; discarding", session.session_id)
    try:
        session_manager.discard_dead(session.session_id)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("discard_dead failed for %s", session.session_id)


def run_with_memory_hooks(
    fn: Callable[[], T], session: Any, session_manager: Any
) -> Tuple[Optional[T], Optional[str]]:
    """Run ``fn`` (a blocking backend call) bracketed by the hooks. Returns
    ``(result, override)`` where ``override`` is ``"prover_died"`` or None
    (``result`` is None when the call was skipped). Call via ``asyncio.to_thread``.

    - pid known and its process gone (microseconds): skip the backend entirely
      — a corpse would otherwise burn the whole subgoal budget (review bb1ec6b S1);
    - ``fn`` raised on a dead prover (e.g. sledgehammer timing out on a corpse):
      discard and answer 404 like the next call would (S2);
    - after a normal return: death check (pid or Isabelle session phase), then
      the memory read, skipped on a corpse.
    """
    began, oom_before = time.time(), prover_records.oom_count(session_manager)
    if prover_dead(session):
        _discard(session, session_manager, began, oom_before)
        return None, ERROR_KIND_PROVER_DIED
    try:
        result = fn()
    except SessionPoisoned:  # a Py4J network error: state unknown, discard now (REPL-23)
        discard_state_unknown(session, session_manager, "Py4J network error")
        return None, ERROR_KIND_SESSION_POISONED
    except Exception:
        if check_prover_dead(session):
            _discard(session, session_manager, began, oom_before)
            raise SessionGone(died_text(session)) from None  # discarded: open a new one (G22)
        raise
    try:
        if check_prover_dead(session):
            _discard(session, session_manager, began, oom_before)
            return result, ERROR_KIND_PROVER_DIED
        refresh_memory(session)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("memory hook failed (ignored)")
    return result, None


def override_error(override: Optional[str], fallback: Optional[str],
                   session: Any = None) -> Optional[str]:
    """The error text for a hook override: the prover-died text (how ``session``'s prover
    ended), or the poisoned text when nothing more specific was reported; otherwise
    ``fallback``."""
    if override == ERROR_KIND_PROVER_DIED:
        return died_text(session)
    if override == ERROR_KIND_SESSION_POISONED:
        return fallback or POISONED_TEXT
    return fallback


def track_atps(session_manager: Any, session: Any) -> Any:
    """The manager's ATP-attribution tracker for ``session`` (fill_sorries §1.6),
    or a null context for managers without one (tests, stubs)."""
    track = getattr(session_manager, "track_sledgehammer", None)
    if track is None:
        return contextlib.nullcontext()
    return track(session)


def kind_for(
    error_text: Optional[str],
    session_manager: Any,
    *,
    timed_out: bool = False,
    override: Optional[str] = None,
) -> Optional[str]:
    """``error_kind`` for a result: the hook's override wins, else the text
    classifier with the monitor's cached tier (no I/O)."""
    if override:
        return override
    try:
        state = str(session_manager.memory.last_state)
    except Exception:  # pylint: disable=broad-exception-caught
        state = "unknown"
    return classify_error_kind(error_text, memory_state=state, timed_out=timed_out)


def first_error_text(commands: Any) -> Optional[str]:
    """The first error message of a chunk report's commands, for classification."""
    for c in commands or []:
        for m in c.get("messages") or []:
            if m.get("sev") == "error" and m.get("text"):
                return str(m["text"])
    return None
