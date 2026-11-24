"""Interactive sledgehammer answers as the agent sees them (owner Q3, round 2 fixes 2, A5).

A proof sledgehammer found that rests on a lemma still containing ``sorry``, uses an assumption
whose ``obtain``, ``consider`` or rule still rests on ``sorry`` (``RULE_KINDS``), or that could
not be checked for that, is
no proof: the server lists it only in ``rests_on_sorry`` (``{method, lemmas, assumptions,
reason}``), never in ``suggestions``, ``raw_output`` or ``results`` (the
printed "Try this" list the prompts quote). The MCP offers none of them as a proof: it drops
their lines from those lists too (a server older than A5 still printed them) and says what the
``rests_on_sorry`` list is. Used by both MCP servers' sledgehammer tools.

A proof whose dependency on a sorry fact Isabelle's record cannot show (fifth fix round A2; owner
Q8-3, "accept and say unknown"): the fact reaches it only through the full assumption list of a
theorem Isabelle proved in parallel (``Goal.future_result``, Isabelle2026 ``goal.ML:112-135``).
The server offers it, as Isabelle accepts it, and lists it in ``may_rest_on`` (``{method, names,
reason}``). The MCP keeps it offered and names those facts as unknown: never refused, never
called clean.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

# "cvc5: Try this: by (metis foo) (12 ms)": the method text, its timing cut (as the server's
# success_checker reads it)
_TRY_THIS = re.compile(r"Try this:\s*(.+?)\s*(?:\(\s*[\d.]+\s*(?:ms|s)\s*\))?\s*$")
# The rules whose case premise is an assumption resting on sorry when the rule does (fourth fix
# round A4; the server's error: "an obtain or consider … sorry, or a rule that does"). One text,
# also in both sledgehammer tools' docstrings (fifth fix round MCP6-2).
RULE_KINDS = ("a `cases`/`induct` rule, `proof (rule r)`, `f.induct` after `termination sorry`, "
              "`subgoal premises`")
RESTING_ADVICE = (
    "rests_on_sorry lists proofs that sledgehammer found but that are NOT proofs: each rests on "
    "a lemma that still contains sorry (its `lemmas`), uses an assumption whose `obtain`, "
    "`consider` or rule still rests on sorry (its `assumptions`: a fact of an `obtain … sorry` "
    "or `consider … sorry`, or a case premise of a rule resting on sorry: " + RULE_KINDS + "), "
    "or could not be checked for that (its `reason`). Never paste one: a false lemma makes "
    "anything provable. Prove or fix those lemmas, and the `obtain` or `consider` steps or the "
    "sorry lemma used as the rule that give those assumptions, first, then call sledgehammer "
    "again.")
PRINTED_LISTS = ("suggestions", "results")
MAY_REST_ON = "may_rest_on"
# The sorry facts a proof may rest on, as Isabelle's record cannot tell (A2): the proof stands as
# Isabelle accepts it; the facts' own steps are still open.
MAY_REST_TAIL = (
    "Isabelle proved a fact they use in parallel, so that fact's theorem lists every assumption "
    "of its block, and whether the proof uses {names} cannot be read: unknown. The proof is "
    "accepted as Isabelle accepts it; that does not show it is free of those facts, which rest "
    "on sorry (see each `reason`).")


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


def names_of(entries: Any) -> List[str]:
    """The sorry facts ``may_rest_on`` names, in order, once each: its entries are dicts with
    ``names`` (an interactive answer) or plain names (a fill row)."""
    out: List[str] = []
    for e in entries if isinstance(entries, list) else []:
        for n in ((e.get("names") or []) if isinstance(e, dict) else [e]):
            if str(n) not in out:
                out.append(str(n))
    return out


def may_rest_line(subject: str, names: List[str]) -> str:
    """The one wording of an unknown dependency (A2), for a sledgehammer answer and a fill row."""
    return f"{subject} {MAY_REST_TAIL.format(names=', '.join(names) or 'a sorry fact')}"


def _may_rest(body: Dict[str, Any], refused: List[str]) -> List[Dict[str, Any]]:
    """The answer's ``may_rest_on`` entries whose method is offered (a method the server also
    lists in ``rests_on_sorry`` is not: the refusal wins)."""
    rows = body.get(MAY_REST_ON)
    if not isinstance(rows, list):
        return []
    return [r for r in rows
            if isinstance(r, dict) and str(r.get("method") or "").strip() not in refused]


def sledgehammer_answer(body: Any) -> Any:
    """The tool's answer: no printed list offers a proof from ``rests_on_sorry``, and the
    advice says what that list is; a ``may_rest_on`` proof stays offered and its advice names
    the sorry facts as unknown (A2). Any other answer passes as it is."""
    if not isinstance(body, dict):
        return body
    methods = _resting_methods(body)
    may = _may_rest(body, methods)
    if not methods and not body.get("rests_on_sorry") and not may:
        return body
    out = dict(body)
    advice = list(out["advice"]) if isinstance(out.get("advice"), list) else []
    if methods or body.get("rests_on_sorry"):
        for key in PRINTED_LISTS:
            if isinstance(out.get(key), list):
                out[key] = [line for line in out[key] if not _offers(line, methods)]
        if isinstance(out.get("raw_output"), str):
            out["raw_output"] = "\n".join(line for line in out["raw_output"].splitlines()
                                          if not _offers(line, methods))
        advice.append(RESTING_ADVICE)
    if may:
        offered = ", ".join(sorted({str(r.get("method") or "").strip() for r in may} - {""}))
        advice.append(may_rest_line(
            f"may_rest_on: the offered proof(s) {offered or 'it lists'} may rest on a sorry fact "
            "(an `obtain`, `consider` or rule step that still has sorry).", names_of(may)))
    out["advice"] = advice
    return out
