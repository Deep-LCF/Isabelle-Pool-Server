"""Interactive sledgehammer answers as the agent sees them (owner Q3, round 2 fixes 2, A5).

A proof sledgehammer found that rests on a lemma still containing ``sorry``, uses an assumption
whose ``obtain`` or ``consider`` still has ``sorry``, or that could not be checked for that, is
no proof: the server lists it only in ``rests_on_sorry`` (``{method, lemmas, assumptions,
reason}``), never in ``suggestions``, ``raw_output`` or ``results`` (the
printed "Try this" list the prompts quote). The MCP offers none of them as a proof: it drops
their lines from those lists too (a server older than A5 still printed them) and says what the
``rests_on_sorry`` list is. Used by both MCP servers' sledgehammer tools.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

# "cvc5: Try this: by (metis foo) (12 ms)": the method text, its timing cut (as the server's
# success_checker reads it)
_TRY_THIS = re.compile(r"Try this:\s*(.+?)\s*(?:\(\s*[\d.]+\s*(?:ms|s)\s*\))?\s*$")
RESTING_ADVICE = (
    "rests_on_sorry lists proofs that sledgehammer found but that are NOT proofs: each rests on "
    "a lemma that still contains sorry (its `lemmas`), uses an assumption whose `obtain` or "
    "`consider` still has sorry (its `assumptions`), or could not be checked for that (its "
    "`reason`). Never paste one: a false lemma makes anything provable. Prove or fix those "
    "lemmas, and the `obtain` or `consider` steps that give those assumptions, first, then "
    "call sledgehammer again.")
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
    advice = out.get("advice") if isinstance(out.get("advice"), list) else []
    out["advice"] = [*advice, RESTING_ADVICE]
    return out
