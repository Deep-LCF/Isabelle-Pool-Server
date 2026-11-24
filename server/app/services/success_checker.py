"""Success evaluation helpers with explicit warning separation (server-side
classifier for small-step / bigstep results; formerly server_gym/, moved into
the server package 2026-09-27 so the server has no dependency outside itself).
"""
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from server.app.core.config import Memory
from server.repl.src.python.repl_backend_gateway import ReplResult

# --- sledgehammer outcome (one classifier for both routes and the fill job) -------

SH_PROVED = "proved"
SH_NONE = "none"
SH_TIMEOUT = "timeout"
SH_ERROR = "error"
SH_NOT_RUN = "not_run"  # no open goal: sledgehammer did not run (caller-reporting G3)
SH_RESTS_ON_SORRY = "rests_on_sorry"  # every proof found rests on a sorry (FILL2-10, ii = (a))

# "Try this: by (metis foo) (12 ms)" / "(0.4 ms)" / "(1.2 s)": the trailing timing
# is not part of the method text that gets pasted into a proof.
_TRY_THIS_RE = re.compile(r"Try this:\s*(.+?)\s*(?:\(\s*[\d.]+\s*(?:ms|s)\s*\))?\s*$")


_SH_FIELDS = ("outcome=", "method=", "preplay=", "reason=")
#: REPL.ML's checked suggestions (FILL2-10): "<key>=<lemmas or reason>\t<method>", one per proof
_SH_RESTING = ("rests_on_sorry=", "unchecked=")
#: REPL.ML's note on an OFFERED suggestion (fifth fix round A2, owner Q8-3 (i)):
#: "may_rest_on=<assumption>\t<via>\t<method>", one per assumption it may rest on
_SH_MAY = "may_rest_on="
#: what an assumption with no fact name is called (REPL.ML's ``culprit_name``)
UNNAMED_ASSUMPTION = "an assumption with no name"


def may_reason(links: List[Tuple[str, str]]) -> str:
    """The reason that names what a used proof may rest on (owner, 2026-11-24, Q8-3 (i), the
    first priority): each ``(assumption, via)`` reaches the proof only through ``via``, a theorem
    Isabelle proved in parallel, whose theorem lists every assumption of its block, so whether
    the proof uses it is unknown."""
    return "unknown: " + "; ".join(
        f"Isabelle proved {via} in parallel, so its theorem lists every assumption of its block, "
        f"including {name}" for name, via in links)


def sledgehammer_may_rest_on(lines: Optional[List[str]]) -> List[Dict[str, Any]]:
    """The offered suggestions that may rest on sorry: ``[{method, names, reason}]``, one per
    method, ``names`` the assumptions (an ``obtain``/``consider`` fact, a case premise of a rule
    resting on sorry) that reach it only through a theorem Isabelle proved in parallel. The
    method stays in ``suggestions``/``results`` and counts as found."""
    by_method: Dict[str, List[Tuple[str, str]]] = {}
    for line in lines or []:
        text = str(line).strip()
        if not text.startswith(_SH_MAY):
            continue
        name, _, rest = text[len(_SH_MAY):].partition("\t")
        via, _, method = rest.partition("\t")
        by_method.setdefault(method.strip(), []).append((name.strip() or UNNAMED_ASSUMPTION, via.strip()))
    return [{"method": method, "names": [n for n, _ in links], "reason": may_reason(links)}
            for method, links in by_method.items()]


def sledgehammer_fields(lines: Optional[List[str]]) -> Tuple[List[str], Dict[str, str]]:
    """Split a sledgehammer answer into the printed lines (what clients see) and the
    structured ``key=value`` lines REPL.ML appends (REPL-29): outcome, method, preplay. The
    checked suggestions' lines are neither (``sledgehammer_resting``), and the printed
    ``Try this:`` line of a proof that rests on sorry, or could not be checked, is not shown
    either: it stays only in ``rests_on_sorry`` (owner Q3, second fix round A5; SORRY3-6).
    Nor is a status line of a prover that is that proof's method (R-1, fourth fix round A6):
    Isabelle2026 runs try0's methods as provers (sledgehammer.ML:409-418), and "simp found a
    proof..." or "simp: Duplicate proof" (:563-565, :587-592) names the method; an ATP's line
    names only the prover and stays. A ``may_rest_on=`` note is structured too
    (``sledgehammer_may_rest_on``); its method's lines stay shown (fifth fix round A2)."""
    resting = [r["method"] for r in sledgehammer_resting(lines) if r["method"]]
    methods = {name for name in map(_method_name, resting) if name}
    shown: List[str] = []
    fields: Dict[str, str] = {}
    for line in lines or []:
        text = str(line).strip()
        if (text.startswith(_SH_RESTING) or text.startswith(_SH_MAY)
                or any(_tries(text, m) for m in resting) or _status_of(text, methods)):
            continue
        key = next((k for k in _SH_FIELDS if text.startswith(k)), None)
        if key is None:
            shown.append(line)
        else:
            fields.setdefault(key[:-1], text[len(key):].strip())
    return shown, fields


#: the first method a one-line suggestion applies: after its ``by`` or ``apply`` (``using f
#: prefer 2 apply simp`` → ``simp``, ``by (metis f)`` → ``metis``)
_METHOD_RE = re.compile(r"(?:^|\s)(?:by|apply)\s+\(?\s*([^\s()]+)")


def _method_name(suggestion: str) -> Optional[str]:
    found = _METHOD_RE.search(suggestion)
    return found.group(1) if found else None


def _status_of(line: str, provers: Set[str]) -> bool:
    """Sledgehammer's status line of one of ``provers`` ("<p> found a proof...", "<p>: Duplicate
    proof"); never a ``Try this:`` line, which is judged by its own suggestion."""
    return "Try this:" not in line and any(line.startswith((f"{p} found ", f"{p}: ")) for p in provers)


def _tries(line: str, method: str) -> bool:
    """A printed ``Try this:`` line of exactly ``method`` (a timing or preplay suffix in
    parentheses may follow)."""
    if "Try this:" not in line:
        return False
    after = line.split("Try this:", 1)[1].strip()
    return after == method or after.startswith(method + " (")


#: REPL.ML's names of an assumption a proof uses whose block (or rule) rests on sorry (A2)
_ASSUMPTION = ("assumption ", "an assumption with no name")


def sledgehammer_resting(lines: Optional[List[str]]) -> List[Dict[str, Any]]:
    """The proofs sledgehammer found that are no success (FILL2-10, owner ii = (a)): each
    ``{method, lemmas, assumptions, reason}``; ``lemmas`` names the lemmas still containing
    sorry it rests on, ``assumptions`` the assumptions it uses whose block rests on sorry (an
    ``obtain … sorry`` or ``consider … sorry`` fact: third fix round A2, SORRY4-2), ``reason``
    says why one could not be checked (then both lists are empty)."""
    out: List[Dict[str, Any]] = []
    for line in lines or []:
        text = str(line).strip()
        if not text.startswith(_SH_RESTING):
            continue
        key, _, rest = text.partition("=")
        what, _, method = rest.partition("\t")
        if key == "rests_on_sorry":
            names = [n.strip() for n in what.split(",") if n.strip()]
            out.append({"method": method.strip(),
                        "lemmas": [n for n in names if not n.startswith(_ASSUMPTION)],
                        "assumptions": [n.removeprefix("assumption ") for n in names
                                        if n.startswith(_ASSUMPTION)],
                        "reason": None})
        else:
            out.append({"method": method.strip(), "lemmas": [], "assumptions": [],
                        "reason": f"it could not be checked for sorry ({what.strip()})"})
    return out


def rests(row: Dict[str, Any]) -> bool:
    """A found proof that rests on sorry (a lemma or an assumption), as opposed to one that
    could not be checked."""
    return bool(row.get("lemmas") or row.get("assumptions"))


def classify_sledgehammer(
    lines: Optional[List[str]], error: Optional[str] = None
) -> Tuple[str, Optional[str]]:
    """``(outcome, method)`` of the lines a sledgehammer run printed.

    ``proved`` with the first ``Try this:`` method text (timing suffix cut);
    else ``none`` when sledgehammer said "No proof found"; else ``timeout`` when
    only "Timed out" remains; ``error`` for a line starting with "error=" or an
    empty answer that carried an error. An empty list is ``none``.
    Note: a false goal prints BOTH "No proof found" and "Timed out" — that is
    ``none`` (sledgehammer's own verdict), not ``timeout``.
    The interactive query checks each proof it found (FILL2-10, owner ii = (a)): ``proved``
    names the first that rests on no sorry; when none does, ``rests_on_sorry`` (some rest on
    a lemma still containing sorry) or ``error`` (none could be checked), and no method.
    """
    shown, fields = sledgehammer_fields(lines)
    resting = sledgehammer_resting(lines)
    rows = [str(l).strip() for l in shown if str(l).strip()]
    outcome = fields.get("outcome")
    if resting and not fields.get("method"):  # every proof found is no success (FILL2-10)
        return (SH_RESTS_ON_SORRY if any(rests(r) for r in resting) else SH_ERROR), None
    if outcome is not None:  # Sledgehammer's own verdict (REPL-29); the text is a fallback
        if outcome == "some":
            method = fields.get("method")
            if not method:
                found = next((m for m in map(_TRY_THIS_RE.search, rows) if m), None)
                method = found.group(1).strip() if found else None
            # Sledgehammer says `some` whatever its preplay found (sledgehammer.ML:277): a
            # one-liner that failed to reconstruct has no method to paste, so it is no proof
            # here, and the fill job's Isar retry gets its turn (REPL-37)
            return (SH_PROVED, method) if method else (SH_NONE, None)
        if outcome == "timeout":
            return SH_TIMEOUT, None
        if outcome == SH_NOT_RUN:
            return SH_NOT_RUN, None
        if outcome == "resources_out":
            return SH_ERROR, None
        return SH_NONE, None  # "none", "unknown"
    if error and not rows:
        # a backend-level error (plan review d1fc90e S2): the overlay budget
        # expiring is a timeout, anything else an error
        return (SH_TIMEOUT if "timed out" in error.lower() else SH_ERROR), None
    for row in rows:
        m = _TRY_THIS_RE.search(row)
        if m:
            return SH_PROVED, m.group(1).strip()
    lowered = [r.lower() for r in rows]
    if any(r.startswith("error=") for r in rows):
        return SH_ERROR, None
    if any("no proof found" in r for r in lowered):
        return SH_NONE, None
    if any("timed out" in r or "timeout" in r for r in lowered):
        return SH_TIMEOUT, None
    return SH_NONE, None


def resting_error(resting: List[Dict[str, Any]]) -> str:
    """Why no proof found is a success (FILL2-10): the lemmas still containing sorry, the
    assumptions whose block rests on sorry, and apart from them the proofs whose check could
    not run (third fix round A2, SORRY4-2)."""
    lemmas = sorted({n for r in resting for n in r["lemmas"]})
    assumptions = sorted({n for r in resting for n in r.get("assumptions") or []})
    unchecked = [r for r in resting if not rests(r)]
    parts = []
    if lemmas:
        parts.append(f"rests on {', '.join(lemmas)}, which still contains sorry")
    if assumptions:
        parts.append(f"uses the assumption {', '.join(assumptions)}, whose proof block rests on "
                     "sorry (an obtain or consider … sorry, or a rule that does)")
    says = []
    if parts:
        says.append(f"{'every' if not unchecked else 'a'} proof found " + " and ".join(parts)
                    + " (see rests_on_sorry): prove that first, or use the proof as a step (it "
                    "reports used_sorry)")
    if unchecked:
        says.append(f"{len(unchecked)} proof(s) found could not be checked for sorry, so none is "
                    "offered: " + "; ".join(str(r["reason"]) for r in unchecked))
    return "; ".join(says)


def resting_retry(resting: List[Dict[str, Any]]) -> str:
    """The ``retry`` of an answer whose proofs are all in ``rests_on_sorry``: ``change_input``
    when each rests on sorry (the same call meets the same lemmas); ``unknown`` when a check
    could not run (the server cannot tell whether a retry helps; never ``safe``: the same call
    may meet the same refusal; A2)."""
    return "unknown" if any(not rests(r) for r in resting) else "change_input"


ERROR_KIND_MEMORY = "memory"
ERROR_KIND_PROVER_DIED = "prover_died"


#: A message's marker in a console or build log, and an optional position prefix before its text
#: (``Foo.thy:3:5:`` or ``(line 3 of "Foo.thy")``).
_MARKER = re.compile(r"^(?:\*\*\*|###) ?")
_POSITION = re.compile(r'^(?:[\w./~-]+:\d+(?::\d+)?:\s*|\(line \d+ of "[^"]*"\):?\s*)')


def message_head(line: str) -> Optional[str]:
    """The text of ``line`` as the start of a message, or None when the line continues a message:
    after an optional log marker (``*** ``), a line that begins with white space is a printed
    goal, term or other continuation, never a message's head. An optional position prefix is
    dropped."""
    rest = _MARKER.sub("", line, count=1)
    if not rest or rest[0].isspace():
        return None
    return _POSITION.sub("", rest, count=1)


def is_memory_head(head: str, memory_state: str = "unknown") -> bool:
    """A message head that the ML runtime prints when it runs out of memory: it begins with one
    of ``Memory.ERROR_PATTERNS`` exactly as Poly/ML or Isabelle prints it (case-sensitive), or
    it is ``Interrupt`` as the whole message while the server is at ``critical``."""
    if any(head.startswith(p) for p in Memory.ERROR_PATTERNS):
        return True
    return memory_state == "critical" and head.strip() == "Interrupt"


def classify_error_kind(
    error_text: Optional[str], *, memory_state: str = "unknown", timed_out: bool = False
) -> Optional[str]:
    """Label an error message as ``"memory"`` when the ML runtime ran out of memory.

    The matching rule (round 2 fixes A1, re-audit H1): only the message's own head counts, its
    first line after an optional log marker and position prefix (``message_head``), and only
    when it begins with one of the configured patterns as Poly/ML or Isabelle prints them
    (``Memory.ERROR_PATTERNS``, case-sensitive), or is ``Interrupt`` as the whole message while
    the server is at ``critical``. A pattern inside a printed goal or term (Isabelle prints the
    goal after a failed proof, indented, on the following lines), or a word such as
    ``interrupt_handler``, never counts: a client's text cannot make its failure a memory error
    this way. A result that already timed out keeps its own classification (a JVM wall-budget
    expiry, Bug 15, also ends in an interrupted, rolled-back command). Returns None for
    anything else (plain proof errors).
    """
    if not error_text or timed_out:
        return None
    first = next((ln for ln in error_text.splitlines() if ln.strip()), "")
    head = message_head(first)
    if head is not None and is_memory_head(head, memory_state):
        return ERROR_KIND_MEMORY
    return None


def get_raw_error_output(result: ReplResult) -> str:
    """Return raw stderr-like output without filtering."""
    try:
        separated = result.separated_output()
        value = separated.error()
        return "" if value is None else value.strip()
    except Exception:
        return ""


def get_raw_output(result: ReplResult) -> str:
    """Return raw stdout-like output."""
    try:
        separated = result.separated_output()
        value = separated.output()
        return "" if value is None else value.strip()
    except Exception:
        return ""


def _normalized_prefix(line: str) -> str:
    stripped = line.strip()
    while stripped.startswith("*"):
        stripped = stripped[1:].lstrip()
    return stripped.lower()


def _is_warning_line(line: str) -> bool:
    prefix = _normalized_prefix(line)
    if prefix == "" or prefix.startswith("###"):
        return True
    warning_prefixes = (
        "warning:",
        "warning -",
        "warning —",
        "ml warning",
        "note:",
        "introduced fixed type variable(s):",
    )
    return any(prefix.startswith(p) for p in warning_prefixes)


def split_error_and_warning_output(result: ReplResult) -> Tuple[str, str]:
    """
    Split stderr-like output into:
      (error_text, warning_text)

    Success checking only consults the error half.
    """
    raw = get_raw_error_output(result)
    if not raw:
        return "", ""

    lines = raw.splitlines()
    significant = [ln for ln in lines if ln.strip() and not ln.strip().startswith("###")]
    if not significant:
        return "", ""

    # If the first significant line is warning-like, treat the whole diagnostic
    # block as a warning. This covers messages like:
    #   *** Introduced fixed type variable(s): ...
    first_prefix = _normalized_prefix(significant[0])
    if (
        first_prefix.startswith("warning:")
        or first_prefix.startswith("warning -")
        or first_prefix.startswith("warning —")
        or first_prefix.startswith("ml warning")
        or first_prefix.startswith("note:")
        or first_prefix.startswith("introduced fixed type variable(s):")
    ):
        return "", raw.strip()

    warning_lines = []
    error_lines = []
    for line in lines:
        if _is_warning_line(line):
            warning_lines.append(line)
        else:
            error_lines.append(line)

    return "\n".join(error_lines).strip(), "\n".join(warning_lines).strip()


def result_messages(result: Optional[ReplResult]) -> List[Dict[str, str]]:
    """The call's errors and warnings with their severity (REPL-25, D9):
    ``[{"sev": "error" | "warning", "text": ...}]``; [] for no result."""
    if result is None:
        return []
    try:
        msgs = json.loads(str(result.messages_json()))
    except Exception:  # pylint: disable=broad-exception-caught
        raw = get_raw_error_output(result)  # a result without severities: errors only
        return [{"sev": "error", "text": raw}] if raw else []
    return [m for m in msgs if isinstance(m, dict)]


def result_statuses(result: Optional[ReplResult]) -> List[str]:
    """The PIDE status of each of the call's own commands ([] when unknown)."""
    if result is None:
        return []
    try:
        return [str(s) for s in json.loads(str(result.statuses_json()))]
    except Exception:  # pylint: disable=broad-exception-caught
        return []


def has_error_output(result: Optional[ReplResult]) -> bool:
    """A step fails on an error-severity message among its own commands, or an own
    command whose PIDE status is ``failed`` (D9 with I-4 (d)); warnings never fail it.
    The text heuristics (``split_error_and_warning_output``) are off this path."""
    return (any(m.get("sev") == "error" for m in result_messages(result))
            or "failed" in result_statuses(result))


def is_syntax_successful(result: Optional[ReplResult]) -> bool:
    """Check if syntax execution is successful (no error, no failed own command). No result
    (the JVM returned null) is not a success: nothing vouches for the step (round 3, U13)."""
    return result is not None and not has_error_output(result)


def is_proof_progress(before_subgoals: List[str], after_subgoals: List[str]) -> bool:
    """Check if there is real proof progress."""
    if len(after_subgoals) < len(before_subgoals):
        return True

    if len(after_subgoals) == len(before_subgoals):
        return after_subgoals != before_subgoals

    if len(after_subgoals) > len(before_subgoals):
        return len(before_subgoals) > 0

    return False


def get_error_message(result: Optional[ReplResult]) -> str:
    """The step's error messages (severity error), or a note when an own command failed
    with no error message (D9 with I-4 (d))."""
    errors = [m.get("text", "") for m in result_messages(result) if m.get("sev") == "error"]
    if errors:
        return "\n".join(errors).strip()
    if "failed" in result_statuses(result):
        return "a command of this step failed (PIDE status failed) without an error message"
    return ""


def get_warning_message(result: Optional[ReplResult]) -> str:
    """The step's warning messages (severity warning)."""
    return "\n".join(m.get("text", "") for m in result_messages(result)
                     if m.get("sev") == "warning").strip()


def get_output_message(result: ReplResult) -> str:
    """Get output message from ReplResult."""
    try:
        separated = result.separated_output()
        value = separated.output()
        return "" if value is None else value.strip()
    except Exception:
        return ""


def step_flags(result: object) -> Dict[str, bool]:
    """What a step left, as the backend says (``Repl_Result``): its text is in the node, it
    was inserted at all, its budget expired. False for a result without them (test fakes)."""
    return {k: bool(getattr(result, k, lambda: False)()) for k in ("in_node", "inserted", "timed_out")}
