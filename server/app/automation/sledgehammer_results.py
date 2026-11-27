"""Sledgehammer's answers, classified: one classifier for the routes and the fill job (the
``outcome`` and ``method`` of a run, the proofs that rest on sorry or could not be checked)."""
import re
from typing import Any, Dict, List, Optional, Set, Tuple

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
#: the checked suggestions (IPS_Sorry_Check.checked_outcome_lines; design A, CONTRACT §4):
#: "rests_on_sorry=<names>\t<method>" (its own theorem holds `skip_proof`; the names the walk
#: gives, comma-separated, possibly none) or "unchecked=<Isabelle's line>\t<method>" (it did not
#: close its subgoal, or its reading raised)
_SH_RESTING = ("rests_on_sorry=", "unchecked=")


def sledgehammer_fields(lines: Optional[List[str]]) -> Tuple[List[str], Dict[str, str]]:
    """Split a sledgehammer answer into the printed lines (what clients see) and the
    structured ``key=value`` lines the ML side appends (IPS_Text.outcome_lines; REPL-29):
    outcome, method, preplay. The checked suggestions' lines are neither
    (``sledgehammer_resting``), and the printed
    ``Try this:`` line of a proof that rests on sorry, or could not be checked, is not shown
    either: it stays only in ``rests_on_sorry`` (owner Q3, second fix round A5; SORRY3-6).
    Nor is a status line of a prover that is that proof's method (R-1, fourth fix round A6):
    Isabelle2026 runs try0's methods as provers (sledgehammer.ML:409-418), and "simp found a
    proof..." or "simp: Duplicate proof" (:563-565, :587-592) names the method; an ATP's line
    names only the prover and stays."""
    resting = [r["method"] for r in sledgehammer_resting(lines) if r["method"]]
    methods = {name for name in map(_method_name, resting) if name}
    shown: List[str] = []
    fields: Dict[str, str] = {}
    for line in lines or []:
        text = str(line).strip()
        if (text.startswith(_SH_RESTING) or any(_tries(text, m) for m in resting)
                or _status_of(text, methods)):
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


def sledgehammer_resting(lines: Optional[List[str]]) -> List[Dict[str, Any]]:
    """The proofs sledgehammer found that are not offered (design A, CONTRACT §4): each
    ``{method, lemmas, reason}``. A proof whose own closed theorem holds ``skip_proof`` (a sorry)
    has ``reason`` null and ``lemmas`` the sorried theorems the walk names (possibly none: a sorry
    the walk cannot name); a proof that could not be checked (it did not close its subgoal, or its
    reading raised: a fact it uses whose own proof failed) has ``lemmas`` [] and a ``reason``."""
    out: List[Dict[str, Any]] = []
    for line in lines or []:
        text = str(line).strip()
        if not text.startswith(_SH_RESTING):
            continue
        key, _, rest = text.partition("=")
        what, _, method = rest.partition("\t")
        if key == "rests_on_sorry":
            out.append({"method": method.strip(),
                        "lemmas": [n.strip() for n in what.split(",") if n.strip()],
                        "reason": None})
        else:
            out.append({"method": method.strip(), "lemmas": [],
                        "reason": f"it could not be checked for sorry ({what.strip()})"})
    return out


def rests(row: Dict[str, Any]) -> bool:
    """A found proof that rests on sorry, as opposed to one that could not be checked."""
    return row.get("reason") is None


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
    """Why no proof found is a success (design A): the sorried theorems the proofs found rest on,
    and apart from them the proofs whose check could not run (third fix round A2, SORRY4-2)."""
    resting_rows = [r for r in resting if rests(r)]
    lemmas = sorted({n for r in resting_rows for n in r["lemmas"]})
    unchecked = [r for r in resting if not rests(r)]
    says = []
    if resting_rows:
        what = (f"rests on {', '.join(lemmas)}, which still contains sorry" if lemmas
                else "rests on a sorry that the walk of its theorem cannot name")
        says.append(f"{'every' if not unchecked else 'a'} proof found {what} (see rests_on_sorry): "
                    "prove that first, or use the proof as a step (it reports used_sorry)")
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
