"""What a failed step, chunk or document load left, and whether a retry can help (owner,
2026-11-17: the caller is told why, the state left and whether a retry helps). Each function
covers every case of its call and returns ``(state, retry)`` as words, both None on success.
A ``note`` says what the caller must know beyond the error: that a failed text stays, or that
a chunk was rolled back (caller-reporting G11, G16)."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from server.app.errors import ProverEnded, Retry, State
from server.app.errors import ERROR_KIND_PROBE_FAILED, ERROR_KIND_SESSION_POISONED
from server.app.errors import ERROR_KIND_PROVER_DIED

Outcome = Tuple[Optional[str], Optional[str]]
GONE = (ERROR_KIND_PROVER_DIED, ERROR_KIND_SESSION_POISONED)
KEPT_NOTE = ("the failed text stays in the document (permissive mode): POST …/rollback drops it, "
             "or the next step builds on it")
CHUNK_NOTE = "the chunk was rolled back; the document is unchanged"


def ended_fields(exc: ProverEnded) -> Dict[str, Any]:
    """A report route's 200 for a prover found ended (step, chunk, document load): the judge's
    answer (``exc.verdict``), and no walk ran (``used_sorry``, ``oracles``, ``failed_proofs``
    null, as ``NO_WALK`` says); any other answer of the hooks is raised again."""
    verdict = exc.verdict
    if verdict is None or verdict.status != 200:
        raise exc
    return {"success": False, "error": verdict.detail, "error_kind": verdict.error_kind,
            "state": verdict.state.value, "retry": verdict.retry.value, "execution_time": 0.0,
            "used_sorry": None, "oracles": None, "failed_proofs": None, **verdict.fields()}


def _words(state: State, retry: Retry) -> Outcome:
    return state.value, retry.value


def step_outcome(success: bool, result: Any, override: Optional[str], verdict: Any) -> Outcome:
    """``POST …/commands``: the backend's flags (in the node, inserted, timed out) and the
    strict walk's rollback decide."""
    if override in GONE:
        return _words(State.DISCARDED, Retry.NEW_SESSION)
    if success:
        return None, None
    if verdict.rolled_back:  # the strict walk removed a kept step
        return _words(State.ROLLED_BACK, Retry.SAFE if verdict.error_kind == ERROR_KIND_PROBE_FAILED
                      else Retry.CHANGE_INPUT)
    if getattr(result, "in_node", False):
        return _words(State.KEPT, Retry.CHANGE_INPUT)
    if getattr(result, "timed_out", False):
        return _words(State.ROLLED_BACK, Retry.LARGER_TIMEOUT)
    if getattr(result, "inserted", False):  # the strict mode rolled the failed step back
        return _words(State.ROLLED_BACK, Retry.CHANGE_INPUT)
    return _words(State.UNCHANGED, Retry.CHANGE_INPUT)  # nothing inserted (after `end`, a refused header)


def chunk_outcome(success: bool, report: Dict[str, Any], override: Optional[str]) -> Outcome:
    """``POST …/verify_chunk``: a chunk is kept only when it succeeds; every failure is rolled
    back by the backend, or inserted nothing (no theory begun)."""
    if override in GONE:
        return _words(State.DISCARDED, Retry.NEW_SESSION)
    if success:
        return None, None
    if override == ERROR_KIND_PROBE_FAILED:
        return _words(State.ROLLED_BACK, Retry.SAFE)
    if not report.get("commands"):
        return _words(State.UNCHANGED, Retry.CHANGE_INPUT)
    if report.get("timed_out"):
        return _words(State.ROLLED_BACK, Retry.LARGER_TIMEOUT)
    return _words(State.ROLLED_BACK, Retry.CHANGE_INPUT)


def chunk_failure_text(report: Dict[str, Any], first_error: Optional[str]) -> str:
    """The why of a failed chunk whose report carries no ``error`` (G11)."""
    stuck = next((c.get("line") for c in report.get("commands") or [] if c.get("status") == "running"), None)
    if report.get("timed_out"):
        at = f" at line {stuck}" if stuck else ""
        return f"timed out{at} (still running): {CHUNK_NOTE}; retry with a larger timeout"
    failed = next((c for c in report.get("commands") or [] if c.get("status") == "failed"), None)
    where = f"line {failed.get('line')}: " if failed else ""
    return f"{where}{first_error or 'a command failed'}: {CHUNK_NOTE}"


def document_outcome(success: bool, verdict: Any, override: Optional[str], report: Optional[Dict[str, Any]],
                     kept_running: bool, result: Any = None) -> Outcome:
    """``PUT …/document``: a strict refusal reset it; a permissive failure keeps the text as
    Isabelle read it; a timed-out load is kept and still running (incremental) or was
    discarded after the reset (reset path). Without a report (``report: false``, which never
    syncs, so it always reset the old document first) the load's own result says whether it
    timed out or inserted nothing; with one, the report does (audit F12)."""
    if override in GONE:
        return _words(State.DISCARDED, Retry.NEW_SESSION)
    if success:
        return None, None
    if report is None:
        timed_out = bool(getattr(result, "timed_out", False))
        left_nothing = not getattr(result, "inserted", True)
    else:
        timed_out, left_nothing = bool(report.get("timed_out")), not report.get("commands")
    if verdict.error:  # the strict mode reset the document (owner Q1)
        return _words(State.RESET, Retry.LARGER_TIMEOUT if timed_out else Retry.CHANGE_INPUT)
    if kept_running:
        return _words(State.KEPT, Retry.LARGER_TIMEOUT)
    if timed_out:
        return _words(State.RESET, Retry.LARGER_TIMEOUT)
    if left_nothing:  # the old document was reset and the new text never reached the node
        return _words(State.RESET, Retry.CHANGE_INPUT)
    return _words(State.KEPT, Retry.CHANGE_INPUT)


def bigstep_outcome(success: bool, retry: str, error_kind: Optional[str]) -> Tuple[
        Optional[str], Optional[str], Optional[str]]:
    """``POST …/bigstep``: ``(state, retry, note)``. A build keeps nothing, so a failure leaves
    the state unchanged (G31), with the build's own ``retry`` (``change_input`` for a failed
    proof, ``larger_timeout``, ``safe``). A build that ran out of memory never comes here: it
    is no verdict, answered 503 ``memory_pressure`` (``memory_error.failed``; owner,
    round 2 decision 1, replacing B2's 200 ``after_seconds``)."""
    del error_kind  # the memory case is the route's 503
    if success:
        return None, None, None
    return State.UNCHANGED.value, retry, None


RESET_EMPTY_TEXT = "the load reset the previous document first, so the document is empty now"
#: A timed-out step's own words (Scala ``backend_chunk_ops``): true for a step, not for a load that
#: reset the document first; a reset load's ``output`` says the latter (re-audit G6, z4 P1).
STEP_UNCHANGED = "rolled back, the document is unchanged"
RESET_OUTPUT = "rolled back; the load had reset the previous document first, so the document is empty now"
RESET_TIMEOUT_TEXT = ("the load timed out: it reset the previous document first and its own text "
                      "was discarded, so the document is empty now; retry with a larger timeout")
KEPT_RUNNING_NOTE = ("the load timed out and its text is kept: it still runs in the background "
                     "(background_since) and the server resets it after ISABELLE_KEEP_MAX_S; send "
                     "the load again with a larger timeout to wait for it")
BACKGROUND_NOTE = ("an earlier document load's text is still running in the background "
                   "(background_since): this call waited behind it, so a larger timeout helps only "
                   "once that run ends or is reset")


def session_note(session: Any, state: Optional[str], retry: Optional[str], own: Optional[str]) -> Optional[str]:
    """The note a step or chunk answer carries: its own first (a kept text, an unrun walk); a
    timeout behind a kept background run (G29); why the document was reset by the sweep (G15),
    once: the first failed answer after the reset carries it (review CR-2)."""
    if own:
        return own
    if retry == Retry.LARGER_TIMEOUT.value and getattr(session, "background_since", None) is not None:
        return BACKGROUND_NOTE
    if state is None or not getattr(session, "fresh_reason", None):
        return None
    fresh, session.fresh_reason = session.fresh_reason, None
    return f"{fresh}: the document is empty now; enter the theory again or load the document"


def enter_note(session: Any) -> Optional[str]:
    """What ``enter_theory`` says after the sweep reset the document (G15), once (review CR-2)."""
    fresh = getattr(session, "fresh_reason", None)
    if not fresh:
        return None
    session.fresh_reason = None
    return f"{fresh}; the theory starts from an empty document"
