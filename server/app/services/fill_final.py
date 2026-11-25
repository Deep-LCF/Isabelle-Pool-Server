"""The fill job's final load (design A of the replacement round; owner, 2026-11-24, "Adapte A";
CONTRACT §2, §3).

When a job ends by itself (``done``, or ``error`` from its split pass's reload), by a DELETE, or
with only a helper session lost, its ``patched_text`` is loaded once in the job's own session, as
the split pass's reload loads its text (the memory hooks, the strict mode's check of a load). The
load says whether Isabelle accepts each proof the job kept, where it now stands in
``patched_text``: a row whose proof's commands all load ``ok`` reads ``confirmed: true``; one with
a command Isabelle did not accept leaves ``patched_text`` (``confirmed: false``, outcome
``error``, its reason Isabelle's error), a split whose leaf left is closed again, and the new
``patched_text`` is loaded once more, so the session's document holds the text the caller gets.
A second load that still rejects a proof drops it too, and ``final_check`` says so
(``second_check``). A row's verdict is its step's (``fill_checks``): the load never re-reads it.
The load that accepts every kept proof also reads, in its own operation, Isabelle's record of each
lemma of the text (``fill_lemmas``): the body's ``lemmas``, which describe the ``patched_text`` the
caller gets (null when no load ran, or when the text it loaded is not ``patched_text``).

No load runs (``final_check.status: not_run``; every row keeps ``confirmed: null``) for a job the
server stopped after a memory error (a load is the heaviest step: the suspension holds every
incremental action, owner decision 1), nor for one whose session is released, closed or reaped
(the lease ends with the job). Before each load, with the session's lock held, ``why_not`` is read
again (third fix round A4, FILL4-2): no load starts once the job's prover died of memory, once a
memory error suspended the session, at the critical tier while memory management is on (FILL4-8:
off, no tier is read), or past ``max_total_s`` (FILL4-4; the job's ETA counts the load,
``eta_s``). A load that runs out of memory reads Poly/ML's own line from the load's start on and
runs the server-wide part as a fill step does (``on_memory_error``, FILL4-3; a prover that died
after that line, B1, ``fill_memory.Watch``). A load that times out, is refused in the strict mode
or cannot run says why (``final_check.reason``, ``cause``: a word of ``fill_ends.CheckCause``).
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from server.app.core.logging import get_logger
from server.app.errors import StrictRefused
from server.app.services import (fill_checks, fill_ends, fill_lemmas, fill_memory, fill_patch, fill_splits,
                                 memory_suspension, session_ops)
from server.app.services.fill_ends import CheckCause
from server.app.services.backend_waits import discard_if_poisoned, probe_wait_s, report_call_wait_s
from server.app.services.memory_hooks import run_with_memory_hooks
from server.app.services.fill_rows import ended_record as ended_record, kept  # ended_record: its old home (reap)
from server.app.services.success_checker import SH_PROVED

logger = get_logger(__name__)


class Failed(Exception):
    """The final load could not run or give a report: no row is confirmed. ``memory``: the load's
    memory line, when it ran out of memory; ``cause``: ``final_check.cause`` (C1)."""

    def __init__(self, why: str, memory: Optional[str] = None,
                 cause: CheckCause = CheckCause.LOAD_FAILED) -> None:
        super().__init__(why)
        self.memory = memory
        self.cause = CheckCause.MEMORY_ERROR if memory is not None else cause


def wait_s(job: Any) -> float:
    """The final load's operation: the load, then the read of its record."""
    return report_call_wait_s(job.load_timeout) + probe_wait_s()


def eta_s(job: Any) -> Tuple[float, float]:
    """``(worst, typical)`` seconds of the final load still to run, for the job's ETA (third fix
    round A4, FILL4-4): worst, its two loads at their wall bounds; typical, one load as long as the
    job's first load. None to run (it ran, or it will not load): 0."""
    if getattr(job, "final_check", None) is not None or (not check_needed(job) and job.remaining_steps() == 0):
        return 0.0, 0.0
    return 2 * wait_s(job), float(getattr(job, "first_load_s", 0.0) or 0.0)


# ----------------------------------------------------------------- where each proof stands


Pos = Tuple[int, int]  # (line, column), 1-based, of the loaded text: the report's own units
Span = Tuple[Pos, Pos]  # [start, end) of a row's proof in the loaded text


class Plan(NamedTuple):
    """One final load, fixed before it waits for the session (fourth fix round A2, FILL5-2): the
    text, and each kept row with where its proof stands there. A result that lands after this is
    fixed is no part of it (``after_end``)."""

    text: str
    rows: List[Tuple[Any, Optional[Span]]]


def plan_of(job: Any) -> Plan:
    text, bad = job.patched_text()
    reps = {r.target.index: r.replacement for r in job.results if r.replacement}
    starts = fill_patch.replacement_lines(job.targets, reps, bad)
    lines = text.split("\n")
    rows_ = [r for r in fill_checks.rows(job) if kept(r) and kept(fill_splits.split_of(job, r) or r)]
    return Plan(text, [(r, span_of(job, r, starts, lines)) for r in rows_])


def span_of(job: Any, row: Any, starts: Dict[int, Tuple[int, bool]], lines: List[str]) -> Optional[Span]:
    """Where ``row``'s proof stands in the loaded text (``starts``: ``fill_patch.replacement_lines``):
    a target's from its ``sorry``'s place to the end of its replacement (the line's own text before
    it is not the proof's; a place an earlier replacement on the same line moved is read as the
    whole line); a split leaf's, the lines of its ``subgoal``."""
    split = fill_splits.split_of(job, row)
    if split is not None:
        start = starts.get(split.target.index)
        if start is None:
            return None
        line = start[0] + 1  # the skeleton's first line is its intro step (fill_splits.split_with_leaves)
        for lr in (getattr(job, "leaves_by_split", None) or {}).get(split.target.index, []):
            n = len(str(lr.replacement).split("\n")) if lr.outcome == SH_PROVED and lr.replacement else 1
            if lr is row:
                return (line, 1), (line + n, 1)
            line += n
        return None
    start = starts.get(row.target.index)
    if start is None:
        return None
    line, reliable = start
    rep = str(row.replacement).split("\n")
    col = row.target.col if reliable else 1
    if len(rep) == 1:
        return (line, col), ((line, col + len(rep[0])) if reliable else (line + 1, 1))
    own = lines[line - 1] if 0 < line <= len(lines) else ""
    indent = len(own) - len(own.lstrip(" \t"))
    return (line, col), (line + len(rep) - 1, indent + len(rep[-1]) + 1)


def rejections(plan: Plan, commands: List[Dict[str, Any]]) -> Tuple[Dict[int, str], List[Any]]:
    """``({id(row): why}, unseen)``: each planned row Isabelle did not accept in the load (a command
    of its proof whose status is not ``ok``: Isabelle's error), and the planned rows the report
    holds no command of (IPS could not place them: no verdict either way). A command belongs to the
    innermost proof whose span holds its start (a split leaf's, not its split's)."""
    out: Dict[int, str] = {}
    seen = set()
    for c in commands:
        pos = fill_patch.command_start(c)
        owners = [(s[0], r) for r, s in plan.rows if s is not None and s[0] <= pos < s[1]]
        if not owners:
            continue
        row = max(owners, key=lambda o: o[0])[1]
        seen.add(id(row))
        if c.get("status") != "ok" and id(row) not in out:
            out[id(row)] = fill_patch.command_error(c)
    return out, [r for r, _s in plan.rows if id(r) not in seen]


# ----------------------------------------------------------------- the load


def why_not(manager: Any, session: Any, job: Any = None) -> Optional[Tuple[str, CheckCause]]:
    """Why the final load must not run now, and its ``final_check.cause`` (C1), or None: the job's
    prover died of memory, its session is gone, a memory error suspended it, memory is critical
    (only with memory management on: owner Q8, FILL4-8; the tier alone is no memory error), or the
    job's ``max_total_s`` ran out (FILL4-4). Read before each load, with the session's lock held
    (``NotNow``; FILL4-2)."""
    from server.app.services import fill_stages  # noqa: PLC0415  (cycle)
    own = getattr(job, "own_memory_error", None) if job is not None else None
    if own:  # its prover died of memory: nothing loads on it (a DELETE's load; C2, FILLEND6-1)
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
    """``why_not`` refused the final load once the session was ours: nothing ran."""

    def __init__(self, why: str, cause: CheckCause) -> None:
        super().__init__(why)
        self.cause = cause


class Loaded(NamedTuple):
    """What one final load gives: its commands, and Isabelle's record of the text's facts when the
    load accepted every planned proof (else None: the text will change)."""

    commands: List[Dict[str, Any]]
    records: Optional[fill_lemmas.Records]


def _load(manager: Any, job: Any, session: Any, plan: Plan, watch: fill_memory.Watch) -> Loaded:
    """In the operation's thread: load the plan's text as the split pass's reload does; when the
    load rejects no planned proof, read the text's record (``fill_lemmas.lemma_records``) under the
    memory hooks with the load's watch, so a prover that dies there is read from the load's start
    (FILLEND6-4's rule). Raises ``Failed`` when the load gives no report to read. Reads nothing of
    the job that may change meanwhile (A2): the plan holds it. A prover that died after Poly/ML's
    out-of-store line ran out of memory (``watch``, B1, MCP5-4)."""
    from server.app.services import fill_stages  # noqa: PLC0415  (cycle)
    result, override = fill_stages.reload_call(manager, job, session, plan.text, watch)()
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
    commands = list(report.get("commands") or [])
    if rejections(plan, commands)[0]:
        return Loaded(commands, None)
    records, died = run_with_memory_hooks(lambda: fill_lemmas.lemma_records(session), session, watch)
    if died:
        watch.after((records, died))
        raise Failed(fill_memory.text(watch, died, "its record read"), cause=CheckCause.SESSION_LOST,
                     memory=watch.line if watch.died else None)
    return Loaded(commands, records)


def drop(job: Any, row: Any, why: str) -> None:
    """A proof the final load rejected leaves ``patched_text``; a split skeleton it rejected takes
    its leaves' proofs with it."""
    text = fill_checks.brief(str(row.replacement or ""))
    row.outcome, row.replacement, row.confirmed = fill_checks.OUTCOME_ERROR, None, False
    row.reason = f"the final load of patched_text rejected its proof ({text}): {why}; it is not used"
    if row.stage == fill_splits.STAGE_SPLIT:
        for lr in (getattr(job, "leaves_by_split", None) or {}).get(row.target.index, []):
            if fill_checks.proved(lr):
                lr.outcome, lr.replacement, lr.confirmed = fill_checks.OUTCOME_ERROR, None, False
                lr.reason = f"its split skeleton was dropped ({why}); it is not used"


#: why a split's leaves were not tried when no end cut its pass: each leaf's own reason (a busy
#: session, an outdated snapshot), never the final load's (FILL7-2)
UNTRIED_OWN = "each untried leaf says why"


def _reclose_splits(job: Any, before: Dict[int, List[Optional[str]]], why: str) -> None:
    """A split whose leaf lost its proof here is closed again with the leaves it keeps; one with a
    leaf never tried says so (re-audit FILL-2), never "none proved", with the leaves' own cause (a
    cancel, the budget; else each leaf's own reason, FILL7-2), and adds why the load took a leaf's
    proof (fifth fix round A4, FILL6-4). Its new skeleton is not confirmed until a load accepts it."""
    for r in job.results:
        leaves = (getattr(job, "leaves_by_split", None) or {}).get(r.target.index)
        if r.stage != fill_splits.STAGE_SPLIT or not leaves or r.outcome == fill_checks.OUTCOME_ERROR:
            continue
        methods = fill_splits.methods_of(r, leaves)
        if methods == before.get(r.target.index):
            continue
        r.confirmed = None
        if all(fill_splits.tried(lr) for lr in leaves):
            fill_splits.finish_split(r, methods, why)
            continue
        fill_splits.close_split(r, leaves, methods, getattr(r, "untried_why", None) or UNTRIED_OWN,
                                getattr(r, "cut_by", None))
        if r.stage == fill_splits.STAGE_SPLIT:
            r.reason = f"{r.reason}; {why}"


def _methods(job: Any) -> Dict[int, List[Optional[str]]]:
    return {r.target.index: fill_splits.methods_of(r, leaves)
            for r in job.results
            for leaves in [(getattr(job, "leaves_by_split", None) or {}).get(r.target.index)]
            if leaves}


def after_end(job: Any, row: Any) -> None:
    """A result that landed after the final load had fixed its text (a step that outlasted the
    cancel's wait, J1; fourth fix round A2, FILL5-2). A result that is no proof changed nothing.
    A late proof changed ``patched_text``: no load covered it, so its ``confirmed`` stays null.
    After a load that ran, the lemma verdicts are for the text that load read, not for
    ``patched_text``, so there are none, and ``final_check`` says why (``cause: late_proof``, the
    line; seventh round, LEMMA8-6). When no load ran, its own cause still says why (FILL9-2); when
    none was needed, the late proof is the cause, and no load checked it."""
    if getattr(row, "outcome", None) != SH_PROVED or not getattr(row, "replacement", None):
        return
    fc = getattr(job, "final_check", None)
    if fc is None:
        return
    if not fc.get("loads"):
        if fc.get("cause") is None:  # nothing was needed when the job ended
            _mark_late(job, [row.target.line], "arrived after the job ended: no load checked it")
        return
    _mark_late(job, [row.target.line], "arrived after the final load: the lemma verdicts were for "
               "the text that load read")


def _mark_late(job: Any, lines: List[int], what: str) -> None:
    """``final_check`` for a proof (or proofs) at ``lines`` that no load covered: no lemma
    verdict, ``cause: late_proof``, and the document no longer holds ``patched_text``."""
    fc = job.final_check
    job.lemmas = None
    where = ", ".join(str(n) for n in lines)
    fc.update(cause=fill_ends.word(CheckCause.LATE_PROOF), reason=f"the proof at line {where} {what}")
    if fc.get("document_holds_patched_text"):
        fc.update(document_holds_patched_text=False,
                  note=f"the session's document does not hold patched_text (the proof at line "
                       f"{where} {what.split(':')[0]})")


def _late_lines(job: Any, plan: Plan) -> List[int]:
    """The lines of the proofs ``patched_text`` holds that the load's plan did not (results that
    landed while the load waited for the session's lock; FILL9-1)."""
    planned = {id(r) for r, _span in plan.rows}
    return [r.target.line for r in fill_checks.rows(job)
            if getattr(r, "replacement", None) and r.outcome == SH_PROVED and id(r) not in planned]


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
    """The body's ``final_check`` before the load has ended: ``running`` while it runs; once the
    job's own prover died of memory, its cause is ``memory_error`` already, whoever stopped the
    job first (fifth fix round C2, FILLEND6-1; owner Q5): nothing loads on a dead prover, and the
    discard's 404 record (``ended_record``) is built from this body. Else None."""
    own = getattr(job, "own_memory_error", None)
    if not getattr(job, "final_phase", False) and not own:
        return None
    why = f"the job's prover ran out of memory and died ({own})" if own else None
    return {"status": "running" if getattr(job, "final_phase", False) else "not_run",
            "loads": int(getattr(job, "final_loads", 0) or 0),  # the loads that began (FILL7-4, FILLEND7-3)
            "reason": why, "cause": fill_ends.word(CheckCause.MEMORY_ERROR) if own else None,
            "document_holds_patched_text": None if not own else False,
            "note": "the final load of patched_text runs" if not own else
            f"the session's document does not hold patched_text ({why})"}


def check_needed(job: Any) -> bool:
    """The final load has something to confirm: a row kept in ``patched_text`` (fifth fix round
    A4, RV6-2: else every end reads ``not_needed``)."""
    return any(kept(r) for r in fill_checks.rows(job))


def skip(job: Any, why: str, cause: CheckCause) -> None:
    """The final load did not run: no row is confirmed (``confirmed`` stays null), and
    ``final_check`` says why (``cause``, C1). With nothing kept it was not needed, whatever the end
    (RV6-2), unless a memory error ended the job: that word stays, since after it no new job is
    advised (owner Q5)."""
    if cause is not CheckCause.MEMORY_ERROR and not check_needed(job):
        _set(job, "not_needed", 0, None)
        return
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
    """The final load (module docstring). Never raises: a failure leaves the rows unconfirmed."""
    refusal = why_not(manager, session, job)
    if refusal is not None:
        skip(job, *refusal)
        return
    if not check_needed(job):
        _set(job, "not_needed", 0, None)
        return
    job.final_phase = True
    job.final_loaded = True  # the status says pass 2 from here: the document changes (MCP-4)
    try:
        for n in (1, 2):
            plan = plan_of(job)  # before the lock wait: a late result is no part (A2)
            watch = fill_memory.Watch(manager, job, session, "a fill job's final load")  # B1

            def call(p: Plan = plan, w: fill_memory.Watch = watch) -> Loaded:
                job.final_loads += 1  # final_check.loads on any path (MCP6-1)
                return _load(manager, job, session, p, w)

            try:
                fut = await session_ops.start_op(session, call, wait_s(job),
                                                  check=_load_check(manager, job, session))
                watch.attach(fut)  # its memory error: the server-wide part runs (FILL4-3, B1)
                loaded = await asyncio.shield(fut)
            except NotNow as exc:  # nothing was loaded: the status says why (FILL4-2, -4, -8)
                job.final_loaded = n == 2  # the document holds the text still, or the first load's
                _set(job, "not_run" if n == 1 else "not_confirmed", n - 1, str(exc), exc.cause)
                return
            except (Failed, StrictRefused) as exc:
                why = "; ".join(exc.findings) if isinstance(exc, StrictRefused) else str(exc)
                job.document_text = None if isinstance(exc, StrictRefused) or "reset" in why else plan.text
                _set(job, "not_confirmed", n, why, getattr(exc, "cause", CheckCause.LOAD_FAILED))
                await watch.settled()  # as a fill step's (FILL4-3): suspends only at critical
                return
            job.document_text = plan.text
            rejected, unseen = rejections(plan, loaded.commands)
            for r, _span in plan.rows:
                if id(r) not in rejected and r not in unseen:
                    r.confirmed = True
            if not rejected:
                late = plan.text != job.patched_text()[0]  # a proof landed during the load (FILL9-1)
                if loaded.records is not None and not late:
                    job.lemmas = fill_lemmas.verdicts(loaded.commands, loaded.records)
                if unseen:
                    lines = ", ".join(str(r.target.line) for r in unseen)
                    _set(job, "not_confirmed", n, f"the load's report holds no command where the proofs at line "
                         f"{lines} stand: they are kept, not confirmed", CheckCause.LOAD_FAILED)
                    return
                _set(job, "confirmed" if n == 1 else "dropped", n, None)
                if late:
                    _mark_late(job, _late_lines(job, plan), "arrived while the final load ran: the lemma "
                               "verdicts would be for the text that load read")
                return
            before = _methods(job)
            for r, _span in plan.rows:
                if id(r) in rejected:
                    drop(job, r, rejected[id(r)])
            _reclose_splits(job, before, "the final load rejected a leaf's proof")
            if n == 2:
                lines = ", ".join(str(r.target.line) for r, _s in plan.rows if id(r) in rejected)
                _set(job, "not_confirmed", n, f"the second load still rejected the proofs at line {lines}; "
                     "they were dropped, and the session's document holds the text of that load",
                     CheckCause.SECOND_CHECK)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill final load failed session=%s: %s", job.session_id, exc)
        lost = await asyncio.to_thread(discard_if_poisoned, exc, session, manager, "fill final load")
        job.document_text = None
        _set(job, "not_confirmed", job.final_loads, str(exc).splitlines()[0] if str(exc) else type(exc).__name__,
             CheckCause.SESSION_LOST if lost else CheckCause.JOB_ERROR)
    finally:
        job.final_phase = False
