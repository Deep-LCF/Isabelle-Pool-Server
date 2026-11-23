"""The fill job's final check (second fix round A2; owner, 2026-11-23, Q1 = (a): "the closed
theorem, plus a final check of patched_text").

When a job ends by itself (``done``, or ``error`` from its split pass's reload) or by a DELETE, its
``patched_text`` is loaded once in the job's own session, as the split pass's reload loads its text
(the memory hooks, the strict mode's check of a load), and every proof that rests on the job's own
proofs (``depends_on``) is checked again where it now stands: at its host in the loaded text, by
REPL.ML's check of the closed theorem. In ``patched_text`` every proof the job kept is in place, so
whatever sorry that check still finds is one the job did not prove: the row loses ``proved``, its
reason names what it rests on, its proof leaves ``patched_text``, and every row whose
``depends_on`` names it drops with it (``fill_checks.drop_unsupported``). A lemma credited by its
name but with another sorry left in it is caught here (SORRY3-1).

A proof whose own check found no sorry needs no second check: it uses no fact that rested on a
sorry, and a patch only replaces sorries by proofs, so its derivation is the same in
``patched_text``; the load confirms it. Dropping a proof cannot change a confirmed row either: the
dropped proof's fact rested on a sorry in the text that row was checked in. When a row was dropped,
the new ``patched_text`` is loaded and checked once more; a second check that still disagrees
drops what it finds and marks the rows it checked ``confirmed: false``. The session's document then
holds the last text loaded: ``final_check.document_holds_patched_text`` says whether that is
``patched_text``.

A load that runs out of memory, times out, is refused in the strict mode or cannot run leaves every
row unconfirmed (``confirmed: false``), and ``final_check.reason`` says why. The check is not run
for a job the server stopped after a memory error (a load is the heaviest step: the suspension
holds every incremental action, owner decision 1), nor for one whose session is released or closed
(the lease ends with the job); its rows are unconfirmed and say so. Before each load, with the
session's lock held, ``why_not`` is read again (third fix round A4, FILL4-2): no load starts once a
memory error suspended the session, at the critical tier while memory management is on (FILL4-8:
off, no tier is read), or past ``max_total_s`` (FILL4-4; the job's ETA counts the check,
``eta_s``). A load that runs out of memory reads Poly/ML's own line from the load's start on and
runs the server-wide part as a fill step does (``on_memory_error``, FILL4-3). A job that lost only
a helper session runs the check in its own session. A row whose proof rests on the
job's own proofs is ``proved`` only once the final check confirmed it: unconfirmed, it says
``rests_on_sorry`` (owner Q2 (ii): when the check cannot tell, the row is not proved).

Until then it is not ``proved`` in anything the caller reads (third fix round A1; owner,
2026-11-23, SORRY4-1 = (a)): a row whose proof rests on the job's own proofs (``depends_on``), a
candidate (A4) and a split row with such a leaf read ``awaiting_check`` while the job is not over;
they are not in ``filled``, and their proofs are not in the ``patched_text`` the status shows
(``shown_text``). The final check loads ``job.patched_text()``, which holds them. Confirmed, such
a row reads ``proved`` with ``confirmed: true``; dropped, ``rests_on_sorry`` with the reason;
every end that runs no check (a discard, the job's own exception, a release, a close, the reap,
a memory stop, ``max_total_s``) leaves it ``rests_on_sorry`` with ``confirmed: false`` and a
reason naming that end (``skip``, ``ended_record``).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

from server.app.core.logging import get_logger
from server.app.errors import StrictRefused
from server.app.services import fill_checks, fill_ends, fill_patch, fill_splits, memory_suspension, session_ops
from server.app.services.fill_ends import CheckCause, StoppedBy
from server.app.services.backend_waits import discard_if_poisoned, fill_check_wait_s, report_call_wait_s
from server.app.services.sledgehammer_budget import fill_check_s
from server.app.services.success_checker import SH_PROVED

logger = get_logger(__name__)

RESTS = fill_checks.OUTCOME_RESTS_ON_SORRY


class Failed(Exception):
    """The final check's load or checks could not run: every row stays unconfirmed. ``memory``:
    the load's memory line, when it ran out of memory; ``cause``: ``final_check.cause`` (C1)."""

    def __init__(self, why: str, memory: Optional[str] = None,
                 cause: CheckCause = CheckCause.LOAD_FAILED) -> None:
        super().__init__(why)
        self.memory = memory
        self.cause = CheckCause.MEMORY_ERROR if memory is not None else cause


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
    check decides."""
    if awaiting(job, row):
        body.update(outcome=AWAITING, method=None, reason=awaiting_reason(job, row))
    return body


STAGE_OF = {"try0": fill_splits.STAGE_TRY0, "sledgehammer": fill_splits.STAGE_HAMMER,
            "the isar retry": fill_splits.STAGE_ISAR}


def promote(job: Any) -> None:
    """Put each candidate (A4) in patched_text for the final check, unless a sorry under it
    belongs to a target of this job that is not proved: that one cannot be gone there."""
    for r in job.results:
        cand = getattr(r, "candidate", None)
        if cand is None or fill_checks.proved(r) or r.outcome == fill_splits.OUTCOME_FALSE \
                or r.stage == fill_splits.STAGE_SPLIT:
            continue
        owners = [o for o in fill_checks.rows(job) if o is not r and any(k in {x for x, _ in o.proves}
                                                                          for k in cand.keys)]
        if any(not fill_checks.proved(o) for o in owners) or any(
                not fill_checks.proved(o) for i in cand.depends_on
                for o in job.results if o.target.index == i):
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


def wait_s(job: Any, n_checks: int) -> float:
    """The final check's operation: one load and ``n_checks`` checks."""
    return (report_call_wait_s(job.load_timeout)
            + max(1, n_checks) * fill_check_wait_s(fill_check_s(job.timeout_s)))


TYPICAL_CHECK_S = 1.0  # one check: the walk (measured 5-90 ms, REPL.ML) and the proof's replay


def eta_s(job: Any) -> Tuple[float, float]:
    """``(worst, typical)`` seconds of the final check still to run, for the job's ETA (third fix
    round A4, FILL4-4): worst, its two loads and their checks at their wall bounds; typical, one
    load as long as the job's first load and ``TYPICAL_CHECK_S`` per check. None to run (it ran,
    or it will not load): 0."""
    if getattr(job, "final_check", None) is not None:
        return 0.0, 0.0
    n = sum(1 for r in fill_checks.rows(job) if kept(r) and r.stage != fill_splits.STAGE_SPLIT)
    if n == 0 and job.remaining_steps() == 0:
        return 0.0, 0.0
    return 2 * wait_s(job, n), float(getattr(job, "first_load_s", 0.0) or 0.0) + n * TYPICAL_CHECK_S


# ----------------------------------------------------------------- the hosts


def host_of(job: Any, row: Any, commands: List[Dict[str, Any]], lines: Dict[int, Tuple[int, bool]]
            ) -> Optional[int]:
    """The report index, in the loaded ``patched_text``, of the command a row's proof continues: the
    command before it for a target of the text, the leaf's ``subgoal`` for a split leaf."""
    split = leaf_owner(job, row)
    if split is None:
        start = lines.get(row.target.index)
        if start is None or not start[1]:
            return None
        return fill_patch.host_in(commands, start[0], row.target.col)
    start = lines.get(split.target.index)
    if start is None:
        return None
    line = start[0] + 1  # the skeleton's first line is its intro step (fill_splits.split_with_leaves)
    for lr in (getattr(job, "leaves_by_split", None) or {}).get(split.target.index, []):
        if lr is row:
            return fill_patch.subgoal_at(commands, line)
        method = lr.replacement if lr.outcome == SH_PROVED else None
        line += max(1, len(str(method).split("\n"))) if method else 1
    return None


# ----------------------------------------------------------------- the check


def why_not(manager: Any, session: Any, job: Any = None) -> Optional[Tuple[str, CheckCause]]:
    """Why the final check must not load now, and its ``final_check.cause`` (C1), or None: its
    session is gone, a memory error suspended it, memory is critical (only with memory management
    on: owner Q8, FILL4-8; the tier alone is no memory error), or the job's ``max_total_s`` ran out
    (no load starts past it, FILL4-4). Read before each load, with the session's lock held
    (``NotNow``; FILL4-2)."""
    from server.app.services import fill_stages  # noqa: PLC0415  (cycle)
    if session is None:
        return "the job's session is gone", CheckCause.SESSION_LOST
    mark = memory_suspension.suspended(session)
    if mark is not None and mark.enforced():
        return f"every session is suspended after a memory error ({mark.cause})", CheckCause.MEMORY_ERROR
    monitor = getattr(manager, "memory", None)
    if bool(getattr(manager, "memory_management_enabled", True)) and \
            str(getattr(monitor, "last_state", "ok")) == "critical":
        return "memory is critical", CheckCause.MEMORY_CRITICAL
    if job is not None and fill_stages.past_deadline(job):
        return f"max_total_s ({job.max_total_s:g} s) ran out before its load", CheckCause.MAX_TOTAL_S
    return None


class NotNow(Exception):
    """``why_not`` refused the final check's load once the session was ours: nothing ran."""

    def __init__(self, why: str, cause: CheckCause) -> None:
        super().__init__(why)
        self.cause = cause


def _load_and_check(manager: Any, job: Any, session: Any, text: str, plan: List[Any]) -> Dict[int, Any]:
    """In the operation's thread: load ``text`` as the split pass's reload does, then check each
    planned row at its host in the loaded text. Raises ``Failed`` when no verdict can be read."""
    from server.app.services import fill_stages  # noqa: PLC0415  (cycle)
    since = time.time()  # Poly/ML's own out-of-store line counts from here (F2, FILL4-3)
    out = fill_stages.reload_call(manager, job, session, text)()
    result, override = out
    if override:
        raise Failed(f"the load lost the session ({override})", cause=CheckCause.SESSION_LOST)
    report = (getattr(session, "last_chunk_report", None) or {}).get("report") or {}
    line = memory_suspension.load_undone(session, manager, out, report, since=since)
    if line is not None:
        raise Failed(f"the load ran out of memory ({line}); the document was reset", memory=line)
    if report.get("timed_out"):
        raise Failed(f"the load timed out (load_timeout {job.load_timeout:g} s)")
    if result is None:
        raise Failed("the load gave no answer")
    commands = report.get("commands") or []
    reps = {r.target.index: r.replacement for r in job.results if r.replacement}
    _patched, bad = job.patched_text()
    lines = fill_patch.replacement_lines(job.targets, reps, bad)
    checks: Dict[int, Any] = {}
    for row in plan:
        host = host_of(job, row, commands, lines)
        checks[id(row)] = ({"checked": False, "error": "its place in patched_text was not found"}
                           if host is None else
                           fill_checks.run_check(session, host, str(row.replacement), job.timeout_s))
    return checks


def _ran(check: Any) -> bool:
    return isinstance(check, dict) and bool(check.get("checked"))


def verdict(check: Any) -> Optional[str]:
    """None when the check of a proof in ``patched_text`` found no sorry; else what it rests on.
    There, any sorry is one the job did not prove (an assumption of a block that still rests on
    sorry too: the check cannot tell which group of the block gave it)."""
    if not isinstance(check, dict) or not check.get("checked"):
        why = check.get("error") if isinstance(check, dict) else None
        return f"the final check could not check it ({why or 'no check ran'})"
    labels = [str(c.get("short") or c.get("name")) for c in check.get("sorry") or []]
    labels += [str(c.get("name")) for c in check.get("sorry_local") or []]
    labels += [fill_checks.hyp_label(c) for c in check.get("sorry_hyp") or []]
    labels += [fill_checks.UNNAMED] if check.get("sorry_unnamed") else []
    if not labels:
        return None
    return f"rests on {', '.join(sorted(set(labels)))}, which still contains sorry in patched_text"


def drop(job: Any, row: Any, why: str) -> None:
    """A proof the final check refused: it leaves ``patched_text``."""
    if getattr(row, "pending", False):
        settle(row, f"the final check of patched_text refused it ({why})")
        row.confirmed = False
        return
    text = fill_checks.brief(str(row.replacement or ""))
    row.outcome, row.replacement, row.confirmed = RESTS, None, False
    row.reason = f"the final check of patched_text refused its proof ({text}): {why}; it is not used"
    if "rests on " in why:
        names = why.split("rests on ", 1)[1].split(", which", 1)[0]
        row.rests_on = sorted(set(row.rests_on) | {n.strip() for n in names.split(", ")})


def _reclose_splits(job: Any, before: Dict[int, List[Optional[str]]],
                    why: str = "the final check refused a leaf's proof") -> None:
    """A split whose leaf lost its proof here is closed again with the leaves it keeps; one with a
    leaf never tried says so (re-audit FILL-2), never "none proved"."""
    for r in job.results:
        leaves = (getattr(job, "leaves_by_split", None) or {}).get(r.target.index)
        if r.stage != fill_splits.STAGE_SPLIT or not leaves:
            continue
        methods = fill_splits.methods_of(r, leaves)
        if methods == before.get(r.target.index):
            continue
        if all(fill_splits.tried(lr) for lr in leaves):
            fill_splits.finish_split(r, methods, why)
        else:
            fill_splits.close_split(r, leaves, methods, why)


def _methods(job: Any) -> Dict[int, List[Optional[str]]]:
    return {r.target.index: fill_splits.methods_of(r, leaves)
            for r in job.results
            for leaves in [(getattr(job, "leaves_by_split", None) or {}).get(r.target.index)]
            if leaves}


def _unconfirm(job: Any, why: str, rows_: Optional[List[Any]] = None) -> None:
    """Rows the final check could not confirm: a proof that rests on the job's own proofs is not
    proved then (Q2 (ii)); any other keeps ``proved`` with ``confirmed: false`` (the job's
    ``final_check.reason`` says why)."""
    before = _methods(job)
    for r in rows_ if rows_ is not None else fill_checks.rows(job):
        if not kept(r):
            continue
        r.confirmed = False
        if getattr(r, "pending", False):
            settle(r, f"the final check could not confirm it ({why})")
            continue
        if needs_check(r):
            text = fill_checks.brief(str(r.replacement))
            r.outcome, r.replacement = RESTS, None
            where = ("was found in the split pass's text, which held this job's own proofs"
                     if fill_checks.pass2_waits(job, r) else "rests on this job's own proofs")
            r.reason = (f"its proof ({text}) {where}, which the final check could not confirm "
                        f"({why}); it is not used")
    for r in fill_checks.drop_unsupported(job):
        r.confirmed = False  # dropped with a proof it rested on: no check confirmed it (FILL4-9)
    _reclose_splits(job, before, f"the final check could not confirm a leaf's proof ({why})")


def after_end(job: Any, row: Any) -> None:
    """A proof that landed after the job's end rule ran (a step that outlasted the cancel's wait,
    J1): no final check covers it, so it is not confirmed, and a proof that rests on the job's own
    proofs, or a candidate, is not proved (third fix round A1)."""
    if getattr(job, "final_check", None) is None:
        return
    why = "it arrived after the job's final check had ended"
    if getattr(row, "candidate", None) is not None and not fill_checks.proved(row):
        settle(row, f"the job's final check did not cover it ({why})")
        return
    _unconfirm(job, why, [row])


def _confirm(job: Any) -> None:
    for r in fill_checks.rows(job):
        if kept(r) and r.confirmed is None:
            r.confirmed = True
        if kept(r) and getattr(r, "pending", False):  # a candidate the final check confirmed (A4)
            cand, r.pending, r.candidate = r.candidate, False, None
            r.rests_on = []
            r.reason = "; ".join(x for x in [
                f"{cand.who} found it; it used {', '.join(cand.labels)}, which the final check found "
                "proved in patched_text", fill_checks.depends_reason(job, r)] if x)


def _set(job: Any, status: str, loads: int, reason: Optional[str],
         cause: Optional[CheckCause] = None) -> None:
    patched = job.patched_text()[0]
    holds = getattr(job, "document_text", None) == patched
    job.final_check = {
        "status": status, "loads": loads, "reason": reason, "cause": fill_ends.word(cause),
        "document_holds_patched_text": holds,
        "note": ("the session's document holds patched_text" if holds else
                 "the session's document does not hold patched_text" + (
                     f" ({reason})" if reason else "")),
    }


def ended_record(body: Dict[str, Any], why: str) -> Dict[str, Any]:
    """A running job's status body as the record of an end that runs no check and leaves no job to
    read (a discard: the prover died or the session was poisoned; G18, FILL4-1): ``status:
    error``; an ``awaiting_check`` row is not proved (``rests_on_sorry``, ``confirmed: false``, its
    reason names the end); a kept row is not confirmed; a row not reached says why; no final check
    ran. ``body`` already keeps every unconfirmed proof out of ``patched_text`` and ``filled``.
    ``stopped_by`` says ``session_lost`` unless the job already named its stop (C1)."""
    def row(r: Dict[str, Any]) -> Dict[str, Any]:
        r = dict(r)
        if r.get("outcome") == AWAITING:
            r.update(outcome=RESTS, method=None, confirmed=False,
                     reason=f"{r.get('reason')}; no final check ran ({why}); it is not used")
        elif r.get("outcome") in (SH_PROVED, fill_splits.OUTCOME_SPLIT) and "confirmed" in r \
                and r["confirmed"] is None:
            r["confirmed"] = False
        elif r.get("outcome") == "pending":
            r.update(outcome="skipped", reason=f"not tried: {why}")
        if r.get("leaves"):
            r["leaves"] = [row(lr) for lr in r["leaves"]]
        return r

    by = StoppedBy(body.get("stopped_by") or StoppedBy.SESSION_LOST.value)
    out = dict(body, status="error", error=why, stopping=False, parked=False, parked_reason=None,
               eta_s={"worst": 0.0, "typical": 0.0}, done=body.get("n"), stopped_by=by.value)
    out["results"] = [row(r) for r in body.get("results") or []]
    fc = body.get("final_check")
    if fc is None or fc.get("status") == "running":
        out["final_check"] = {
            "status": "not_run" if fc is None else "not_confirmed", "loads": (fc or {}).get("loads", 0),
            "reason": why, "cause": fill_ends.word(fill_ends.check_cause(by) or CheckCause.SESSION_LOST),
            "document_holds_patched_text": False,
            "note": f"the session's document does not hold patched_text ({why})"}
    return out


def skip(job: Any, why: str, cause: CheckCause) -> None:
    """The final check did not run: every kept row is unconfirmed, and says why (``cause``, C1)."""
    for r in job.results:
        if getattr(r, "candidate", None) is not None and not fill_checks.proved(r):
            settle(r, f"the job's final check did not run ({why})")
    _unconfirm(job, f"it did not run: {why}")
    _set(job, "not_run", 0, why, cause)


def _load_check(manager: Any, job: Any, session: Any) -> Any:
    """``run_op``'s ``check`` for a final load: ``why_not`` again, with the session's lock held
    (FILL4-2: a suspension may begin during the first load)."""
    def check() -> None:
        why = why_not(manager, session, job)
        if why is not None:
            raise NotNow(*why)
    return check


async def run(manager: Any, job: Any, session: Any) -> None:
    """The final check (module docstring). Never raises: a failure leaves the rows unconfirmed."""
    refusal = why_not(manager, session, job)
    if refusal is not None:
        skip(job, *refusal)
        return
    promote(job)
    if not any(kept(r) for r in fill_checks.rows(job)):
        _set(job, "not_needed", 0, None)
        return
    job.final_phase = True
    job.final_loaded = True  # the status says pass 2 from here: the document changes (MCP-4)
    try:
        for n in (1, 2):
            text = job.patched_text()[0]
            plan = [r for r in fill_checks.rows(job) if needs_check(r)]
            reread = [r for r in fill_checks.rows(job) if kept(r) and not needs_check(r)  # A3: what
                      and r.stage != fill_splits.STAGE_SPLIT]  # its lemma rests on in patched_text
            def call(t: str = text, p: List[Any] = plan + reread) -> Dict[int, Any]:
                return _load_and_check(manager, job, session, t, p)

            try:
                checks = await session_ops.run_op(session, call, wait_s(job, len(plan) + len(reread)),
                                                  check=_load_check(manager, job, session))
            except NotNow as exc:  # nothing was loaded: the rows say why (FILL4-2, -4, -8)
                job.final_loaded = n == 2  # the document holds the text still, or the first load's
                _unconfirm(job, f"it did not run: {exc}" if n == 1 else f"its second load did not run: {exc}")
                _set(job, "not_run" if n == 1 else "not_confirmed", n - 1, str(exc), exc.cause)
                return
            except (Failed, StrictRefused) as exc:
                why = "; ".join(exc.findings) if isinstance(exc, StrictRefused) else str(exc)
                job.document_text = None if isinstance(exc, StrictRefused) or "reset" in why else text
                _unconfirm(job, why)
                _set(job, "not_confirmed", n, why, getattr(exc, "cause", CheckCause.LOAD_FAILED))
                memory = getattr(exc, "memory", None)
                if memory is not None:  # as a fill step's (FILL4-3): suspends only at critical
                    await memory_suspension.on_memory_error(manager, "a fill job's final check ran out "
                                                            f"of memory ({memory_suspension.matched(memory)})")
                return
            job.document_text = text
            before = _methods(job)
            refused = [(r, v) for r in plan for v in [verdict(checks.get(id(r)))] if v is not None]
            refused += [(r, v) for r in reread for c in [checks.get(id(r))]  # a clean row whose own
                        if _ran(c) or leaf_owner(job, r) is not None  # check now finds a sorry; a
                        for v in [verdict(c)] if v is not None]  # leaf whose check cannot run (A1)
            for r in plan + reread:  # what the lemma still rests on, in patched_text (Q2 (ii), A3)
                check = checks.get(id(r))
                if _ran(check) and verdict(check) is None:
                    r.lemma_rests_on = [str(p) for p in (check or {}).get("prior") or []]
                    r.reason = fill_checks.depends_reason(job, r)
                elif r in reread and not _ran(check):
                    r.confirmed = False  # its check could not run here: not observed in patched_text
            for row, v in refused:
                drop(job, row, v)
            for r in fill_checks.drop_unsupported(job):
                r.confirmed = False  # dropped with the proof it rested on (FILL4-9)
            _reclose_splits(job, before)
            if not refused:
                _confirm(job)
                _set(job, "confirmed" if n == 1 else "dropped", n, None)
                return
            if n == 2:
                still = [r for r in plan if r not in [x for x, _ in refused] and kept(r)]
                lines = ", ".join(str(r.target.line) for r, _ in refused)
                why = f"the second check still refused the proofs at line {lines}"
                _unconfirm(job, why, still)
                _confirm(job)
                _set(job, "not_confirmed", n, why + "; the session's document holds the text of that check",
                     CheckCause.SECOND_CHECK)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill final check failed session=%s: %s", job.session_id, exc)
        lost = await asyncio.to_thread(discard_if_poisoned, exc, session, manager, "fill final check")
        job.document_text = None
        _unconfirm(job, f"it failed ({(str(exc).splitlines() or [type(exc).__name__])[0]})")
        _set(job, "not_confirmed", 0, str(exc).splitlines()[0] if str(exc) else type(exc).__name__,
             CheckCause.SESSION_LOST if lost else CheckCause.JOB_ERROR)
    finally:
        job.final_phase = False
