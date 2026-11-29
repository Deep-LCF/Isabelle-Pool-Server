"""The rows of a fill job as a caller reads them, and the record of an end that leaves no job: the
rows kept in ``patched_text``, a status row as shown, and the 404 ``fill_job`` record of a
discard."""

from __future__ import annotations

from typing import Any, Dict

from server.app.automation.sledgehammer_results import SH_PROVED
from server.app.fill import fill_ends, fill_splits
from server.app.fill.fill_ends import CheckCause, StoppedBy
from server.app.sorry_check import fill_checks

RESTS = fill_checks.OUTCOME_RESTS_ON_SORRY


def kept(row: Any) -> bool:
    """A row whose text is in ``patched_text``: a proof, or a split skeleton."""
    return (
        row is not None
        and row.replacement is not None
        and row.outcome in (SH_PROVED, fill_splits.OUTCOME_SPLIT)
    )


#: the outcomes of a row that is not proved although a proof was found for it: its proved steps
#: are not shown as proved
MASKED = (RESTS, fill_checks.OUTCOME_ERROR)


def shown_row(body: Dict[str, Any]) -> Dict[str, Any]:
    """A status row as the caller reads it. A row that is not proved after a proof was found
    (``MASKED``) shows no step of it as ``proved`` with its method: a step whose whole
    replacement was refused reads like the row. A row still running (``pending``) or stopped
    between its subgoals (``skipped``) keeps its finished steps."""
    if body.get("outcome") in MASKED and body.get("per_subgoal"):
        body["per_subgoal"] = [
            dict(s, outcome=body["outcome"], method=None) if s.get("outcome") == SH_PROVED else s
            for s in body["per_subgoal"]
        ]
    return body


def ended_record(body: Dict[str, Any], why: str) -> Dict[str, Any]:
    """A job's status body as the record of a session that ended and leaves no job to read (a
    discard: the prover died or the session was poisoned; the DELETE whose session a close by the
    same lease ended). Whatever the job's state, the gone session's document holds no
    ``patched_text``. A running job ends here with no final load: ``status: error``; a row not
    reached says why, with the end's word (``cut_by``); no lemma was checked (``lemmas: null``,
    ``final_check.cause`` says why); ``stopped_by`` says ``session_lost`` unless the job already
    named its stop."""
    gone = f"the session's document does not hold patched_text ({why})"
    if body.get("status") not in ("queued", "running"):
        out = dict(body)
        if isinstance(body.get("final_check"), dict):
            out["final_check"] = dict(
                body["final_check"], document_holds_patched_text=False, note=gone
            )
        return out

    def row(r: Dict[str, Any]) -> Dict[str, Any]:
        r = dict(r)
        if r.get("outcome") == "pending":
            r.update(outcome="skipped", reason=f"not tried: {why}", cut_by=by.value)
        if r.get("leaves"):
            leaves = [row(lr) for lr in r["leaves"]]
            if r.get("cut_by") is None and any(
                old.get("outcome") == "pending" for old in r["leaves"]
            ):
                r["cut_by"] = by.value  # the record cut its leaf: the split says so
            r["leaves"] = leaves
        return r

    by = StoppedBy(body.get("stopped_by") or StoppedBy.SESSION_LOST.value)
    error = f"{why}; {body['error']}" if body.get("error") else why  # e.g. its memory error
    out = dict(
        body,
        status="error",
        error=error,
        stopping=False,
        parked=False,
        parked_reason=None,
        eta_s={"worst": 0.0, "typical": 0.0},
        done=body.get("n"),
        stopped_by=by.value,
    )
    out["results"] = [row(r) for r in body.get("results") or []]
    fc = body.get("final_check")
    if fc is None or fc.get("status") == "running":  # the job's own memory error names it
        cause = (
            CheckCause(fc["cause"])
            if fc and fc.get("cause")
            else (fill_ends.check_cause(by) or CheckCause.SESSION_LOST)
        )
        needed = (
            fc is not None
            or cause is CheckCause.MEMORY_ERROR
            or any(  # as fill_final.skip
                r.get("outcome") in (SH_PROVED, fill_splits.OUTCOME_SPLIT) and r.get("method")
                for r in body.get("results") or []
            )
        )
        out["final_check"] = {
            "status": "not_needed" if not needed else "not_run" if fc is None else "not_confirmed",
            "loads": (fc or {}).get("loads", 0),
            "reason": why if needed else None,
            "cause": fill_ends.word(cause) if needed else None,
            "document_holds_patched_text": False,
            "note": gone,
        }
        out["lemmas"] = None  # no final load ended: no lemma was checked
    return out
