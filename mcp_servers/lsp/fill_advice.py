"""The fill job's tool result and its advice, as the agent reads them (split out of
fill_tools.py at the source-size gate, fourth fix round): ``shape`` turns the server's §3.2 status
body into the §3.3 result. Why the server stopped a job and why its final check did not confirm
are read from the server's fields only (``stopped_by``, ``final_check.cause``; fourth fix round
C1), never from the words of ``error`` or ``reason``; so is, per row and leaf, whether it was
tried, what cut its work and whether the final check refused it (``tried``, ``cut_by``,
``final_check_refused``; fifth fix round C3)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..common.proof_search import MAY_REST_ON, may_rest_line, names_of
from .pool import FILL_TERMINAL

_RESULT_KEYS = (
    "status",
    "n",
    "done",
    "filled",
    "queue_position",
    "parked",
    "parked_reason",
    "elapsed_s",
    "eta_s",
    "patched_text",
    "error",
    "sledgehammer_peak_mb",
    "stages",
    "parallel",
    "stopping",
    "stopped_by",  # why the server stopped the job (fourth fix round C1), null: it ended itself
    "final_check",  # the server's final check of patched_text (second fix round A2)
)
# A job the server (a memory error's suspension) or a cancel is stopping: its status stays
# `running`, with `stopping: true` and an ETA of 0, until its steps have left the session (owner
# Q7, round 2 fixes 2 C2). It runs no new step; the next poll that sees it over has its results.
STOPPING = ("The job is ending ({why}): the server waits for its last step to leave the file's "
            "session, and no further sorry is tried. Do not call isabelle_fill_sorries again or "
            "cancel it again: poll isabelle_fill_status(file_path) until it is over (status "
            "done, cancelled or error), then read its results and patched_text.")


# Why the server stopped the job (`stopped_by`) and why its final check did not confirm its rows
# (`final_check.cause`): fields the server defines once (fourth fix round C1; owner Q4: "the LSP
# reads only fields, no phrases"). Three of their words choose a wording here; any other word of a
# known server gets the plain one, and a server older than the fields the neutral one.
MEMORY_ERROR = "memory_error"  # a memory error: whether a new job helps is unknown (no "call again")
MEMORY_CRITICAL = "memory_critical"  # the tier was critical and no memory error happened
BUDGET = "max_total_s"  # the job's max_total_s ran out before the check

# The server's final check (second fix round A2) did not confirm the job's dependent proofs.
UNCONFIRMED = ("not_confirmed", "not_run")
_FINAL_HEAD = ("The server's final check of patched_text did not confirm line(s) {lines} ({why}): "
               "their proofs rest on this job's own proofs, so they are not used. ")
FINAL_UNCONFIRMED = _FINAL_HEAD + (
    "Write patched_text to the file and call isabelle_fill_sorries again: the proofs they rested "
    "on are then in the file.")
# ... after a memory error (no "call again": whether a new job helps is unknown, MCP4-5)
FINAL_UNCONFIRMED_MEMORY = _FINAL_HEAD + (
    "Write patched_text to the file (the proofs in it stand). Whether a new fill job would prove "
    "these lines is unknown after a memory error: decide from the memory facts "
    "(isabelle_memory_status()) whether and when to start one; nothing repeats it for you.")
# ... the tier alone (no memory error): a new job's final check also waits for it to drop
FINAL_UNCONFIRMED_CRITICAL = _FINAL_HEAD + (
    "Memory was critical when the check was due, so it did not load (no memory error happened). "
    "Write patched_text to the file (the proofs in it stand). A new fill job's final check does "
    "not load either while memory is critical: read the memory facts (isabelle_memory_status()) "
    "before you call isabelle_fill_sorries again; nothing repeats it for you.")
# ... the job's own budget
FINAL_UNCONFIRMED_BUDGET = _FINAL_HEAD + (
    "The job's max_total_s ran out before the check could load patched_text. Write patched_text "
    "to the file and call isabelle_fill_sorries again (with a larger max_total_s if this job used "
    "its whole budget): the proofs they rested on are then in the file.")
# ... a memory stop with no unconfirmed or untried row to word it on
MEMORY_STOP_LINE = (
    "A memory error stopped this job or its final check (memory_error): whether a new fill job "
    "would help is unknown after a memory error: decide from the memory facts "
    "(isabelle_memory_status()) whether and when to start one; nothing repeats it for you.")
# ... a server older than `stopped_by` and `final_check.cause`: it does not say why
FINAL_UNCONFIRMED_NEUTRAL = _FINAL_HEAD + (
    "Write patched_text to the file (the proofs in it stand). This server does not state why the "
    "check did not confirm them (no `final_check.cause`): read the reason above and the job's "
    "error, and decide from them (and from isabelle_memory_status() when they name memory) "
    "whether to call isabelle_fill_sorries again; nothing repeats it for you.")
# A row that waits for the final check (third fix round A1; owner Q2 = (a)): not proved until the
# check confirms it, not in `filled`, its proof not in patched_text.
AWAITING = "awaiting_check"
AWAITING_LINE = ("Line(s) {lines} have a proof that rests on this job's own proofs: it waits for "
                 "the server's final check of patched_text, so it is not proved yet (not in "
                 "`filled`, not in patched_text). {when} Poll isabelle_fill_status(file_path) "
                 "until the job is over: then each such line is `proved` (`confirmed: true`) or "
                 "`rests_on_sorry` (`confirmed: false`, with the reason).")
LATE_AWAITING = "the job is over and its final check did not confirm them"


def awaits(row: Dict[str, Any], running: bool) -> bool:
    """The row waits for the final check: ``awaiting_check``, or, while the job runs, ``proved``
    on the job's own proofs (``depends_on``) without ``confirmed: true`` (a server before A1).
    The advice waits for ``confirmed``."""
    if row.get("outcome") == AWAITING:
        return True
    return (running and row.get("outcome") == "proved" and bool(row.get("depends_on"))
            and row.get("confirmed") is not True)


def stop_fields(body: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], bool]:
    """``(stopped_by, final_check.cause, stated)``: the server's words for why the job stopped
    and why its final check did not confirm; ``stated`` is False for a server older than them."""
    final = body.get("final_check") if isinstance(body.get("final_check"), dict) else {}
    stated = "stopped_by" in body or "cause" in final
    return body.get("stopped_by"), final.get("cause"), stated


def memory_stop(body: Dict[str, Any]) -> bool:
    """A memory error stopped the job or its final check, as the server's fields say."""
    stopped_by, cause, _ = stop_fields(body)
    return MEMORY_ERROR in (stopped_by, cause)


def memory_end(body: Dict[str, Any]) -> bool:
    """A memory error ended the job or cut a row's work, as the server's fields say
    (``stopped_by``, ``final_check.cause``, a row's or leaf's ``cut_by``): no new job is advised
    then (owner M3, Q5)."""
    rows = [p for r in body.get("results") or [] for p in [r, *(r.get("leaves") or [])]]
    return memory_stop(body) or any(p.get("cut_by") == MEMORY_ERROR for p in rows)


def _final_line(body: Dict[str, Any], final: Dict[str, Any], lines: List[int],
                why: Optional[str] = None) -> str:
    """The final check's line for its unconfirmed rows, worded by the server's fields (never by
    the words of ``error`` or ``reason``)."""
    why = why or final.get("reason") or "no reason given"
    _stopped_by, cause, stated = stop_fields(body)
    if memory_end(body):  # also a row's memory cut (C2: whatever stopped_by says)
        text = FINAL_UNCONFIRMED_MEMORY
    elif cause == MEMORY_CRITICAL:
        text = FINAL_UNCONFIRMED_CRITICAL
    elif cause == BUDGET:
        text = FINAL_UNCONFIRMED_BUDGET
    else:
        text = FINAL_UNCONFIRMED if stated else FINAL_UNCONFIRMED_NEUTRAL
    return text.format(lines=lines, why=why)


def is_stopping(body: Dict[str, Any]) -> bool:
    """The job's status says it is being stopped and is not over yet."""
    return bool(body.get("stopping")) and body.get("status") not in FILL_TERMINAL


def _stopping_advice(body: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[str]:
    stopped_by = body.get("stopped_by")
    why = str(body.get("error") or (f"stopped_by {stopped_by}" if stopped_by else
                                    "a cancel or a memory error stops it"))
    advice = [STOPPING.format(why=why)]
    pending = [r["line"] for r in rows if r.get("outcome") == "pending"]
    if pending:
        advice.append(f"Line(s) {pending} will not be tried: the job is stopping.")
    return advice


def _rows(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """§3.3: the §3.2 rows without the command index (agents act by line); ``depends_on``
    names lines too (FILL2-10)."""
    line_of = {r.get("index"): r.get("line") for r in results}
    out = []
    for r in results:
        row = {k: v for k, v in r.items() if k != "index"}
        if row.get("depends_on"):
            row["depends_on"] = [line_of.get(i, i) for i in row["depends_on"]]
        out.append(row)
    return out


# What the server states per row and per split leaf (fifth fix round C3; owner Q8-4, MCP6-1,
# MCP6-3): whether it was tried, which end word (``fill_ends``) cut some of its work (the row
# untried, an untried leaf, a skipped isar retry), and whether the final check refused it. The
# LSP reads these fields, never a phrase of ``reason``; a server older than them gets the
# neutral wording.
ROW_FIELDS = ("tried", "cut_by", "final_check_refused")
ROWS_NEUTRAL = (
    "Line(s) {lines} are not proved. This server does not state per row whether a row was tried "
    "or what cut its work (no `tried`, `cut_by`): read each row's outcome and reason and the "
    "job's error, and decide from them (and from isabelle_memory_status() when they name memory) "
    "whether to prove them by hand or start a new fill job; nothing repeats it for you.")
# ... and does not state which rows its final check refused (no `final_check_refused`)
FINAL_ROWS_NEUTRAL = (
    "The server's final check of patched_text did not confirm line(s) {lines} ({why}), so they "
    "are not used. This server does not state per row whether the check refused a row (no "
    "`final_check_refused`): a row whose `rests_on` names a lemma that still contains sorry needs "
    "that lemma proved first; read each row's reason, write patched_text to the file (the proofs "
    "in it stand) and decide whether a new fill job would help (from isabelle_memory_status() "
    "when the reasons name memory); nothing repeats it for you.")


def rows_stated(rows: List[Dict[str, Any]]) -> bool:
    """Every row states the C3 fields (False for a server older than them)."""
    return all(k in r for r in rows for k in ROW_FIELDS)


def refused_by_check(row: Dict[str, Any]) -> bool:
    """A row the server's final check of patched_text refused, as the row says
    (``final_check_refused``, C3): it rests on sorry in patched_text (re-audit MCP5-3, MCP6-1)."""
    return row.get("final_check_refused") is True


def untried(row: Dict[str, Any]) -> bool:
    """The server never tried the row, as the row says (``tried: false``, C3)."""
    return row.get("tried") is False


def _sorry_advice(rows: List[Dict[str, Any]], unconfirmed: List[int],
                  awaiting: List[int], refused_lines: List[int]) -> List[str]:
    """FILL2-10: a proof found that rests on a lemma still containing sorry is not used (owner:
    a lemma is never proved from one); a proof that rests on the job's own proofs is used once
    the final check confirms it. A row the final check did not confirm (``unconfirmed``), or
    still waits for (``awaiting``), rests on lemmas the job proved: the final check's line speaks
    for it, not "prove those lemmas first" (MCP4-5, A1). A row the final check refused
    (``refused_lines``, the row's ``final_check_refused``) keeps the lemma advice: it rests on
    sorry in patched_text (MCP5-3, MCP6-1)."""
    advice: List[str] = []
    refused = [r for r in rows if r["line"] in refused_lines]
    blocked = [r for r in rows if r.get("rests_on") and r.get("outcome") != "proved"
               and r["line"] not in unconfirmed and r["line"] not in awaiting
               and r["line"] not in refused_lines]
    if refused:
        names = sorted({n for r in refused for n in r.get("rests_on") or []})
        advice.append(
            "The server's final check of patched_text refused the proof(s) found for line(s) "
            f"{[r['line'] for r in refused]}: in patched_text they rest on "
            f"{', '.join(names) or 'a lemma (see each reason)'}, which still contain(s) sorry, so "
            "they are not used (no lemma is proved from a sorry lemma). Prove those first, or fix "
            "them (a false lemma makes anything provable), then call isabelle_fill_sorries again.")
    if blocked:
        names = sorted({n for r in blocked for n in r["rests_on"]})
        advice.append(
            f"A proof was found for line(s) {[r['line'] for r in blocked]}, but it rests on "
            f"{', '.join(names)}, which still contain(s) sorry, so it was not used (no lemma is "
            "proved from a sorry lemma). Prove those first, or fix them (a false lemma makes "
            "anything provable), then call isabelle_fill_sorries again.")
    leaning = [r for r in rows if r.get("outcome") == "proved" and r.get("depends_on")
               and r["line"] not in awaiting]
    if leaning:
        advice.append(
            f"Line(s) {[r['line'] for r in leaning]} were proved with this job's own proofs of "
            f"line(s) {sorted({d for r in leaning for d in r['depends_on']})}: write patched_text as "
            "a whole; if you change one of those proofs, check these lines again.")
    return advice


def _may_rest_advice(rows: List[Dict[str, Any]]) -> List[str]:
    """Proved rows (or proved split leaves) whose ``may_rest_on`` names sorry facts Isabelle's
    record cannot rule out (fifth fix round A2; owner Q8-3): the proof stands, as Isabelle
    accepts it, and those facts are named as unknown; never a refusal, never "clean"."""
    lines: List[int] = []
    names: List[str] = []
    for r in rows:
        parts = [r] + [lf for lf in r.get("leaves") or [] if isinstance(lf, dict)]
        found = names_of([n for p in parts if p.get("outcome") == "proved"
                          for n in p.get(MAY_REST_ON) or []])
        if found:
            lines.append(r["line"])
            names += [n for n in found if n not in names]
    if not lines:
        return []
    return [may_rest_line(f"Line(s) {lines} are proved as Isabelle accepts them, but each such "
                          f"row's {MAY_REST_ON} names a sorry fact its proof may rest on.", names)]


def _stopped(body: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[int]:
    """Lines the server never tried because the job stopped or ended before them (caller-reporting
    G19): ``tried: false`` and a ``cut_by`` other than the budget (C3). A cancelled job's untried
    rows get the cancel's own line, the budget's rows the budget line."""
    if body.get("status") == "cancelled":
        return []
    return [r["line"] for r in rows if untried(r) and r.get("cut_by") != BUDGET]


def _stopped_advice(body: Dict[str, Any], rows: List[Dict[str, Any]], lines: List[int]) -> str:
    """No "call again at once" for a job a memory error stopped (owner decision M3): whether a new
    job helps is unknown, so the caller decides from the memory facts. Read from the server's
    ``stopped_by`` / ``final_check.cause`` (C1) and the rows' ``cut_by`` (C3); a server older than
    them gets the neutral line."""
    stopped_by, _cause, stated = stop_fields(body)
    if memory_stop(body) or any(r.get("cut_by") == MEMORY_ERROR for r in rows
                                if r["line"] in lines):
        return (f"A memory error stopped the job before line(s) {lines} were tried (the results "
                "so far are kept). Whether a new fill job would help is unknown: decide from the "
                "memory facts (isabelle_memory_status()) whether and when to call "
                "isabelle_fill_sorries again; nothing repeats it for you.")
    if not stated:
        return (f"The job stopped before line(s) {lines} were tried (see its error). This server "
                "does not state why (no `stopped_by`): decide from its error (and from "
                "isabelle_memory_status() when it names memory) whether a new fill job would help; "
                "nothing repeats it for you.")
    if stopped_by:
        return (f"The job was stopped (stopped_by {stopped_by}; see its error) before line(s) "
                f"{lines} were tried; a new fill job tries them if you call isabelle_fill_sorries "
                "again.")
    if body.get("error"):
        return f"The job stopped before line(s) {lines} were tried (see its error)."
    return f"Line(s) {lines} were not tried (see each row's reason)."


def _budget_line(rows: List[Dict[str, Any]], lines: List[int]) -> str:
    """The job's ``max_total_s`` cut work on ``lines`` (``cut_by``, C3): rows never tried, and
    tried rows whose split leaf or isar retry it cut. "Call again", not "by hand"."""
    cut = [r for r in rows if r["line"] in lines]
    never = [r["line"] for r in cut if untried(r)]
    part = [r["line"] for r in cut if not untried(r)]
    what = " and before ".join(
        ([f"line(s) {never} were tried"] if never else [])
        + ([f"part of the work on line(s) {part} was tried (a split leaf or the isar retry)"]
           if part else []))
    why = str(cut[0].get("reason") or BUDGET) if cut else BUDGET
    return (f"The job's max_total_s ran out before {what} ({why}): call isabelle_fill_sorries "
            "again later (a parked job waits for the server's memory tier to drop) or with a "
            "larger max_total_s.")


def shape(body: Dict[str, Any], continuing: bool) -> Dict[str, Any]:
    """The tool result of §3.3 from a §3.2 status body, with the advice."""
    out: Dict[str, Any] = {k: body.get(k) for k in _RESULT_KEYS}
    out["continuing"] = continuing
    rows = out["results"] = _rows(body.get("results") or [])
    stated = rows_stated(rows)  # C3: a server older than the per-row fields gets neutral lines
    final = body.get("final_check") or {}
    refused = [r["line"] for r in rows if refused_by_check(r)]  # MCP5-3, MCP6-1
    unconfirmed = [r["line"] for r in rows if r.get("confirmed") is False
                   and r.get("outcome") != "proved" and r["line"] not in refused
                   ] if final.get("status") in UNCONFIRMED else []
    awaiting = [r["line"] for r in rows if awaits(r, continuing)]
    late = [] if continuing else [ln for ln in awaiting if ln not in unconfirmed]  # job over
    unconfirmed += late  # a job over that still shows a waiting row: not proved, and said so
    blocked = [r["line"] for r in rows if r["line"] in refused or (
        r.get("rests_on") and r.get("outcome") != "proved" and r["line"] not in unconfirmed
        and r["line"] not in awaiting)]
    unsolved = [r["line"] for r in rows
                if r.get("outcome") not in ("proved", "false") or not r.get("method")]
    # work max_total_s cut (an untried row, leaf or isar retry) is "call again", not "by hand"
    budget = [r["line"] for r in rows if r["line"] in unsolved and r.get("cut_by") == BUDGET]
    # rows the server stopped before trying are neither "by hand" nor "call again" (M3)
    stopped = [ln for ln in _stopped(body, rows) if ln not in budget]
    rest = [line for line in unsolved if line not in budget and line not in stopped
            and line not in blocked  # those need their sorry lemmas proved first (FILL2-10)
            and line not in unconfirmed]  # a new job on the written file proves them (A2)
    never = {r["line"] for r in rows if untried(r)}
    by_hand = [ln for ln in rest if ln not in never] if stated else []  # tried and not proved
    cancelled = [ln for ln in rest if ln in never] if body.get("status") == "cancelled" else []
    neutral = [] if stated else rest  # an older server: whether a row was tried is not stated
    false_rows = [r for r in rows if r.get("outcome") == "false"]
    advice: List[str] = []
    advice += _sorry_advice(rows, unconfirmed, awaiting, refused)
    advice += _may_rest_advice(rows)  # A2: offered, the sorry named as unknown
    if unconfirmed and not continuing:
        why = LATE_AWAITING if late and final.get("status") not in UNCONFIRMED else None
        advice.append(_final_line(body, final, unconfirmed, why) if stated else
                      FINAL_ROWS_NEUTRAL.format(lines=unconfirmed,
                                                why=why or final.get("reason") or "no reason given"))
    if awaiting and continuing:  # not proved until the final check confirms it (A1)
        when = ("The final check of patched_text runs now." if final.get("status") == "running"
                else "The final check runs when the job ends.")
        advice.append(AWAITING_LINE.format(lines=awaiting, when=when))
    if false_rows:
        advice.append(
            "nitpick found a counterexample at line(s) "
            f"{[r['line'] for r in false_rows]}: those statements are FALSE as written -- "
            "fix the statement (missing hypothesis, wrong bound, wrong quantifier), do not try to prove it."
        )
    if continuing and is_stopping(body):  # ending: no "keeps running", no ETA (C2, Q7)
        advice += _stopping_advice(body, out["results"])
    elif continuing:
        pending = [r["line"] for r in out["results"] if r.get("outcome") == "pending"]
        if pending:
            advice.append(f"Not tried yet (pending, the job is still running): line(s) {pending}.")
        advice.append(
            "The job keeps running server-side (until max_total_s); call "
            "isabelle_fill_status(file_path) to collect it, or "
            "isabelle_fill_cancel(file_path) to stop it. Until it ends, a tool that "
            "changes this file's document answers `fill_in_flight`, and the others "
            "answer `busy` while a step runs. In the job's split pass or its final check of "
            "patched_text (its status says `pass` 2) the file's session holds the job's own "
            "text, not your file: then "
            "every tool that reads that session (goal, source, proof state, queries, facts, "
            "hover, definition, sledgehammer, checkpoint, history, last report) answers "
            "`fill_in_flight` and reads nothing; isabelle_diagnostic_messages and "
            "isabelle_multi_attempt still work on the file's text."
        )
        eta = body.get("eta_s") or {}
        if body.get("parked"):
            advice.append(
                f"The job is parked ({body.get('parked_reason')}): the server is "
                "at critical memory and runs no sledgehammer until the tier drops."
            )
        elif eta:
            advice.append(
                f"Remaining: typical {eta.get('typical')} s, worst {eta.get('worst')} s."
            )
    elif out["filled"]:
        advice.append(
            "Write patched_text to the file, then verify with "
            "isabelle_diagnostic_messages(file_path)."
        )
        if by_hand:
            advice.append(f"Still `sorry` (prove by hand): line(s) {by_hand}.")
    elif out["n"] and by_hand:
        advice.append(
            f"No sorry was closed (line(s) {by_hand}); prove them by hand, or "
            "state intermediate `have` steps and call isabelle_fill_sorries again."
        )
    elif out["n"]:
        pass  # blocked rows, rows cut or never tried: the lines around this say so
    elif body.get("load_success") is False:  # not "no sorry": the file did not load (M10)
        advice.append(f"The file could not be loaded ({body.get('load_error') or 'see its diagnostics'}); "
                      "no fill job was started: fix it (isabelle_diagnostic_messages) and try again.")
    else:
        advice.append("The file has no `sorry`; nothing to fill.")
    if not continuing and body.get("status") == "cancelled" and (cancelled or not stated):
        advice.append(f"The job was cancelled before line(s) {cancelled} were tried." if stated
                      else "The job was cancelled.")  # only rows never tried (M21, MCP6-3)
    if neutral and not continuing:
        advice.append(ROWS_NEUTRAL.format(lines=neutral))
    if budget and not continuing:
        advice.append(_budget_line(rows, budget))
    if stopped and not continuing:
        advice.append(_stopped_advice(body, rows, stopped))
    if memory_end(body) and not continuing and not (unconfirmed or stopped):
        advice.append(MEMORY_STOP_LINE)  # no line above said it (every row proved or refused)
    if body.get("error") and not is_stopping(body):  # a stopping job's error is its stop's why
        advice.append(f"The job ended with an error: {body['error']}.")
    out["advice"] = advice
    return out

