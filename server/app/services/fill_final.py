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
(the lease ends with the job); its rows are unconfirmed and say so. A row whose proof rests on the
job's own proofs is ``proved`` only once the final check confirmed it: unconfirmed, it says
``rests_on_sorry`` (owner Q2 (ii): when the check cannot tell, the row is not proved).
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple

from server.app.core.logging import get_logger
from server.app.errors import StrictRefused
from server.app.services import fill_checks, fill_patch, fill_splits, memory_suspension, session_ops
from server.app.services.backend_waits import discard_if_poisoned, fill_check_wait_s, report_call_wait_s
from server.app.services.sledgehammer_budget import fill_check_s
from server.app.services.success_checker import SH_PROVED

logger = get_logger(__name__)

RESTS = fill_checks.OUTCOME_RESTS_ON_SORRY


class Failed(Exception):
    """The final check's load or checks could not run: every row stays unconfirmed."""


# ----------------------------------------------------------------- which rows


def kept(row: Any) -> bool:
    """A row whose text is in ``patched_text``: a proof, or a split skeleton."""
    return row is not None and row.replacement is not None and row.outcome in (
        SH_PROVED, fill_splits.OUTCOME_SPLIT)


def needs_check(row: Any) -> bool:
    """A proved row whose proof rests on the job's own proofs, or a candidate put in for the
    final check (A4)."""
    return fill_checks.proved(row) and (bool(row.depends_on) or bool(getattr(row, "pending", False)))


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
    """A candidate the final check does not use: the row is as its stages left it (``rests_on_sorry``
    or a later stage's own outcome), and its reason says why the candidate was not used."""
    cand = row.candidate
    if getattr(row, "pending", False) and getattr(row, "before_final", None) is not None:
        row.outcome, row.reason, row.stage, row.depends_on = row.before_final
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


def why_not(manager: Any, session: Any) -> Optional[str]:
    """Why the final check must not load now, or None."""
    if session is None:
        return "the job's session is gone"
    mark = memory_suspension.suspended(session)
    if mark is not None:
        return f"every session is suspended after a memory error ({mark.cause})"
    monitor = getattr(manager, "memory", None)
    if str(getattr(monitor, "last_state", "ok")) == "critical":
        return "memory is critical"
    return None


def _load_and_check(manager: Any, job: Any, session: Any, text: str, plan: List[Any]) -> Dict[int, Any]:
    """In the operation's thread: load ``text`` as the split pass's reload does, then check each
    planned row at its host in the loaded text. Raises ``Failed`` when no verdict can be read."""
    from server.app.services import fill_stages  # noqa: PLC0415  (cycle)
    out = fill_stages.reload_call(manager, job, session, text)()
    result, override = out
    if override:
        raise Failed(f"the load lost the session ({override})")
    report = (getattr(session, "last_chunk_report", None) or {}).get("report") or {}
    line = memory_suspension.load_undone(session, manager, out, report)
    if line is not None:
        raise Failed(f"the load ran out of memory ({line}); the document was reset")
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


def _reclose_splits(job: Any, before: Dict[int, List[Optional[str]]]) -> None:
    """A split whose leaf lost its proof here is closed again with the leaves it keeps."""
    for r in job.results:
        leaves = (getattr(job, "leaves_by_split", None) or {}).get(r.target.index)
        if r.stage != fill_splits.STAGE_SPLIT or not leaves:
            continue
        methods = fill_splits.methods_of(r, leaves)
        if methods != before.get(r.target.index):
            fill_splits.finish_split(r, methods, "the final check refused a leaf's proof")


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
            r.reason = (f"its proof ({text}) rests on this job's own proofs, which the final check "
                        f"could not confirm ({why}); it is not used")
    fill_checks.drop_unsupported(job)
    _reclose_splits(job, before)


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


def _set(job: Any, status: str, loads: int, reason: Optional[str]) -> None:
    patched = job.patched_text()[0]
    holds = getattr(job, "document_text", None) == patched
    job.final_check = {
        "status": status, "loads": loads, "reason": reason,
        "document_holds_patched_text": holds,
        "note": ("the session's document holds patched_text" if holds else
                 "the session's document does not hold patched_text" + (
                     f" ({reason})" if reason else "")),
    }


def skip(job: Any, why: str) -> None:
    """The final check did not run: every kept row is unconfirmed, and says why."""
    for r in job.results:
        if getattr(r, "candidate", None) is not None and not fill_checks.proved(r):
            settle(r, f"the job's final check did not run ({why})")
    _unconfirm(job, f"it did not run: {why}")
    _set(job, "not_run", 0, why)


async def run(manager: Any, job: Any, session: Any) -> None:
    """The final check (module docstring). Never raises: a failure leaves the rows unconfirmed."""
    why = why_not(manager, session)
    if why is not None:
        skip(job, why)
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
            def call(t: str = text, p: List[Any] = plan) -> Dict[int, Any]:
                return _load_and_check(manager, job, session, t, p)

            try:
                checks = await session_ops.run_op(session, call, wait_s(job, len(plan)))
            except (Failed, StrictRefused) as exc:
                why = "; ".join(exc.findings) if isinstance(exc, StrictRefused) else str(exc)
                job.document_text = None if isinstance(exc, StrictRefused) or "reset" in why else text
                _unconfirm(job, why)
                _set(job, "not_confirmed", n, why)
                return
            job.document_text = text
            before = _methods(job)
            refused = [(r, v) for r in plan for v in [verdict(checks.get(id(r)))] if v is not None]
            for r in plan:  # what the lemma still rests on, in patched_text (Q2 (ii))
                check = checks.get(id(r))
                if isinstance(check, dict) and check.get("checked") and verdict(check) is None:
                    r.lemma_rests_on = [str(p) for p in check.get("prior") or []]
                    r.reason = fill_checks.depends_reason(job, r)
            for row, v in refused:
                drop(job, row, v)
            fill_checks.drop_unsupported(job)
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
                _set(job, "not_confirmed", n, why + "; the session's document holds the text of that check")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill final check failed session=%s: %s", job.session_id, exc)
        await asyncio.to_thread(discard_if_poisoned, exc, session, manager, "fill final check")
        job.document_text = None
        _unconfirm(job, f"it failed ({(str(exc).splitlines() or [type(exc).__name__])[0]})")
        _set(job, "not_confirmed", 0, str(exc).splitlines()[0] if str(exc) else type(exc).__name__)
    finally:
        job.final_phase = False
