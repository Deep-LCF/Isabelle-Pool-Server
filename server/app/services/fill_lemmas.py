"""The lemma verdicts of a fill job (design A of the replacement round; owner, 2026-11-24, "Adapte A"
and decision 3; CONTRACT §2): what Isabelle's own record says of each lemma of ``patched_text``,
read once, after the final load.

- ``lemma_records``: the one backend call. In the load's own operation, Isabelle's record of every
  fact the text stored: its oracles (``Thm_Deps.all_oracles``), the sorried theorems the walk
  names, a failed proof's error, and (when the call gives it) the report index of the command that
  bound the fact's name.
- ``verdicts``: one verdict per theory-level goal statement of the text. Which commands those are,
  and how far each one's text runs, is Isabelle's parse: the report's commands and their keyword
  kinds (``thy_goal_stmt``: ``lemma``, ``theorem``, ``corollary``, ``proposition``,
  ``schematic_goal`` and any such command a theory declares; a statement's text runs to the next
  theory-level command, Isabelle's ``thy_…`` kinds). No keyword list is kept here.

  - ``proved``: no oracle in its record, and no ``sorry`` left in its text;
  - ``rests_on_sorry``: ``skip_proof`` in its record (``rests_on``: the sorried theorems the walk
    names), or a ``sorry`` (or its alias ``\\<proof>``) left in its text (``sorry_lines``), even when
    the record is clean: an
    Isabelle build rejects it (``Pure/Isar/method.ML:155-158``; owner decision 3);
  - ``cannot_be_read``: a failed proof in it (Isabelle's error: its record cannot be read, as
    ``thm_oracles`` says "Malformed proofs"), or no record to read (an unnamed statement stores no
    fact; a record that could not be read; another oracle than ``skip_proof``, which IPS does not
    accept as proof); ``error`` says which.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, NamedTuple, Optional

from server.app.services import fill_patch, strict_steps
from server.app.services.backend_waits import java_error_line, probe_budget_ms, reraise_poisoned

GOAL_KIND = "thy_goal_stmt"  # Isabelle's keyword kind of a theory-level goal statement
THEORY_KIND = "thy_"  # Isabelle's theory-level keyword kinds all begin so (Keyword.theory)
# Isabelle's skip-proof commands: `sorry` and its alias `\<proof>` (Pure.thy), as the report names
# them; the same list as IPS_Strict.ML's `cheat_commands` (tests/test_round2_fixes7.py holds them
# equal). A `sorry` left in a statement's text is any of them (LEMMA8-2)
SKIP_PROOF_COMMANDS = frozenset({"sorry", "\\<proof>"})
SORRY_ORACLE = strict_steps.SORRY_ORACLE

PROVED, RESTS, UNREADABLE = "proved", "rests_on_sorry", "cannot_be_read"


class Fact(NamedTuple):
    """Isabelle's record of one fact the text stored."""

    name: str  # the theory's qualifier dropped
    command: Optional[int]  # report index of the command that bound the name; None: not given
    oracles: List[str]
    rests_on: List[str]  # sorried theorems the walk names
    error: Optional[str]  # its proof, or one it uses, failed: Isabelle's error


class Records(NamedTuple):
    """The record of a loaded text: ``complete`` when every stored fact is listed (clean ones
    too); ``error`` when it could not be read."""

    facts: List[Fact]
    complete: bool
    error: Optional[str]


def lemma_records(session: Any) -> Records:
    """The per-fact record of the session's document, read in the final load's own operation (the
    one place IPS asks the backend for it): Isabelle's record of every fact the theory stores
    (``session.fact_records``, Scala ``Backend_Probes.fact_records``; CONTRACT §2), each placed on
    its statement by the report index of the command that bound it, and ``complete`` when the list
    holds every stored fact. A failed read proves nothing (``error``)."""
    try:
        raw = session.fact_records(probe_budget_ms() / 1000.0)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        return Records([], False, java_error_line(exc))
    if not isinstance(raw, dict) or not raw.get("ok"):
        why = raw.get("error") if isinstance(raw, dict) else None
        return Records([], False, str(why or "Isabelle's record could not be read"))
    facts = [Fact(str(f.get("name") or f.get("fact") or ""),
                  f["index"] if isinstance(f.get("index"), int) else None,
                  [str(o) for o in f.get("oracles") or []], [str(n) for n in f.get("rests_on") or []],
                  None if f.get("error") is None else str(f["error"]))
             for f in raw.get("facts") or [] if isinstance(f, dict)]
    return Records(facts, bool(raw.get("complete")), None)


class Statement(NamedTuple):
    at: int  # position in the report's command list
    report_i: int  # the command's report index
    line: int
    commands: List[Dict[str, Any]]  # the statement and its proof, to the next theory-level command


def statements(commands: List[Dict[str, Any]]) -> Optional[List[Statement]]:
    """The theory-level goal statements of a loaded text, by Isabelle's keyword kinds; None when
    the report gives no keyword kind."""
    if not any(c.get("keyword_kind") for c in commands):
        return None
    out: List[Statement] = []
    for k, c in enumerate(commands):
        if c.get("keyword_kind") != GOAL_KIND:
            continue
        end = next((j for j in range(k + 1, len(commands))
                    if str(commands[j].get("keyword_kind") or "").startswith(THEORY_KIND)), len(commands))
        out.append(Statement(k, int(c.get("i", -1)), int(c.get("line", 0) or 0), commands[k:end]))
    return out


def _source(lines: List[str], commands: List[Dict[str, Any]], k: int) -> str:
    """The text of the ``k``-th reported command: from its start to the next one's."""
    (l1, c1) = fill_patch.command_start(commands[k])
    (l2, c2) = fill_patch.command_start(commands[k + 1]) if k + 1 < len(commands) else (len(lines) + 1, 1)
    if l1 == l2:
        return lines[l1 - 1][max(c1 - 1, 0):max(c2 - 1, 0)] if 0 < l1 <= len(lines) else ""
    part = [lines[l1 - 1][max(c1 - 1, 0):]] if 0 < l1 <= len(lines) else []
    part += lines[l1:min(l2 - 1, len(lines))]
    return "\n".join(part + ([lines[l2 - 1][:max(c2 - 1, 0)]] if 0 < l2 <= len(lines) else []))


def _placed(facts: List[Fact], stmts: List[Statement], commands: List[Dict[str, Any]],
            text: str) -> Dict[int, List[Fact]]:
    """Each statement's facts: by the command that bound the name, when the record gives it; else
    by the name, a whole word of the statement's own command (every statement that holds it: a
    fact counted twice is never counted proved)."""
    lines = text.split("\n")
    out: Dict[int, List[Fact]] = {s.report_i: [] for s in stmts}
    for f in facts:
        if f.command is not None:
            for s in stmts:
                if f.command in {int(c.get("i", -1)) for c in s.commands}:
                    out[s.report_i].append(f)
            continue
        word = re.compile(rf"(?<![\w'.]){re.escape(f.name)}(?![\w'.])")
        for s in stmts:
            if word.search(_source(lines, commands, s.at)):
                out[s.report_i].append(f)
    return out


def _verdict(s: Statement, facts: List[Fact], records: Records) -> Dict[str, Any]:
    sorry_lines = sorted({int(c.get("line", 0) or 0) for c in s.commands
                          if c.get("kind") in SKIP_PROOF_COMMANDS})
    rests_on = sorted({n for f in facts for n in f.rests_on})
    oracles = {str(o) for f in facts for o in f.oracles}
    skip = any(o.rsplit(".", 1)[-1] == SORRY_ORACLE for o in oracles)
    other = sorted(o for o in oracles if o.rsplit(".", 1)[-1] != SORRY_ORACLE)
    failed = [f.error for f in facts if f.error]
    names = [f.name for f in facts]
    verdict, error = PROVED, None
    if failed:
        verdict, error = UNREADABLE, str(failed[0])
    elif skip or sorry_lines:
        verdict = RESTS
    elif records.error:
        verdict, error = UNREADABLE, f"Isabelle's record could not be read ({records.error})"
    elif other:
        verdict, error = UNREADABLE, (f"Isabelle's record shows the oracle {', '.join(other)}, which IPS does "
                                      "not accept as proof")
    elif not facts and records.complete:
        verdict, error = UNREADABLE, "Isabelle stores no fact for this statement (an unnamed lemma): no record to read"
    elif not facts:
        verdict, error = UNREADABLE, ("IPS could not read Isabelle's record of this lemma: the record lists only facts "
                                      "that rest on an oracle or a failed proof")
    return {"name": ", ".join(dict.fromkeys(names)) or None, "line": s.line, "verdict": verdict,
            "rests_on": rests_on, "sorry_lines": sorry_lines, "error": error}


def verdicts(commands: List[Dict[str, Any]], records: Records, text: str = "") -> Optional[List[Dict[str, Any]]]:
    """One verdict per goal statement of the loaded text (``commands``: its report; ``text``: the
    text itself, which places a fact the record gives no binding place for); None when the report
    gives no keyword kind."""
    stmts = statements(commands)
    if stmts is None:
        return None
    placed = _placed(records.facts, stmts, commands, text)
    return [_verdict(s, placed[s.report_i], records) for s in stmts]
