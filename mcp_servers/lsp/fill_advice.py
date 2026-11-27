"""The fill job's tool result and its advice, as the agent reads them (split out of
fill_tools.py at the source-size gate, fourth fix round): ``shape`` turns the server's §3.2 status
body into the §3.3 result. Why the server stopped a job and why its final load did not run are
read from the server's fields only (``stopped_by``, ``final_check.cause``; fourth fix round C1),
never from the words of ``error`` or ``reason``; so is, per row and leaf, whether it was tried and
what cut its work (``tried``, ``cut_by``; fifth fix round C3).

Design (A) of the replacement round (owner, 2026-11-24, "Adapte A"; CONTRACT §2, §3): a row is
proved or not by its own step check (``outcome``; ``rests_on`` names the sorried theorems its
proof used), and ``confirmed`` says whether the final load of patched_text accepted it (false:
rejected and dropped from patched_text). No row waits on another row. Each lemma of patched_text
has Isabelle's verdict after that load (``lemmas``: ``proved``, ``rests_on_sorry`` with
``rests_on`` and ``sorry_lines``, ``cannot_be_read`` with Isabelle's ``error``), or ``lemmas:
null`` when no final load ran (``final_check.cause`` says why)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..common.memory_advice import STATE_TEXT
from ..common.memory_facts import SCOPE_TEXT
from .config import Config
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
    "final_check",  # the server's final load of patched_text (second fix round A2)
    "lemmas",  # each lemma's verdict after that load; null when none ran (replacement round A2)
)
#: The server's fields the result leaves out or reshapes; every other field passes through as the
#: server sent it (an intermediary forwards what it does not recognise, RFC 9110 §5.1). ``current``
#: is an index into the job's targets; the rows (``results``) lose their command ``index``: the
#: agent acts by line.
HIDDEN = ("current", "results")
MEMORY_STATUS = "isabelle_memory_status()"
# A fill load that timed out: the tool loads with the MCP's fixed budget, which a call cannot raise
LOAD_TIMED_OUT = (
    "The file's load timed out after this tool's fixed load budget ({budget:g} s, the MCP setting "
    "ISABELLE_MCP_LSP_LOAD_TIMEOUT): no fill job was started, and this is no verdict on the text. "
    "{state}This tool cannot raise that budget: shorten or split the file, or ask whoever runs "
    "this MCP server to raise ISABELLE_MCP_LSP_LOAD_TIMEOUT.")
# ... at critical memory (a timed-out fill POST, or a split pass's reload that timed out)
LOAD_TIMED_OUT_CRITICAL = (
    "The server's memory was critical when this load ended (memory_state critical): a slow load "
    "can be memory pressure, not the text. " + MEMORY_STATUS + " shows the memory now; nothing "
    "repeats the call for you.")
# A job a cancel, a release or a close is stopping: its status stays
# `running`, with `stopping: true` and an ETA of 0, until its steps have left the session (owner
# Q7, round 2 fixes 2 C2). It runs no new step; the next poll that sees it over has its results.
STOPPING = ("The job is ending ({why}): the server waits for its last step to leave the file's "
            "session, and no further sorry is tried. Do not call isabelle_fill_sorries again or "
            "cancel it again: poll isabelle_fill_status(file_path) until it is over (status "
            "done, cancelled or error), then read its results and patched_text.")


# Why the server stopped the job (`stopped_by`) and why its final load of patched_text did not
# run (`final_check.cause`): fields the server defines once (fourth fix round C1; owner Q4: "the
# LSP reads only fields, no phrases"). Two of their words choose a wording here; any other word
# gets the plain one.
MEMORY_ERROR = "memory_error"  # a memory error: whether a new job helps is unknown (no "call again")
BUDGET = "max_total_s"  # the job's max_total_s ran out before the load

# A row the final load of patched_text rejected (``confirmed: false``): dropped from patched_text.
REJECTED_LINE = (
    "The server's final load of patched_text rejected the proof(s) found for line(s) {lines} "
    "(Isabelle's error is in each row's reason), so they were dropped from patched_text, where "
    "the `sorry` stays. Prove them by hand.")
# ... a memory stop with no other line to word it on
MEMORY_STOP_LINE = (
    "A memory error stopped this job or its final check (memory_error): whether a new fill job "
    "would help is unknown after a memory error: decide from the memory facts "
    "(isabelle_memory_status()) whether and when to start one; nothing repeats it for you.")
# Which memory ran out when a memory end stopped the job (`memory_scope`), said of the job's own
# work: the status poll that shows it ran nothing, so the common words ("this call",
# memory_facts.SCOPE_TEXT) are not true here. {work} is the work that ran out, by the fields
# (``_ran_out``).
JOB_SCOPE_TEXT = {
    "prover_cap": (
        "A prover of this job (its own or a parallel helper's) reached its own memory limit (its "
        "ML heap cap) in {work}, while the server had memory to spare (memory_scope prover_cap): "
        "that work fails again the same way, also once memory frees, so change or split {text} "
        "({how}) before a new fill job tries it."),
    "container": (
        "The prover server as a whole ran out of memory during {work} (memory_scope container): "
        "that work may succeed once memory frees. Read {memory_status} first: its tier (`state`) "
        "says how short memory is now; its `admission` is about a new session or a build. None "
        "of them says that the job's text fits in memory."),
    "gateway": SCOPE_TEXT["gateway"],
}
# The work that ran out: one sorry's step (the try0 and nitpick probe, a sledgehammer step), or a
# load of the job's whole text (the split pass's reload, the final load of patched_text)
RAN_OUT_STEP = {
    "work": "a step on one of the job's sorries",
    "text": "the goal of the sorry whose step ran out",
    "how": "smaller steps, one subgoal at a time, intermediate `have` steps, fewer facts or "
           "smaller terms"}
RAN_OUT_LOAD = {
    "work": "a load of the job's whole text, the split pass's reload or the final load of "
            "patched_text",
    "text": "the theory",
    "how": "smaller theories, or shorter proofs in it"}

# The verdicts of a lemma and of a row's step check (CONTRACT §1, §2): the server's words.
PROVED = "proved"
RESTS_ON_SORRY = "rests_on_sorry"
CANNOT_BE_READ = "cannot_be_read"
LEMMAS_RESTING = (
    "Lemma(s) still resting on sorry in patched_text, so not proved (Isabelle's record after the "
    "final load, and the `sorry` left in their text): {items}. Prove or fix the theorems each "
    "names (a false lemma makes anything provable) and the lines where a `sorry` is left, then "
    "{again}")
# `cannot_be_read`, worded by its `cause` (owner D4, seventh round; the server's words)
FAILED_PROOF, UNNAMED, READ_FAILED = "failed_proof", "unnamed", "read_failed"
LEMMAS_UNREAD = (
    "Lemma(s) whose record cannot be read, so not proved (a proof in each failed): {items}. Fix "
    "that proof (isabelle_diagnostic_messages(file_path) shows it once patched_text is in the "
    "file), then {again}")
LEMMAS_UNNAMED = (
    "Unnamed statement(s), so not proved: Isabelle stores no fact for an unnamed statement and "
    "keeps no record of it to read: {items}. Name each one (`lemma my_name: ...`) to have it "
    "read, then {again}")
LEMMAS_NOT_READ = (
    "Lemma(s) not proved because IPS could not read Isabelle's record of them (no verdict on "
    "their proofs): {items}. Write patched_text to the file and load it with "
    "isabelle_diagnostic_messages(file_path): its `used_sorry` says whether the text still rests "
    "on sorry.")
LEMMAS_OTHER = ("Lemma(s) with a verdict this MCP does not know: {items}. Read the server's "
                "`lemmas` for what it means.")
LEMMAS_UNREAD_NEUTRAL = (
    "Lemma(s) whose record cannot be read, so not proved: {items}. This server does not say why "
    "(no `cause`): read each one's error.")
_UNREAD_BY_CAUSE = {FAILED_PROOF: LEMMAS_UNREAD, UNNAMED: LEMMAS_UNNAMED, READ_FAILED: LEMMAS_NOT_READ}
LEMMAS_PROVED = ("Proved in patched_text (Isabelle's record: no sorry; no `sorry` left in their "
                 "text; another oracle Isabelle accepts is named): lemma(s) {items}.")
# The end of a line that sends the agent to a new fill job, and its words after a memory end, when
# whether a new job helps is unknown (MCP4-5, MCPREC8-5)
AGAIN = "call isabelle_fill_sorries again on the written file."
AGAIN_AFTER_MEMORY = ("decide from the memory facts (isabelle_memory_status()) whether a new "
                      "isabelle_fill_sorries job would help: after a memory error that is unknown.")
# `lemmas: null` once the job is over: no lemma was checked as a whole; {what} by the final
# check's status (MCPREC8-4): a load that did not run, or one that ran and gave no verdict
_NOT_CHECKED = ("The lemmas of patched_text were not checked (`lemmas` is null): {what} ({why}); "
                "each row's proof was checked only at its own place. ")
NOT_RUN, NO_VERDICT = ("the server's final load of it did not run",
                       "the server's final load gave no lemma verdict")
NOT_CHECKED = _NOT_CHECKED + (
    "Write patched_text to the file and load it with isabelle_diagnostic_messages(file_path): "
    "its `used_sorry` says whether the text still rests on sorry.")
# ... after a memory error (no "call again": whether a new job helps is unknown, MCP4-5)
NOT_CHECKED_MEMORY = _NOT_CHECKED + (
    "Write patched_text to the file (each proof in it was checked at its place). Whether loading "
    "it now, or a new fill job, would succeed is unknown after a memory error: decide from the "
    "memory facts (isabelle_memory_status()) whether and when to load it "
    "(isabelle_diagnostic_messages(file_path)); nothing repeats it for you.")
# ... the tier alone (no memory error): a new load also waits for it to drop
# ... the job's own budget
NOT_CHECKED_BUDGET = _NOT_CHECKED + (
    "The job's max_total_s ran out before the load. Write patched_text to the file and load it "
    "with isabelle_diagnostic_messages(file_path) (its `used_sorry` says whether the text still "
    "rests on sorry), or call isabelle_fill_sorries again with a larger max_total_s.")


def stop_fields(body: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], bool]:
    """``(stopped_by, final_check.cause, stated)``: the server's words for why the job stopped
    and why its final load did not run; ``stated`` is False for a server older than them."""
    final = body.get("final_check") if isinstance(body.get("final_check"), dict) else {}
    stated = "stopped_by" in body or "cause" in final
    return body.get("stopped_by"), final.get("cause"), stated


def memory_stop(body: Dict[str, Any]) -> bool:
    """A memory error stopped the job or its final load, as the server's fields say."""
    stopped_by, cause, _ = stop_fields(body)
    return MEMORY_ERROR in (stopped_by, cause)


def memory_end(body: Dict[str, Any]) -> bool:
    """A memory error ended the job or cut a row's work, as the server's fields say
    (``stopped_by``, ``final_check.cause``, a row's or leaf's ``cut_by``): no new job is advised
    then (owner M3, Q5)."""
    rows = [p for r in body.get("results") or [] for p in [r, *(r.get("leaves") or [])]]
    return memory_stop(body) or any(p.get("cut_by") == MEMORY_ERROR for p in rows)


def _ran_out(body: Dict[str, Any]) -> Dict[str, str]:
    """Which work of the job ran out of memory, by the fields: a load of the whole text when the
    split pass ended for memory (``split_end.cause``) or the final load ran and its cause is
    memory (``final_check.loads``, ``final_check.cause``); else a step on one sorry."""
    raw_split, raw_final = body.get("split_end"), body.get("final_check")
    split_end: Dict[str, Any] = raw_split if isinstance(raw_split, dict) else {}
    final: Dict[str, Any] = raw_final if isinstance(raw_final, dict) else {}
    load = split_end.get("cause") == MEMORY_ERROR or (
        final.get("cause") == MEMORY_ERROR and bool(final.get("loads")))
    return RAN_OUT_LOAD if load else RAN_OUT_STEP


def _not_checked_line(body: Dict[str, Any], final: Dict[str, Any]) -> str:
    """The line for ``lemmas: null`` once the job is over, worded by the server's fields (never by
    the words of ``error`` or ``reason``)."""
    _stopped_by, cause, _stated = stop_fields(body)
    why = final.get("reason") or cause or "no reason given"
    if memory_end(body):  # also a row's memory cut (C2: whatever stopped_by says)
        text = NOT_CHECKED_MEMORY
    elif cause == BUDGET:
        text = NOT_CHECKED_BUDGET
    else:
        text = NOT_CHECKED
    ran = final.get("status") in ("confirmed", "dropped", "not_confirmed")
    return text.format(why=why, what=NO_VERDICT if ran else NOT_RUN)


def _again(body: Dict[str, Any]) -> str:
    """How a line ends that sends the agent to a new fill job: never "call again" after a memory
    end (MCPREC8-5)."""
    return AGAIN_AFTER_MEMORY if memory_end(body) else AGAIN


def _label(lemma: Dict[str, Any]) -> str:
    name = lemma.get("name")
    return (f"`{name}` (line {lemma.get('line')})" if name
            else f"the unnamed statement at line {lemma.get('line')}")


def _resting(lemma: Dict[str, Any]) -> str:
    """What a ``rests_on_sorry`` lemma still rests on: the sorried theorems Isabelle's record
    names, and the lines of the `sorry` left in its text."""
    parts = []
    if lemma.get("rests_on"):
        parts.append(f"on {', '.join(map(str, lemma['rests_on']))}")
    if lemma.get("sorry_lines"):
        parts.append(f"`sorry` at line(s) {lemma['sorry_lines']}")
    return " and ".join(parts) or "on a sorry its record holds but cannot name"


def _lemma_advice(body: Dict[str, Any], final: Dict[str, Any]) -> Tuple[List[str], bool]:
    """The lemma verdicts' lines once the job is over, and whether a line worded a memory end.
    No line for a body without ``lemmas`` (a server older than them), nor for ``lemmas: null``
    when nothing needed a final load (``not_needed`` with no cause)."""
    if "lemmas" not in body:
        return [], False
    lemmas = body["lemmas"]
    if lemmas is None:
        if final.get("status") == "not_needed" and not final.get("cause"):
            return [], False
        return [_not_checked_line(body, final)], memory_end(body)
    rows = [lm for lm in lemmas if isinstance(lm, dict)]
    resting = [f"{_label(lm)} {_resting(lm)}" for lm in rows
               if lm.get("verdict") == RESTS_ON_SORRY]
    unread: Dict[str, List[str]] = {}
    for lm in rows:
        if lm.get("verdict") == CANNOT_BE_READ:
            text = _UNREAD_BY_CAUSE.get(str(lm.get("cause")), LEMMAS_UNREAD_NEUTRAL)
            unread.setdefault(text, []).append(f"{_label(lm)}: {lm.get('error') or 'no error given'}")
    again = _again(body)
    proved = [_label(lm) + (f" (rests on the oracle {', '.join(map(str, lm['oracles']))})"
                            if lm.get("oracles") else "")
              for lm in rows if lm.get("verdict") == PROVED]  # D3: another oracle named (ENDMCP9-1)
    other = [f"{_label(lm)} (verdict {lm.get('verdict')})" for lm in rows
             if lm.get("verdict") not in (PROVED, RESTS_ON_SORRY, CANNOT_BE_READ)]
    advice = []
    if resting:
        advice.append(LEMMAS_RESTING.format(items="; ".join(resting), again=again))
    for text, items in unread.items():
        advice.append(text.format(items="; ".join(items), again=again))
    if proved:
        advice.append(LEMMAS_PROVED.format(items=", ".join(proved)))
    if other:  # a server newer than this MCP (MCPREC8-7)
        advice.append(LEMMAS_OTHER.format(items="; ".join(other)))
    return advice, False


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
    """§3.3: the §3.2 rows without the command index (agents act by line)."""
    return [{k: v for k, v in r.items() if k != "index"} for r in results]


# What the server states per row and per split leaf (fifth fix round C3; owner Q8-4, MCP6-3):
# whether it was tried, and which end word (``fill_ends``) cut some of its work (the row untried,
# an untried leaf, a skipped isar retry). The LSP reads these fields, never a phrase of
# ``reason``; a server older than them gets the neutral wording.
ROW_FIELDS = ("tried", "cut_by")
ROWS_NEUTRAL = (
    "Line(s) {lines} are not proved. This server does not state per row whether a row was tried "
    "or what cut its work (no `tried`, `cut_by`): read each row's outcome and reason and the "
    "job's error, and decide from them (and from isabelle_memory_status() when they name memory) "
    "whether to prove them by hand or start a new fill job; nothing repeats it for you.")


def rows_stated(rows: List[Dict[str, Any]]) -> bool:
    """Every row states the C3 fields (False for a server older than them)."""
    return all(k in r for r in rows for k in ROW_FIELDS)


def untried(row: Dict[str, Any]) -> bool:
    """The server never tried the row, as the row says (``tried: false``, C3)."""
    return row.get("tried") is False


def rejected(row: Dict[str, Any]) -> bool:
    """The final load of patched_text rejected the row's proof and dropped it from patched_text
    (``confirmed: false``), whatever its outcome word."""
    return row.get("confirmed") is False


def _lines(lines: List[Any]) -> str:
    """A list of row lines as the advice prints them: ``[3, 3 (leaf 2)]``."""
    return "[" + ", ".join(str(n) for n in lines) + "]"


def _sorry_advice(rows: List[Dict[str, Any]], lemmas: Optional[List[Dict[str, Any]]] = None,
                  again: str = AGAIN) -> List[str]:
    """FILL2-10, by the row's own step check (Q1): a proof found whose own theorem rests on a
    sorried theorem is not used (owner: a lemma is never proved from one); ``rests_on`` names
    those theorems. Each row is checked against the submitted text, where every other target keeps
    its sorry (owner D2, seventh round), so a name in ``rests_on`` may be a lemma this job proved:
    its verdict after the final load is ``proved``. Those rows are told the next job can use it."""
    # a split leaf is a row of its own here (D2 is the split pass's case; CLOSE-5), named by its
    # split row's line and its leaf number
    flat = [r for r in rows] + [dict(lf, line=f"{r.get('line')} (leaf {lf.get('leaf')})")
                                for r in rows for lf in r.get("leaves") or [] if isinstance(lf, dict)]
    blocked = [r for r in flat if r.get("outcome") == RESTS_ON_SORRY and not rejected(r)]
    if not blocked:
        return []

    def names_of(lem: Dict[str, Any]) -> List[str]:  # a statement's names, joined by ", " (D4)
        return [n for n in str(lem.get("name") or "").split(", ") if n]

    filled = {n for lem in lemmas or [] if lem.get("verdict") == PROVED for n in names_of(lem)}
    known = {n for lem in lemmas or [] for n in names_of(lem)}
    names = {str(n) for r in blocked for n in r.get("rests_on") or []}
    out: List[str] = []
    done = sorted(names & filled)
    if done:
        lines = [r["line"] for r in blocked if set(map(str, r.get("rests_on") or [])) & filled]
        out.append(f"A proof was found for line(s) {_lines(lines)}, but it rests on {', '.join(done)}: "
                   f"this job proved {', '.join(done)} in patched_text, but each row is checked "
                   "against the submitted text, where its sorry still stands, so the proof was not "
                   f"used. To use it, write patched_text to the file, then {again}")
    unknown = sorted(names - known)  # a local `have`, a locale's name, or no lemma verdicts (FILL9-3)
    if unknown:
        lines = [r["line"] for r in blocked if set(map(str, r.get("rests_on") or [])) & set(unknown)]
        out.append(f"A proof was found for line(s) {_lines(lines)}, but it rests on {', '.join(unknown)}, which "
                   "held sorry in the submitted text (each row is checked against it), so it was not "
                   "used. If this job proved them (their rows here, and patched_text), write "
                   f"patched_text to the file, then {again} Otherwise prove or fix them first (a false "
                   "lemma makes anything provable).")
    still = sorted(names & known - filled)
    lines = [r["line"] for r in blocked if not r.get("rests_on")
             or set(map(str, r.get("rests_on") or [])) & (known - filled)]
    if lines:
        what = (f"{', '.join(still)}, which still contain(s) sorry" if still
                else "a sorry that Isabelle's record cannot name (see each row's reason)")
        out.append(f"A proof was found for line(s) {_lines(lines)}, but it rests on "
                   f"{what}, so it was not used (no lemma is proved from a sorry lemma). Prove those "
                   f"first, or fix them (a false lemma makes anything provable), then {again}")
    return out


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


def _budget_line(body: Dict[str, Any], rows: List[Dict[str, Any]], lines: List[int]) -> str:
    """The job's ``max_total_s`` cut work on ``lines`` (``cut_by``, C3): rows never tried, and
    tried rows whose split leaf or isar retry it cut. "Call again", not "by hand"; but after a
    memory error no new job is advised (owner M3, Q5; re-audit MCP7-3): a ``parallel`` job's
    helper step can pass the budget while the job's own step dies of memory."""
    cut = [r for r in rows if r["line"] in lines]
    never = [r["line"] for r in cut if untried(r)]
    part = [r["line"] for r in cut if not untried(r)]
    what = " and before ".join(
        ([f"line(s) {never} were tried"] if never else [])
        + ([f"part of the work on line(s) {part} was tried (a split leaf or the isar retry)"]
           if part else []))
    why = str(cut[0].get("reason") or BUDGET) if cut else BUDGET
    if memory_end(body):
        return (f"The job's max_total_s ran out before {what} ({why}), and a memory error ended "
                "the job: whether a new fill job would help is unknown after a memory error: "
                "decide from the memory facts (isabelle_memory_status()) whether and when to "
                "start one; nothing repeats it for you.")
    return (f"The job's max_total_s ran out before {what} ({why}): call isabelle_fill_sorries "
            "again later (a parked job waits for the server's memory tier to drop) or with a "
            "larger max_total_s.")


def shape(body: Dict[str, Any], continuing: bool) -> Dict[str, Any]:
    """The tool result of §3.3 from a §3.2 status body, with the advice."""
    out: Dict[str, Any] = {k: body.get(k) for k in _RESULT_KEYS}
    out.update({k: v for k, v in body.items() if k not in out and k not in HIDDEN})
    out["continuing"] = continuing
    rows = out["results"] = _rows(body.get("results") or [])
    stated = rows_stated(rows)  # C3: a server older than the per-row fields gets neutral lines
    final = body.get("final_check") or {}
    dropped = [r["line"] for r in rows if rejected(r)]  # the final load rejected them
    blocked = [r["line"] for r in rows if r.get("outcome") == RESTS_ON_SORRY
               and r["line"] not in dropped]
    unsolved = [r["line"] for r in rows if r.get("outcome") not in (PROVED, "false")
                or not r.get("method") or rejected(r)]
    # work max_total_s cut (an untried row, leaf or isar retry) is "call again", not "by hand"
    budget = [r["line"] for r in rows if r["line"] in unsolved and r.get("cut_by") == BUDGET]
    # rows the server stopped before trying are neither "by hand" nor "call again" (M3)
    stopped = [ln for ln in _stopped(body, rows) if ln not in budget]
    rest = [line for line in unsolved if line not in budget and line not in stopped
            and line not in blocked  # those need their sorry lemmas proved first (FILL2-10)
            and line not in dropped]  # the rejected line says "by hand" for them
    never = {r["line"] for r in rows if untried(r)}
    by_hand = [ln for ln in rest if ln not in never] if stated else []  # tried and not proved
    cancelled = [ln for ln in rest if ln in never] if body.get("status") == "cancelled" else []
    neutral = [] if stated else rest  # an older server: whether a row was tried is not stated
    false_rows = [r for r in rows if r.get("outcome") == "false"]
    advice: List[str] = []
    advice += _sorry_advice(rows, body.get("lemmas"), _again(body))
    if dropped:
        advice.append(REJECTED_LINE.format(lines=dropped))
    lemma_lines, worded_memory = _lemma_advice(body, final) if not continuing else ([], False)
    advice += lemma_lines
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
    elif out["n"] and by_hand:  # after a memory error no new job is advised (M3; MCP7-3)
        advice.append(
            f"No sorry was closed (line(s) {by_hand}); prove them by hand, or "
            "state intermediate `have` steps"
            + ("." if memory_end(body) else " and call isabelle_fill_sorries again.")
        )
    elif out["n"]:
        pass  # blocked rows, rows cut or never tried: the lines around this say so
    elif body.get("load_success") is False and body.get("retry") == "larger_timeout":
        state = STATE_TEXT.get(str(body.get("state")))
        advice.append(LOAD_TIMED_OUT.format(budget=Config.LOAD_TIMEOUT,
                                            state=f"{state} " if state else ""))
        if body.get("memory_state") == "critical":
            advice.append(LOAD_TIMED_OUT_CRITICAL)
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
        advice.append(_budget_line(body, rows, budget))
    if stopped and not continuing:
        advice.append(_stopped_advice(body, rows, stopped))
    if memory_end(body) and not continuing and not (worded_memory or stopped or budget):
        advice.append(MEMORY_STOP_LINE)  # no line above said it
    scope = JOB_SCOPE_TEXT.get(str(body.get("memory_scope")))
    if memory_end(body) and not continuing and scope:  # which memory ran out, as the job's own
        advice.append(scope.format(memory_status=MEMORY_STATUS, **_ran_out(body)))
    split_end = body.get("split_end") if isinstance(body.get("split_end"), dict) else {}
    if split_end.get("memory_state") == "critical":  # a split reload that timed out at critical
        advice.append(LOAD_TIMED_OUT_CRITICAL)
    if body.get("error") and not is_stopping(body):  # a stopping job's error is its stop's why
        advice.append(f"The job ended with an error: {body['error']}.")
    out["advice"] = advice
    return out
