"""Small-step strict mode and the oracle walk (U16, SRV-33; owner 2026-11-16, O9, O10, O13).

Every route that puts submitted text into a session goes through here: ``POST …/commands``
and ``verify_chunk`` (``guarded``), ``PUT …/document`` and the ``fill_sorries`` input
(``check_document``). ``/diagnostic`` keeps its allowlist.

- **Before a step**, one overlay query on the document's last command (REPL.ML
  ``strict_before``, built on ``IPS_Strict.ML``, which every session loads with its wrapper
  theory): in the strict mode the door findings of the text, i.e. U14's cheat words and
  unnamed top-level goals found by Isabelle's lexer with the theory's keywords (owner,
  2026-11-16: "Isabelle lexer"); in both modes the theory's own fact names, and whether the
  text states an unnamed goal or has a ``sorry``. A finding answers 422 and nothing runs.
  When there is no command yet (the step begins the theory), the check runs after the step on
  its own command, and a finding rolls the step back.
- **After it**, one on the step's last command (``strict_after``): the facts the step added
  that rest on an oracle, quickcheck's generator equations excluded (as in U14).
- **The verdict.** A fact resting on ``skip_proof`` alone (a visible ``sorry`` or
  ``\\<proof>``, in this step or an earlier one) sets ``used_sorry`` (O9: a flagged
  placeholder), in both modes (O10). In the strict mode a fact resting on any other oracle
  fails the step, which is rolled back (``error_kind: "oracle"``). The permissive mode
  refuses nothing; a step whose goal is unnamed adds no fact to walk, so its ``used_sorry``
  says whether the theory already holds a fact resting on ``sorry`` (O13).
- A document is checked after its load (its imports' keywords exist only then): a door
  finding resets the session's document and answers 422; an oracle fails the load.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from server.app.core.config import Server
from server.app.core.logging import get_logger
from server.app.errors import StrictRefused
from server.app.services.backend_waits import (
    ERROR_KIND_PROBE_FAILED,
    probe_budget_ms,
    probe_wait_s,
    reraise_poisoned,
    reset_wait_s,
)

logger = get_logger(__name__)

ERROR_KIND_ORACLE = "oracle"
SORRY_ORACLE = "skip_proof"


def strict() -> bool:
    """The strict mode (``ISABELLE_ALLOW_ML_COMMANDS=false``), read per call."""
    return not Server.ALLOW_ML_COMMANDS


@dataclass
class Before:
    """What ``strict_before`` saw on the command before the step."""
    host: bool = False
    findings: List[str] = field(default_factory=list)
    unnamed: bool = False
    sorry: bool = False
    facts: List[str] = field(default_factory=list)


@dataclass
class Verdict:
    """The walk's report on one step, chunk or document."""
    used_sorry: bool = False
    oracles: Optional[List[Dict[str, Any]]] = field(default_factory=list)  # None: no walk
    failing: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None  # set when the step fails here
    error_kind: Optional[str] = None


def _call(sess: Any, fn: Callable[[], Any]) -> str:
    return str(sess._call_backend(fn, timeout=probe_wait_s()) or "")  # pylint: disable=protected-access


def _rows(raw: str) -> List[Tuple[str, str]]:
    return [(tag, rest) for tag, _, rest in (line.partition("\t") for line in raw.split("\n")) if tag]


def before(sess: Any, text: str) -> Before:
    """The pre-step query; a query that fails is treated as no host (the door then runs after)."""
    try:
        raw = _call(sess, lambda: sess.backend.raw.strict_before(text, strict(), probe_budget_ms()))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        logger.warning("strict_before failed (%s); checking after the step", exc)
        return Before()
    if not raw:
        return Before()
    b = Before(host=True)
    for tag, rest in _rows(raw):
        if tag == "finding":
            b.findings.append(rest)
        elif tag == "unnamed":
            b.unnamed = rest == "1"
        elif tag == "sorry":
            b.sorry = rest == "1"
        elif tag == "fact":
            b.facts.append(rest)
    return b


def _short(name: str) -> str:
    return name.split(".", 1)[1] if "." in name else name  # the theory's qualifier dropped


def after(sess: Any, b: Before, text: str) -> Tuple[List[str], List[Dict[str, Any]], Optional[bool]]:
    """The post-step query: (door findings, oracle rows, theory rests on sorry or None).
    Raises when the query fails; the caller decides what that means."""
    want_sorry = (not strict()) and b.unnamed
    door = text if strict() and not b.host else ""
    raw = _call(sess, lambda: sess.backend.raw.strict_after(
        strict(), want_sorry, door, "\n".join(b.facts), probe_budget_ms()))
    findings: List[str] = []
    rows: List[Dict[str, Any]] = []
    theory_sorry: Optional[bool] = None
    for tag, rest in _rows(raw):
        if tag == "finding":
            findings.append(rest)
        elif tag == "oracle":
            name, _, oracles = rest.partition("\t")
            rows.append({"fact": _short(name),
                         "oracles": sorted({o.strip().rsplit(".", 1)[-1]
                                            for o in oracles.split(",") if o.strip()})})
        elif tag == "theory_sorry":
            theory_sorry = rest == "1"
    return findings, rows, theory_sorry


def judge(b: Before, rows: List[Dict[str, Any]], theory_sorry: Optional[bool],
          own_sorry: bool = False) -> Verdict:
    """The verdict from the walk (pure; the module docstring states the rules)."""
    v = Verdict(oracles=rows)
    v.used_sorry = (own_sorry or b.sorry or any(SORRY_ORACLE in r["oracles"] for r in rows)
                    or (b.unnamed and not strict() and bool(theory_sorry)))
    if strict():
        v.failing = [r for r in rows if any(o != SORRY_ORACLE for o in r["oracles"])]
        if v.failing:
            v.error = ("IPS strict check: " + "; ".join(
                f"fact `{r['fact']}` rests on {', '.join(r['oracles'])}" for r in v.failing)
                + " (the strict mode accepts no oracle but sorry's)")
            v.error_kind = ERROR_KIND_ORACLE
    return v


def _rolled_back(sess: Any, why: str) -> None:
    try:
        sess.rollback()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        logger.error("rollback after %s failed: %s", why, exc)


def guarded(sess: Any, text: str, run: Callable[[], Any], *,
            kept: Callable[[Any], bool], own_sorry: Callable[[Any], bool] = lambda _o: False,
            ran: Callable[[Any], bool] = lambda _o: True) -> Tuple[Any, Verdict]:
    """``run`` (a step or a chunk) between the two queries; inside the session's operation.
    ``kept(out)``: the text stayed in the document (a failing chunk is rolled back by the
    backend). ``ran(out)``: the session is still fit to query (no dead prover)."""
    b = before(sess, text)
    if strict() and b.findings:
        raise StrictRefused(b.findings)  # nothing ran
    out = run()
    if not ran(out):
        return out, Verdict(oracles=None)
    try:
        findings, rows, theory_sorry = after(sess, b, text)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        v = Verdict(used_sorry=True, oracles=None)  # cannot vouch for it
        if strict():
            if kept(out):
                _rolled_back(sess, "a failed walk")
            v.error, v.error_kind = f"the oracle walk failed ({exc}); rolled back", ERROR_KIND_PROBE_FAILED
        return out, v
    if findings:  # no command before the step: the door ran after it
        if kept(out):
            _rolled_back(sess, "a door finding")
        raise StrictRefused(findings)
    v = judge(b, rows, theory_sorry, own_sorry(out))
    if v.failing and kept(out):
        _rolled_back(sess, "an oracle")
        v.error = (v.error or "") + "; the text was rolled back"
    return out, v


def _reset_document(sess: Any) -> None:
    sess._call_backend(lambda: sess.backend.raw.reset(), timeout=reset_wait_s())  # pylint: disable=protected-access
    sess._reset_bookkeeping()  # pylint: disable=protected-access


def check_document(sess: Any, text: str, *, refuse_oracles: bool = False,
                   own_sorry: bool = False) -> Verdict:
    """After a document load: the door over the whole text (strict), and the walk over every
    fact the theory stores. A door finding resets the document and raises StrictRefused; so
    does an oracle when ``refuse_oracles`` (the fill input); else an oracle fails the load."""
    try:
        findings, rows, _ = after(sess, Before(), text)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        v = Verdict(used_sorry=True, oracles=None)
        if strict():
            v.error, v.error_kind = f"the oracle walk failed ({exc})", ERROR_KIND_PROBE_FAILED
        return v
    v = judge(Before(), rows, None, own_sorry)
    if findings or (refuse_oracles and v.failing):
        _reset_document(sess)
        raise StrictRefused(findings + ([v.error] if refuse_oracles and v.error else []))
    return v
