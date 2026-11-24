"""Which rows of a fill job the final check covers, and how a caller reads them until it decides
(moved out of fill_final.py at its 600-line cap, fourth fix round; fill_final re-exports every
name): the rows kept in ``patched_text``, the rows that await the check (``awaiting_check``,
third fix round A1; a split leaf found while such rows waited, A1 of the fourth round), the text
and rows a caller is shown, the candidates put in for the check (A4), and the record of an end
that runs no check and leaves no job (a discard's 404 ``fill_job``)."""

from __future__ import annotations

from typing import Any, Dict, List

from server.app.services import fill_checks, fill_ends, fill_patch, fill_splits
from server.app.services.fill_ends import CheckCause, StoppedBy
from server.app.services.success_checker import SH_PROVED

RESTS = fill_checks.OUTCOME_RESTS_ON_SORRY

# ----------------------------------------------------------------- which rows


def kept(row: Any) -> bool:
    """A row whose text is in ``patched_text``: a proof, or a split skeleton."""
    return row is not None and row.replacement is not None and row.outcome in (
        SH_PROVED, fill_splits.OUTCOME_SPLIT)


def needs_check(row: Any) -> bool:
    """A proved row whose proof rests on the job's own proofs, or a candidate put in for the
    final check (A4)."""
    return fill_checks.proved(row) and (bool(row.depends_on) or bool(getattr(row, "pending", False)))


AWAITING = "awaiting_check"  # the outcome a caller reads until the final check decides (A1)


def awaiting(job: Any, row: Any) -> bool:
    """A row the final check must confirm before it counts (third fix round A1): a proof that
    rests on the job's own proofs or a candidate put in, not confirmed yet; a candidate still
    held (A4); a split row with such a leaf."""
    if row is None:
        return False
    if fill_checks.proved(row) and needs_check(row):
        return getattr(row, "confirmed", None) is not True
    if getattr(row, "candidate", None) is not None and not fill_checks.proved(row):
        return bool(row.outcome != fill_splits.OUTCOME_FALSE and row.stage != fill_splits.STAGE_SPLIT)
    if row.stage == fill_splits.STAGE_SPLIT and row.replacement is not None:
        leaves = (getattr(job, "leaves_by_split", None) or {}).get(row.target.index, [])
        return any(awaiting(job, lr) for lr in leaves)
    return False


def awaiting_reason(job: Any, row: Any) -> str:
    """What an ``awaiting_check`` row waits for, in its own words."""
    if row.stage == fill_splits.STAGE_SPLIT and not getattr(row, "candidate", None):
        return ("a leaf's proof rests on this job's own proofs: the split counts only once the "
                "job's final check confirms it")
    if getattr(row, "candidate", None) is not None:
        cand = row.candidate
        return (f"{cand.who} found a proof ({fill_checks.brief(cand.text)}) that rests on "
                f"{', '.join(cand.labels)}, which this job may prove: it counts only once the job's "
                "final check finds no sorry under it in patched_text")
    lines = ", ".join(str(r.target.line) for r in job.results if r.target.index in row.depends_on)
    if fill_checks.pass2_waits(job, row):  # a split leaf (FILL5-1, owner Q1 (a))
        return (f"its proof ({fill_checks.brief(str(row.replacement))}) was found in the split pass's "
                f"text, which held this job's proofs of the sorry at line {lines} before the final "
                "check confirmed them: it counts only once the job's final check confirms it with "
                "them in patched_text")
    return (f"its proof ({fill_checks.brief(str(row.replacement))}) rests on this job's own proof "
            f"of the sorry at line {lines}: it counts only once the job's final check "
            "confirms it in patched_text")


def waiting(job: Any) -> List[int]:
    """The targets whose proofs in ``patched_text`` wait for the final check now: a leaf the split
    pass finds in that text waits with them (FILL5-1, ``fill_checks.pass2_waits``)."""
    return sorted(r.target.index for r in job.results if fill_checks.proved(r) and awaiting(job, r))


def shown_text(job: Any) -> str:
    """The ``patched_text`` a caller reads: no proof the final check has not confirmed yet."""
    reps = {r.target.index: r.replacement for r in job.results
            if r.replacement and not awaiting(job, r)}
    return fill_patch.build_patch(job.text, job.targets, reps)[0]


def shown_row(job: Any, row: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    """A status row as the caller reads it: ``awaiting_check``, with no method, until the final
    check decides. A row that is not proved after a proof was found (``MASKED``) shows no step of
    it as ``proved`` with its method (FILL5-5): a step whose proof waits, or was dropped, reads
    like the row. A row still running (``pending``) or stopped between its subgoals (``skipped``)
    keeps its finished steps (fifth fix round A4, FILL6-2)."""
    if awaiting(job, row):
        body.update(outcome=AWAITING, method=None, reason=awaiting_reason(job, row))
    if body.get("outcome") in MASKED and body.get("per_subgoal"):
        body["per_subgoal"] = [dict(s, outcome=body["outcome"], method=None)
                               if s.get("outcome") == SH_PROVED else s for s in body["per_subgoal"]]
    return body


#: the outcomes of a row that is not proved although a proof was found for it: its proved steps
#: are not shown as proved (FILL5-5, FILL6-2)
MASKED = (AWAITING, RESTS, "error")


STAGE_OF = {"try0": fill_splits.STAGE_TRY0, "sledgehammer": fill_splits.STAGE_HAMMER,
            "the isar retry": fill_splits.STAGE_ISAR}


def _eligible(row: Any) -> bool:
    """A candidate (A4) the final check may put in: not proved, not false, not a split."""
    return getattr(row, "candidate", None) is not None and not fill_checks.proved(row) and \
        row.outcome != fill_splits.OUTCOME_FALSE and row.stage != fill_splits.STAGE_SPLIT


def _supported(job: Any, row: Any) -> bool:
    """No sorry under the candidate belongs to a target of this job that is not proved."""
    cand = row.candidate
    owners = [o for o in fill_checks.rows(job) if o is not row and any(k in {x for x, _ in o.proves}
                                                                        for k in cand.keys)]
    return not (any(not fill_checks.proved(o) for o in owners) or any(
        not fill_checks.proved(o) for i in cand.depends_on for o in job.results if o.target.index == i))


def check_needed(job: Any) -> bool:
    """The final check has something to check: a row kept in ``patched_text``, or a candidate
    ``promote`` would put in (fifth fix round A4, RV6-2: else every end reads ``not_needed``)."""
    return any(kept(r) for r in fill_checks.rows(job)) or any(
        _eligible(r) and _supported(job, r) for r in job.results)


def promote(job: Any) -> None:
    """Put each candidate (A4) in patched_text for the final check, unless a sorry under it
    belongs to a target of this job that is not proved: that one cannot be gone there."""
    for r in job.results:
        if not _eligible(r):
            continue
        cand = r.candidate
        if not _supported(job, r):
            settle(r, "a target of this job it rests on is not proved")
            continue
        r.before_final = (r.outcome, r.reason, r.stage, list(r.depends_on))
        r.outcome, r.replacement, r.pending = SH_PROVED, cand.text, True
        r.depends_on, r.stage = list(cand.depends_on), STAGE_OF.get(cand.who, r.stage)


PENDING = fill_checks.PENDING


def settle(row: Any, why: str) -> None:
    """A candidate the final check does not use: the row is not proved (``rests_on_sorry``, or
    ``false`` when nitpick found a counterexample), ``confirmed: false``, and its reason says why
    the candidate was not used (third fix round A1)."""
    cand = row.candidate
    if getattr(row, "pending", False) and getattr(row, "before_final", None) is not None:
        row.outcome, row.reason, row.stage, row.depends_on = row.before_final
    if row.outcome != fill_splits.OUTCOME_FALSE and row.stage != fill_splits.STAGE_SPLIT:
        row.outcome, row.confirmed = RESTS, False  # the proof it holds rests on a sorry still
    row.candidate, row.pending, row.replacement, row.before_final = None, False, None, None
    row.rests_on = sorted(set(row.rests_on) | set(cand.labels))
    reason = str(row.reason or "")
    if PENDING in reason:
        row.reason = reason.replace(PENDING, f"{why}; it is not used")
    else:
        row.reason = "; ".join(x for x in [reason, (
            f"{cand.who} found a proof ({fill_checks.brief(cand.text)}) that rests on "
            f"{', '.join(cand.labels)}, which still contains sorry; {why}; it is not used")] if x)


def leaf_owner(job: Any, row: Any) -> Any:
    return fill_splits.split_of(job, row)


def ended_record(body: Dict[str, Any], why: str) -> Dict[str, Any]:
    """A running job's status body as the record of an end that runs no check and leaves no job to
    read (a discard: the prover died or the session was poisoned; G18, FILL4-1): ``status:
    error``; an ``awaiting_check`` row is not proved (``rests_on_sorry``, ``confirmed: false``, its
    reason names the end); a kept row is not confirmed; a row not reached says why; no final check
    ran (``not_needed`` when the body held nothing to check, as ``fill_final.skip``, RV6-2). ``body``
    already keeps every unconfirmed proof out of ``patched_text`` and ``filled``. ``stopped_by``
    says ``session_lost`` unless the job already named its stop (C1)."""
    def row(r: Dict[str, Any]) -> Dict[str, Any]:
        r = dict(r)
        if r.get("outcome") == AWAITING:
            r.update(outcome=RESTS, method=None, confirmed=False,
                     reason=f"{r.get('reason')}; no final check ran ({why}); it is not used")
            r["per_subgoal"] = [dict(s, outcome=RESTS) if s.get("outcome") == AWAITING else s
                                for s in r.get("per_subgoal") or []]  # FILL5-5
        elif r.get("outcome") in (SH_PROVED, fill_splits.OUTCOME_SPLIT) and "confirmed" in r \
                and r["confirmed"] is None:
            r["confirmed"] = False
        elif r.get("outcome") == "pending":
            r.update(outcome="skipped", reason=f"not tried: {why}", cut_by=by.value)  # C3
        if r.get("leaves"):
            r["leaves"] = [row(lr) for lr in r["leaves"]]
        return r

    by = StoppedBy(body.get("stopped_by") or StoppedBy.SESSION_LOST.value)
    error = f"{why}; {body['error']}" if body.get("error") else why  # e.g. its memory error (B1)
    out = dict(body, status="error", error=error, stopping=False, parked=False, parked_reason=None,
               eta_s={"worst": 0.0, "typical": 0.0}, done=body.get("n"), stopped_by=by.value)
    out["results"] = [row(r) for r in body.get("results") or []]
    fc = body.get("final_check")
    if fc is None or fc.get("status") == "running":  # the job's own memory error names it (C2)
        cause = CheckCause(fc["cause"]) if fc and fc.get("cause") else (
            fill_ends.check_cause(by) or CheckCause.SESSION_LOST)
        needed = fc is not None or cause is CheckCause.MEMORY_ERROR or any(  # as skip (RV6-2)
            r.get("outcome") in (SH_PROVED, fill_splits.OUTCOME_SPLIT, AWAITING) for r in body.get("results") or [])
        out["final_check"] = {
            "status": "not_needed" if not needed else "not_run" if fc is None else "not_confirmed",
            "loads": (fc or {}).get("loads", 0), "reason": why if needed else None,
            "cause": fill_ends.word(cause) if needed else None, "document_holds_patched_text": False,
            "note": f"the session's document does not hold patched_text ({why})"}
    return out
