"""Interactive sledgehammer answers as the agent sees them (owner Q3, round 2 fixes 2, A5;
replacement round A5, design (A)).

The server checks each proof sledgehammer found by Isabelle's record of the proof's own closed
theorem (CONTRACT §4). A proof whose theorem rests on a theorem still containing ``sorry``, or
that could not be checked (it uses a fact whose own proof failed, or its replay did not close its
subgoal), is no proof: the server
lists it only in ``rests_on_sorry`` (``{method, lemmas, reason}``), never in ``suggestions``,
``raw_output`` or ``results`` (the printed "Try this" list the prompts quote). The MCP offers
none of them as a proof: it drops their lines from those lists too (a server before round 2's A5
still printed them) and says what the ``rests_on_sorry`` list is. Used by both MCP servers'
sledgehammer tools.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

# "cvc5: Try this: by (metis foo) (12 ms)": the method text, its timing cut (as the server's
# success_checker reads it)
_TRY_THIS = re.compile(r"Try this:\s*(.+?)\s*(?:\(\s*[\d.]+\s*(?:ms|s)\s*\))?\s*$")
RESTING_ADVICE = (
    "rests_on_sorry lists proofs that sledgehammer found but that are NOT proofs: in Isabelle's "
    "record each one's own theorem rests on a theorem that still contains sorry (its `lemmas`), "
    "or it could not be checked (its `reason` says why: a fact it uses whose own proof failed, "
    "or a replay that did not close its subgoal). Never paste one: a false lemma makes anything "
    "provable. Prove or fix those lemmas, or that failed proof, first, then call sledgehammer "
    "again; a replay that did not finish proves nothing either way.")
PRINTED_LISTS = ("suggestions", "results")


def _resting_methods(body: Dict[str, Any]) -> List[str]:
    rows = body.get("rests_on_sorry")
    if not isinstance(rows, list):
        return []
    return [str(r["method"]).strip() for r in rows
            if isinstance(r, dict) and str(r.get("method") or "").strip()]


def _offers(line: Any, methods: List[str]) -> bool:
    """The printed line offers one of the resting proofs: its "Try this:" method (else the
    whole line) is one of them, exactly."""
    text = str(line).strip()
    found = _TRY_THIS.search(text)
    return (found.group(1).strip() if found else text) in methods


def sledgehammer_answer(body: Any) -> Any:
    """The tool's answer: no printed list offers a proof from ``rests_on_sorry``, and the
    advice says what that list is. Any other answer passes as it is."""
    if not isinstance(body, dict):
        return body
    methods = _resting_methods(body)
    if not methods and not body.get("rests_on_sorry"):
        return body
    out = dict(body)
    for key in PRINTED_LISTS:
        if isinstance(out.get(key), list):
            out[key] = [line for line in out[key] if not _offers(line, methods)]
    if isinstance(out.get("raw_output"), str):
        out["raw_output"] = "\n".join(line for line in out["raw_output"].splitlines()
                                      if not _offers(line, methods))
    advice = list(out["advice"]) if isinstance(out.get("advice"), list) else []
    out["advice"] = advice + [RESTING_ADVICE]
    return out
