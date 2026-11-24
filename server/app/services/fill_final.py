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
``patched_text``; the load confirms it. Dropping a proof the check refused cannot change a confirmed
row either: the dropped proof's fact rested on a sorry in the text that row was checked in. A proof
dropped because its check was cut or could not run is no such proof: a load ``max_total_s`` cut
confirms nothing that rests on the job's own proofs once it put a proof back to ``sorry`` (fifth
fix round A3, ``_cut_short``). When a row was dropped,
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

The fourth fix round: a split leaf found while the split pass's text held such rows waits with
them (A1, ``fill_checks.pass2_waits``), and a leaf whose re-check cannot run is not proved; each
load's plan (its text, each row's place and proof) is fixed before it waits for the session, and
only the rows it planned and checked read ``confirmed: true`` (A2: a result that lands meanwhile
is handled by ``after_end``); no check starts past ``max_total_s`` (A5, ``_cut_short``); a prover
that died after Poly/ML's out-of-store line is a memory error (B1, ``fill_memory.Watch``); and
``final_check.cause`` says, as a word of ``fill_ends.CheckCause``, why the check did not run or
did not confirm (C1).
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from server.app.core.logging import get_logger
from server.app.errors import StrictRefused
from server.app.services import (fill_checks, fill_ends, fill_memory, fill_patch, fill_rows, fill_splits,
                                 memory_suspension, session_ops)
from server.app.services.fill_ends import CheckCause
from server.app.services.backend_waits import discard_if_poisoned, fill_check_wait_s, report_call_wait_s
from server.app.services.memory_hooks import run_with_memory_hooks
from server.app.services.sledgehammer_budget import fill_check_s
from server.app.services.success_checker import SH_PROVED
from server.app.services.fill_rows import (  # re-exported: their old home (fourth fix round)
    AWAITING as AWAITING, PENDING as PENDING, STAGE_OF as STAGE_OF, awaiting as awaiting,
    awaiting_reason as awaiting_reason, ended_record as ended_record, kept as kept,
    leaf_owner as leaf_owner, needs_check as needs_check, promote as promote, settle as settle,
    shown_row as shown_row, shown_text as shown_text, waiting as waiting)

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


Where = Tuple[bool, int, int]  # (a split leaf, line, column) of a row's proof in patched_text


def locate(job: Any, row: Any, lines: Dict[int, Tuple[int, bool]]) -> Optional[Where]:
    """Where a row's proof starts in ``patched_text`` (``lines``: ``fill_patch.replacement_lines``):
    for a target of the text, its line and column; for a split leaf, the line of its ``subgoal``."""
    split = leaf_owner(job, row)
    if split is None:
        start = lines.get(row.target.index)
        if start is None or not start[1]:
            return None
        return False, start[0], row.target.col
    start = lines.get(split.target.index)
    if start is None:
        return None
    line = start[0] + 1  # the skeleton's first line is its intro step (fill_splits.split_with_leaves)
    for lr in (getattr(job, "leaves_by_split", None) or {}).get(split.target.index, []):
        if lr is row:
            return True, line, 0
        method = lr.replacement if lr.outcome == SH_PROVED else None
        line += max(1, len(str(method).split("\n"))) if method else 1
    return None


def host_at(commands: List[Dict[str, Any]], where: Optional[Where]) -> Optional[int]:
    """The report index, in the loaded ``patched_text``, of the command a proof continues: the
    command before it for a target of the text, the leaf's ``subgoal`` for a split leaf."""
    if where is None:
        return None
    leaf, line, col = where
    return fill_patch.subgoal_at(commands, line) if leaf else fill_patch.host_in(commands, line, col)


def host_of(job: Any, row: Any, commands: List[Dict[str, Any]], lines: Dict[int, Tuple[int, bool]]
            ) -> Optional[int]:
    """``host_at`` of the row where it stands now."""
    return host_at(commands, locate(job, row, lines))


class Plan(NamedTuple):
    """One final load, fixed before it waits for the session (fourth fix round A2, FILL5-2): the
    text, and for each row it checks, where its proof stands in that text and the proof itself.
    A result that lands after this is fixed is no part of it (``after_end``)."""

    text: str
    rows: List[Tuple[Any, Optional[Where], str]]


def plan_of(job: Any, rows_: List[Any]) -> Plan:
    text, bad = job.patched_text()
    reps = {r.target.index: r.replacement for r in job.results if r.replacement}
    lines = fill_patch.replacement_lines(job.targets, reps, bad)
    return Plan(text, [(r, locate(job, r, lines), str(r.replacement)) for r in rows_])


# ----------------------------------------------------------------- the check


def why_not(manager: Any, session: Any, job: Any = None) -> Optional[Tuple[str, CheckCause]]:
    """Why the final check must not load now, and its ``final_check.cause`` (C1), or None: its
    session is gone, a memory error suspended it, memory is critical (only with memory management
    on: owner Q8, FILL4-8; the tier alone is no memory error), or the job's ``max_total_s`` ran out
    (no load starts past it, FILL4-4). Read before each load, with the session's lock held
    (``NotNow``; FILL4-2)."""
    from server.app.services import fill_stages  # noqa: PLC0415  (cycle)
    own = getattr(job, "own_memory_error", None) if job is not None else None
    if own:  # its prover died of memory: nothing loads on it (a DELETE's check; C2, FILLEND6-1)
        return f"the job's prover ran out of memory and died ({own})", CheckCause.MEMORY_ERROR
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


def _load_and_check(manager: Any, job: Any, session: Any, plan: Plan,
                    watch: Optional[fill_memory.Watch] = None) -> Dict[int, Any]:
    """In the operation's thread: load the plan's text as the split pass's reload does, then check
    each planned row at its host in the loaded text. Raises ``Failed`` when no verdict can be
    read. Reads nothing of the job that may change meanwhile (A2): the plan holds it. A prover
    that died after Poly/ML's out-of-store line ran out of memory (``watch``, B1, MCP5-4), also
    during the checks: they run under the memory hooks with the load's watch, so the line is
    read from the load's start (fifth fix round C4, FILLEND6-4)."""
    from server.app.services import fill_stages  # noqa: PLC0415  (cycle)
    watch = watch if watch is not None else fill_memory.Watch(manager, job, session, "a fill job's final check")
    out = fill_stages.reload_call(manager, job, session, plan.text, watch)()
    result, override = out  # Poly/ML's own out-of-store line counts from the load's start (F2)
    if override:
        raise Failed(fill_memory.text(watch, override), cause=CheckCause.SESSION_LOST,
                     memory=watch.line if watch.died else None)
    report = (getattr(session, "last_chunk_report", None) or {}).get("report") or {}
    if watch.line is not None:  # reload_call read the load's memory error first (FILLEND6-3)
        raise Failed(f"the load ran out of memory ({watch.line}); the document was reset", memory=watch.line)
    if report.get("timed_out"):
        raise Failed(f"the load timed out (load_timeout {job.load_timeout:g} s)")
    if result is None:
        raise Failed("the load gave no answer")
    commands = report.get("commands") or []

    def check_all() -> Dict[int, Any]:
        checks: Dict[int, Any] = {}
        for row, where, proof in plan.rows:
            if fill_stages.past_deadline(job):  # no check starts past max_total_s (A5, SORRY5-4)
                checks[id(row)] = {"checked": False, CUT: True,
                                   "error": f"max_total_s ({job.max_total_s:g} s) ran out before its check"}
                continue
            host = host_at(commands, where)
            checks[id(row)] = ({"checked": False, "error": "its place in patched_text was not found"}
                               if host is None else fill_checks.run_check(session, host, proof, job.timeout_s))
        return checks

    checks, died = run_with_memory_hooks(check_all, session, watch)  # a death in a check (FILLEND6-4)
    if died:
        watch.after((checks, died))
        raise Failed(fill_memory.text(watch, died, "its checks"), cause=CheckCause.SESSION_LOST,
                     memory=watch.line if watch.died else None)
    return checks or {}


def _ran(check: Any) -> bool:
    return isinstance(check, dict) and bool(check.get("checked"))


CUT = "cut_by_max_total_s"  # a check of the final load that max_total_s kept from starting (A5)


def _cut(check: Any) -> bool:
    return isinstance(check, dict) and bool(check.get(CUT))


def _cut_short(job: Any, cut: List[Any], checked: List[Any], loads: int, held: List[Any]) -> None:
    """``max_total_s`` ran out between the final load's checks (A5, SORRY5-4): a waiting row it
    did not reach is not proved (``_unconfirm``); a clean row keeps its own check's
    ``lemma_rests_on``, ``confirmed: false``, and says so. No second load starts. The rows it
    checked stand only when this load put no proof of ``held`` (the rows its text held) back to
    ``sorry`` (fifth fix round A3, FILL6-1; owner Q3 (a)); else they were checked in a text that is
    not ``patched_text``: every row that rests on the job's own proofs is not proved, as when a
    second check disagrees, and a row that uses none keeps ``proved``."""
    why = f"max_total_s ({job.max_total_s:g} s) ran out before {len(cut)} of its checks"
    rest = [r for r in cut if kept(r)]
    _unconfirm(job, why, rest)
    for r in rest:
        if kept(r):
            r.reason = "; ".join(x for x in [r.reason, (
                f"its lemma_rests_on is its own check's: the final check did not read it again ({why})")] if x)
    if any(not kept(r) for r in held):  # Q3 (a): the text it checked them in changed
        _unconfirm(job, f"{why}, and proofs it could not confirm left patched_text",
                   [r for r in fill_checks.rows(job) if kept(r) and needs_check(r)])
    _confirm(job, checked)
    _set(job, "not_confirmed", loads, why, CheckCause.MAX_TOTAL_S)


def verdict(check: Any) -> Optional[str]:
    """None when the check of a proof in ``patched_text`` found no sorry; else what it rests on.
    There, any sorry is one the job did not prove (an assumption of a block that still rests on
    sorry too: the check cannot tell which group of the block gave it)."""
    if not isinstance(check, dict) or not check.get("checked"):
        why = check.get("error") if isinstance(check, dict) else None
        return f"the final check could not check it ({why or 'no check ran'})"
    labels = found(check)
    if not labels:
        return None
    return f"rests on {', '.join(labels)}, which still contains sorry in patched_text"


def found(check: Any) -> List[str]:
    """What a check that ran found under the proof in ``patched_text``: the lemmas, local facts,
    assumptions and unnamed facts that rest on sorry (``verdict``'s names)."""
    if not _ran(check):
        return []
    labels = [str(c.get("short") or c.get("name")) for c in check.get("sorry") or []]
    labels += [str(c.get("name")) for c in check.get("sorry_local") or []]
    labels += [fill_checks.hyp_label(c) for c in check.get("sorry_hyp") or []]
    labels += [fill_checks.UNNAMED] if check.get("sorry_unnamed") else []
    return sorted(set(labels))


def drop(job: Any, row: Any, why: str, check: Any = None) -> None:
    """A proof the final check refused: it leaves ``patched_text``. When a check that ran
    refused it (``check``), the row says so (``final_check_refused``) and its ``rests_on`` holds
    what that check found; a candidate's own labels, which the job may have proved, give way
    (fifth fix round C3, MCP6-1)."""
    names = found(check)
    row.final_check_refused = row.final_check_refused or bool(names)
    if getattr(row, "pending", False):
        labels = set(row.candidate.labels)
        settle(row, f"the final check of patched_text refused it ({why})")
        row.confirmed = False
        if names:
            row.rests_on = sorted((set(row.rests_on) - labels) | set(names))
        return
    text = fill_checks.brief(str(row.replacement or ""))
    row.outcome, row.replacement, row.confirmed = RESTS, None, False
    row.reason = f"the final check of patched_text refused its proof ({text}): {why}; it is not used"
    row.rests_on = sorted(set(row.rests_on) | set(names))


def _reclose_splits(job: Any, before: Dict[int, List[Optional[str]]],
                    why: str = "the final check refused a leaf's proof") -> None:
    """A split whose leaf lost its proof here is closed again with the leaves it keeps; one with a
    leaf never tried says so (re-audit FILL-2), never "none proved", with the leaves' own cause
    (a cancel, the budget), and adds why the check took a leaf's proof (fifth fix round A4,
    FILL6-4)."""
    for r in job.results:
        leaves = (getattr(job, "leaves_by_split", None) or {}).get(r.target.index)
        if r.stage != fill_splits.STAGE_SPLIT or not leaves:
            continue
        methods = fill_splits.methods_of(r, leaves)
        if methods == before.get(r.target.index):
            continue
        if all(fill_splits.tried(lr) for lr in leaves):
            fill_splits.finish_split(r, methods, why)
            continue
        untried_why = getattr(r, "untried_why", None)
        fill_splits.close_split(r, leaves, methods, untried_why or why, getattr(r, "cut_by", None))
        if untried_why and r.stage == fill_splits.STAGE_SPLIT:
            r.reason = f"{r.reason}; {why}"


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
    _drop_chain(job)
    _reclose_splits(job, before, f"the final check could not confirm a leaf's proof ({why})")


def _drop_chain(job: Any) -> None:
    """``drop_unsupported``: a row dropped with a proof it rested on is not confirmed (FILL4-9),
    and a candidate it drops is settled (FILL5-4), never left awaiting a check that has run."""
    for r in fill_checks.drop_unsupported(job):
        r.confirmed = False
        if getattr(r, "pending", False) and getattr(r, "candidate", None) is not None:
            settle(r, "a proof of this job it rested on was dropped")


def after_end(job: Any, row: Any) -> None:
    """A proof that landed after the job's end rule ran (a step that outlasted the cancel's wait,
    J1), or once the final check had fixed its plan (it waits for the session then: fourth fix
    round A2, FILL5-2): no final check covers it, so it is not confirmed, and a proof that rests on
    the job's own proofs, or a candidate, is not proved (third fix round A1)."""
    if getattr(job, "final_check", None) is not None:
        why = "it arrived after the job's final check had ended"
    elif getattr(job, "final_phase", False):
        why = "it arrived after the job's final check had fixed what it checks"
    else:
        return
    if getattr(row, "candidate", None) is not None and not fill_checks.proved(row):
        settle(row, f"the job's final check did not cover it ({why})")
        return
    _unconfirm(job, why, [row])


def _confirm(job: Any, checked: List[Any]) -> None:
    """``confirmed: true`` only on a row the check planned and checked here (A2, FILL5-2): one of
    ``checked``, or a split all of whose kept leaves are."""
    ids = {id(r) for r in checked}

    def seen(r: Any) -> bool:
        leaves = (getattr(job, "leaves_by_split", None) or {}).get(r.target.index)
        if r.stage == fill_splits.STAGE_SPLIT and leaves is not None:
            return all(id(lr) in ids for lr in leaves if kept(lr))
        return id(r) in ids

    for r in fill_checks.rows(job):
        if kept(r) and r.confirmed is None:
            r.confirmed = seen(r)
        if kept(r) and getattr(r, "pending", False) and seen(r):  # a candidate it confirmed (A4)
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


def provisional(job: Any) -> Optional[Dict[str, Any]]:
    """The body's ``final_check`` before the check has ended: ``running`` while it runs; once the
    job's own prover died of memory, its cause is ``memory_error`` already, whoever stopped the
    job first (fifth fix round C2, FILLEND6-1; owner Q5): no check can confirm on a dead prover,
    and the discard's 404 record (``ended_record``) is built from this body. Else None."""
    own = getattr(job, "own_memory_error", None)
    if not getattr(job, "final_phase", False) and not own:
        return None
    why = f"the job's prover ran out of memory and died ({own})" if own else None
    return {"status": "running" if getattr(job, "final_phase", False) else "not_run", "loads": 0,
            "reason": why, "cause": fill_ends.word(CheckCause.MEMORY_ERROR) if own else None,
            "document_holds_patched_text": None if not own else False,
            "note": "the final check of patched_text runs" if not own else
            f"the session's document does not hold patched_text ({why})"}


def skip(job: Any, why: str, cause: CheckCause) -> None:
    """The final check did not run: every kept row is unconfirmed, and says why (``cause``, C1).
    With nothing to check it was not needed, whatever the end (fifth fix round A4, RV6-2: a
    release or a close read ``not_run`` where a DELETE read ``not_needed``), unless a memory error
    ended the job: that word stays, since after it no new job is advised (owner Q5)."""
    if cause is not CheckCause.MEMORY_ERROR and not fill_rows.check_needed(job):
        promote(job)  # settles a candidate no proof of the job can support; none is put in
        _set(job, "not_needed", 0, None)
        return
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
    begun: List[int] = []  # the loads whose operation began: final_check.loads on any path (MCP6-1)
    try:
        for n in (1, 2):
            plan = [r for r in fill_checks.rows(job) if needs_check(r)]
            reread = [r for r in fill_checks.rows(job) if kept(r) and not needs_check(r)  # A3: what
                      and r.stage != fill_splits.STAGE_SPLIT]  # its lemma rests on in patched_text
            fixed = plan_of(job, plan + reread)  # before the lock wait: a late result is no part (A2)
            text = fixed.text
            watch = fill_memory.Watch(manager, job, session, "a fill job's final check")  # B1

            def call(p: Plan = fixed, w: fill_memory.Watch = watch, k: int = n) -> Dict[int, Any]:
                begun.append(k)
                return _load_and_check(manager, job, session, p, w)

            try:
                fut = await session_ops.start_op(session, call, wait_s(job, len(plan) + len(reread)),
                                                  check=_load_check(manager, job, session))
                watch.attach(fut)  # its memory error: the server-wide part runs (FILL4-3, B1)
                checks = await asyncio.shield(fut)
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
                await watch.settled()  # as a fill step's (FILL4-3): suspends only at critical
                return
            job.document_text = text
            before, held = _methods(job), [r for r in fill_checks.rows(job) if kept(r)]  # its text (A3)
            cut = [r for r in plan + reread if _cut(checks.get(id(r)))]  # past max_total_s (A5)
            refused = [(r, v) for r in plan if r not in cut for v in [verdict(checks.get(id(r)))]
                       if v is not None]
            refused += [(r, v) for r in reread for c in [checks.get(id(r))]  # a clean row whose own
                        if _ran(c) or leaf_owner(job, r) is not None  # check now finds a sorry; a
                        for v in [verdict(c)] if v is not None]  # leaf whose check cannot run (A1)
            for r in plan + reread:  # what the lemma still rests on, in patched_text (Q2 (ii), A3)
                check = checks.get(id(r))
                if _ran(check) and verdict(check) is None:
                    r.lemma_rests_on = [str(p) for p in (check or {}).get("prior") or []]
                    r.may_links = fill_checks.may_links_of(check)  # its notes too (fifth round A2)
                    r.reason = fill_checks.depends_reason(job, r)
                elif r in reread and not _ran(check) and r not in cut:
                    r.confirmed = False  # its check could not run here: not observed in patched_text
            checked = [r for r in plan + reread if _ran(checks.get(id(r)))
                       and r not in [x for x, _ in refused]]
            for row, v in refused:
                drop(job, row, v, checks.get(id(row)))
            _drop_chain(job)  # dropped with the proof it rested on (FILL4-9, FILL5-4)
            _reclose_splits(job, before)
            if cut:  # the rest past max_total_s: no second load either (A5)
                _cut_short(job, cut, checked, n, held)
                return
            if not refused:
                _confirm(job, checked)
                _set(job, "confirmed" if n == 1 else "dropped", n, None)
                return
            if n == 2:
                still = [r for r in plan if r not in [x for x, _ in refused] and kept(r)]
                lines = ", ".join(str(r.target.line) for r, _ in refused)
                why = f"the second check still refused the proofs at line {lines}"
                _unconfirm(job, why, still)
                _confirm(job, checked)
                _set(job, "not_confirmed", n, why + "; the session's document holds the text of that check",
                     CheckCause.SECOND_CHECK)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill final check failed session=%s: %s", job.session_id, exc)
        lost = await asyncio.to_thread(discard_if_poisoned, exc, session, manager, "fill final check")
        job.document_text = None
        _unconfirm(job, f"it failed ({(str(exc).splitlines() or [type(exc).__name__])[0]})")
        _set(job, "not_confirmed", len(begun), str(exc).splitlines()[0] if str(exc) else type(exc).__name__,
             CheckCause.SESSION_LOST if lost else CheckCause.JOB_ERROR)
    finally:
        job.final_phase = False
