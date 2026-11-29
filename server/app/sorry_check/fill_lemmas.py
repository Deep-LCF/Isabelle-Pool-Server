"""The lemma verdicts of a fill job: what Isabelle's own record says of each lemma of
``patched_text``, read once, after the final load.

- ``lemma_records``: the one backend call. In the load's own operation, Isabelle's record of every
  fact the text stored: its oracles (``Thm_Deps.all_oracles``), the sorried theorems the walk
  names, a failed proof's error, and the report index of the command that bound the fact's name;
  and the names each goal statement binds, read by Isabelle's own statement grammar
  (``IPS_Sorry_Check.goal_names``), so a statement that stored no fact is still called by its
  name.
- ``verdicts``: one verdict per theory-level goal statement of the text. Which commands those are,
  and how far each one's text runs, is Isabelle's parse: the report's commands and their keyword
  kinds (``thy_goal_stmt``, Isabelle's goal-statement kind: ``lemma``, ``theorem``,
  ``corollary``, ``proposition``, ``schematic_goal`` and any such command a theory declares; Scala
  lists the same kind, ``Keyword.THY_GOAL_STMT``; a statement's text runs to the next theory-level
  command, Isabelle's ``thy_…`` kinds). No keyword list is kept here. A fact is placed on a
  statement only by the command that bound it.

  - ``proved``: no oracle in its record, and no ``sorry`` left in its text;
  - ``rests_on_sorry``: ``skip_proof`` in its record (``rests_on``: the sorried theorems the walk
    names), or a ``sorry`` (or its alias ``\\<proof>``) left in its text (``sorry_lines``), even
    when the record is clean: an
    Isabelle build rejects it (``Pure/Isar/method.ML:155-158``);
  - ``cannot_be_read``: no record to read, and ``cause`` says why:
    ``failed_proof`` (a proof in it failed: its record cannot be read, as ``thm_oracles`` says
    "Malformed proofs"; or a command of it failed, or ``oops`` gave it up, so Isabelle stored no
    fact), ``unnamed`` (an unnamed statement stores no fact: name it to have it read) or
    ``read_failed`` (IPS could not read Isabelle's record); ``error`` says it in words, with
    Isabelle's own error where there is one.
  - another oracle than ``skip_proof`` (``eval``, ``normalization``): Isabelle accepts the proof,
    so the lemma is ``proved`` and ``oracles`` names it.
"""

from __future__ import annotations

from typing import Any, Dict, List, NamedTuple, Optional, Protocol, Tuple

from server.app.gateway.backend_waits import java_error_line, probe_budget_ms, reraise_poisoned
from server.app.strict import strict_steps

GOAL_KIND = "thy_goal_stmt"  # Isabelle's keyword kind of a theory-level goal statement
THEORY_KIND = "thy_"  # Isabelle's theory-level keyword kinds all begin so (Keyword.theory)
# Isabelle's skip-proof commands: `sorry` and its alias `\<proof>` (Pure.thy), as the report names
# them; the same list as IPS_Strict.ML's `cheat_commands` (tests/sorry_check/test_fill_checks.py
# holds them equal). A `sorry` left in a statement's text is any of them
SKIP_PROOF_COMMANDS = frozenset({"sorry", "\\<proof>"})
SORRY_ORACLE = strict_steps.SORRY_ORACLE

GIVEN_UP_KIND = "qed_global"  # Isabelle's keyword kind of `oops` (Pure.thy): the proof given up
PROVED, RESTS, UNREADABLE = "proved", "rests_on_sorry", "cannot_be_read"
# why a statement reads ``cannot_be_read``
FAILED_PROOF, UNNAMED, READ_FAILED = "failed_proof", "unnamed", "read_failed"


class Fact(NamedTuple):
    """Isabelle's record of one fact the text stored."""

    name: str  # the theory's qualifier dropped
    command: Optional[int]  # report index of the command that bound the name; None: not given
    oracles: List[str]
    rests_on: List[str]  # sorried theorems the walk names
    error: Optional[str]  # its proof, or one it uses, failed: Isabelle's error


class Records(NamedTuple):
    """The record of a loaded text: ``complete`` when every stored fact is listed (clean ones
    too); ``error`` when it could not be read; ``names``: the names each goal statement binds, by
    the report index of its command (None: not read)."""

    facts: List[Fact]
    complete: bool
    error: Optional[str]
    names: Optional[Dict[int, List[str]]] = None


class _RecordQuery(Protocol):  # pylint: disable=too-few-public-methods
    """The session's read of the facts' record (``fill.fill_queries.FillQueries``, a layer
    above)."""

    def fact_records(
        self, budget_s: float, http_timeout: Optional[float] = None
    ) -> Dict[str, Any]: ...


def lemma_records(session: Any) -> Records:
    """The per-fact record of the session's document, read in the final load's own operation (the
    one place IPS asks the backend for it): Isabelle's record of every fact the theory stores
    (``session.fill_queries.fact_records``, Scala ``Backend_Probes.fact_records``), each placed on
    its statement by the report index of the command that bound it, and ``complete`` when the list
    holds every stored fact. A failed read proves nothing (``error``)."""
    try:
        queries: _RecordQuery = session.fill_queries
        raw = queries.fact_records(probe_budget_ms() / 1000.0)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        return Records([], False, java_error_line(exc))
    if not isinstance(raw, dict) or not raw.get("ok"):
        why = raw.get("error") if isinstance(raw, dict) else None
        return Records([], False, str(why or "Isabelle's record could not be read"))
    facts = [
        Fact(
            str(f.get("name") or f.get("fact") or ""),
            f["index"] if isinstance(f.get("index"), int) else None,
            [str(o) for o in f.get("oracles") or []],
            [str(n) for n in f.get("rests_on") or []],
            None if f.get("error") is None else str(f["error"]),
        )
        for f in raw.get("facts") or []
        if isinstance(f, dict)
    ]
    names = {
        s["index"]: [str(n) for n in s.get("names") or []]
        for s in raw.get("statements") or []
        if isinstance(s, dict) and isinstance(s.get("index"), int)
    }
    return Records(facts, bool(raw.get("complete")), None, names)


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
        end = next(
            (
                j
                for j in range(k + 1, len(commands))
                if str(commands[j].get("keyword_kind") or "").startswith(THEORY_KIND)
            ),
            len(commands),
        )
        out.append(Statement(k, int(c.get("i", -1)), int(c.get("line", 0) or 0), commands[k:end]))
    return out


def command_error(c: Dict[str, Any]) -> str:
    """A reported command's error: the first line of Isabelle's first error message, else its
    status."""
    said = [
        str(m["text"]) for m in c.get("messages") or [] if m.get("sev") == "error" and m.get("text")
    ]
    return (
        said[0].splitlines()[0]
        if said
        else (
            f"its command {c.get('kind')} at line {c.get('line')} is "
            f"{c.get('status') or 'not reported'}"
        )
    )


def _no_fact(s: Statement, names: Optional[List[str]], records: Records) -> Tuple[str, str]:
    """Why Isabelle's record holds no fact of a statement, from Isabelle's own report: a command of
    it failed (Isabelle's error), ``oops`` gave it up, or it binds no name; else IPS could not read
    the record of it."""
    failed = next((c for c in s.commands if c.get("status") == "failed"), None)
    if failed is not None:
        return FAILED_PROOF, command_error(failed)
    if any(c.get("keyword_kind") == GIVEN_UP_KIND for c in s.commands):
        return FAILED_PROOF, "its proof was given up (`oops`), so Isabelle stored no fact"
    if not records.complete:
        return (
            READ_FAILED,
            "Isabelle's record of the text was incomplete, so IPS could not read this statement's",
        )
    if names == []:
        return UNNAMED, (
            "Isabelle stores no fact for an unnamed statement, so there is no record to read "
            "(name it to have it read)"
        )
    if names is None:
        return READ_FAILED, "IPS could not read which names this statement binds"
    return READ_FAILED, (
        f"Isabelle's record lists no fact named {', '.join(names)} (a concealed name, as in "
        "an `experiment` block, is not listed)"
    )


def _verdict(s: Statement, facts: List[Fact], records: Records) -> Dict[str, Any]:
    sorry_lines = sorted(
        {int(c.get("line", 0) or 0) for c in s.commands if c.get("kind") in SKIP_PROOF_COMMANDS}
    )
    rests_on = sorted({n for f in facts for n in f.rests_on})
    oracles = {str(o) for f in facts for o in f.oracles}
    skip = any(o.rsplit(".", 1)[-1] == SORRY_ORACLE for o in oracles)
    other = sorted(o for o in oracles if o.rsplit(".", 1)[-1] != SORRY_ORACLE)
    failed = [f.error for f in facts if f.error]
    names = records.names.get(s.report_i) if records.names is not None else None
    verdict, cause, error = PROVED, None, None
    if failed:
        verdict, cause, error = UNREADABLE, FAILED_PROOF, str(failed[0])
    elif skip or sorry_lines:
        verdict = RESTS
    elif records.error:
        verdict, cause, error = (
            UNREADABLE,
            READ_FAILED,
            f"Isabelle's record could not be read ({records.error})",
        )
    elif not facts:
        verdict = UNREADABLE
        cause, error = _no_fact(s, names, records)
    return {
        "name": ", ".join(dict.fromkeys(names or [f.name for f in facts])) or None,
        "line": s.line,
        "verdict": verdict,
        "cause": cause,
        "rests_on": rests_on,
        "sorry_lines": sorry_lines,
        "oracles": other,
        "error": error,
    }


def verdicts(commands: List[Dict[str, Any]], records: Records) -> Optional[List[Dict[str, Any]]]:
    """One verdict per goal statement of the loaded text (``commands``: its report), each with the
    facts the record says its commands bound; None when the report gives no keyword kind."""
    stmts = statements(commands)
    if stmts is None:
        return None
    return [
        _verdict(
            s,
            [f for f in records.facts if f.command in {int(c.get("i", -1)) for c in s.commands}],
            records,
        )
        for s in stmts
    ]
