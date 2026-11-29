"""The sorry check's ML answers, as recorded (design A, round 2 fixes 6: A0, A1, A2, A4).

The host has no Isabelle, so the answers are recorded: ``tests/ml_harness/run_in_container.sh
--record`` runs the harness ``tests/ml_harness/Sorry_Check_Harness.thy`` in the local container
(``isabelle process_theories`` on the HOL heap, no build) and writes
``tests/fixtures/sorry_check_record.txt`` with the sha256 of each ML file it ran (the ML files
``server/repl/thys/init.thy`` loads, in its order: ``tests/ml_harness/ml_template.py``). Every
case runs in three modes (``[plain]``: no parallel proofs; ``[parallel]``: the document's proofs
forked, as a session's; ``[parallel, check in a worker]``: also the check in an interactive
worker, as a PIDE query runs), and every mode must give the same answer. This test asserts every
line against the specification below (CONTRACT §1, §2, §4; owner, 2026-11-24, design A):

- a row (Q1): Isabelle accepts the found proof at its host, and its own closed theorem's oracles
  are read; ``skip_proof`` refuses it, naming the sorried theorems the walk can name. An
  assumption (an ``obtain``/``consider`` fact, a case premise, a ``subgoal`` premise) is a
  hypothesis: the row is proved, its lemma reads ``rests_on_sorry``;
- a lemma (Q3): Isabelle's record of each stored fact after the whole text, which must agree with
  Isabelle's own ``Thm_Deps.all_oracles``; a failed proof makes the reading raise;
- the interactive check: a suggestion is offered unless its own theorem holds ``skip_proof``;
- the wrap: the check's own goal changes no found proof (the found proof run as Isar commands at
  the host itself is accepted exactly when the check ran it, and at an Isar host ``this`` has the
  same oracles).

A failure case (a proof in the document failed) has no document without parallel proofs: there the
document stops at the failed command with Isabelle's error (``[plain]``), and the two parallel modes
agree with each other.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from tests.ml_harness.ml_template import ml_files, pin

ROOT = Path(__file__).resolve().parents[2]
RECORD = ROOT / "tests/fixtures/sorry_check_record.txt"
ANSWERS = ROOT / "tests/fixtures/row_check_answers.json"
SORRY_ML = ROOT / "server/repl/src/ml/IPS_Sorry_Check.ML"


def all_ml() -> str:
    """The text of every ML file a session loads (init.thy's list)."""
    return "\n".join(f.read_text(encoding="utf-8") for f in ml_files())


PLAIN, PARALLEL, WORKER = "plain", "parallel", "parallel, check in a worker"
MODES = (PLAIN, PARALLEL, WORKER)
_LINE = re.compile(
    r"^CASE (mode|row|wrap checked|wrap|lemma|checked|hammer|del|statement) "
    r"(.*) \[([^\]]*)\] => (.*)$"
)


def record() -> Dict[Tuple[str, str], Dict[str, str]]:
    """``{(kind, label): {mode: answer}}`` of the record."""
    out: Dict[Tuple[str, str], Dict[str, str]] = {}
    for line in RECORD.read_text(encoding="utf-8").splitlines()[1:]:
        m = _LINE.match(line)
        assert m, line
        kind, label, mode, answer = m.groups()
        assert mode in MODES, line
        out.setdefault((kind, label), {})[mode] = answer
    return out


def answers(kind: str) -> Dict[str, Dict[str, str]]:
    return {label: modes for (k, label), modes in record().items() if k == kind}


# --- the specification ----------------------------------------------------------------------------

CLEAN = "checked=1 | skip_proof=0"


def rests(*names: str) -> str:
    return " | ".join(
        ["checked=1 | skip_proof=1 | oracle=skip_proof"] + [f"rests_on={n}" for n in names]
    )


#: the failed-proof cases: no document without parallel proofs (it stops at the failed proof)
FAILED_AT = {
    "a found proof that does not close its goal": None,  # the row's own text fails, not the host
    "the found proof uses a fact whose proof failed": (
        "Failed to apply initial proof method (line 8):"
    ),
    "a failed case beside a sorry rule (SORRY6-1)": (
        "Failed to apply initial proof method (line 9):"
    ),
}

ROWS = {
    "clean: by simp": CLEAN,
    "clean: using a clean lemma": CLEAN,
    "clean: an Isar proof": CLEAN,
    "clean: an apply chain on two subgoals": CLEAN,
    "clean: a have host": CLEAN,
    "a sorry lemma used by name": rests("m2_false"),
    "a simp rule resting on sorry": rests("bad"),
    "an Isar proof resting on a sorry lemma": rests("m2_false"),
    "a have host, the proof uses a sorry lemma": rests("m2_false"),
    "a have sorry fact used (ISA-1)": rests("h"),
    "a have sorry fact not used (ISA-1c)": CLEAN,
    "a lemma that keeps a sorry, used (SORRY3-1a)": rests("ha"),
    "control: that lemma with both subgoals proved (SORRY3-1a)": CLEAN,
    "instance sorry, by (rule add.commute) (SORRY3-4)": rests("arity_ab_semigroup_add_foo"),
    "instance sorry, by simp (SORRY3-4)": rests("arity_ab_semigroup_add_foo"),
    # the simp rules of a function with `termination sorry` rest on it; the simpset's copies are no
    # stored fact, so the walk names nothing (Isabelle's record: the oracle, no name)
    "f.simps after termination sorry": rests(),
    "obtain sorry, the proof uses the fact (SORRY3-2, ISA-3)": CLEAN,
    "obtain sorry, the proof does not use the fact (ISA-3c)": CLEAN,
    "the obtain chain (SORRY6-4)": CLEAN,
    "a found Isar proof whose have uses the obtained fact (SORRY7-1)": CLEAN,
    "a found Isar proof whose have is unrelated (RV6-1)": CLEAN,
    "an unrelated have beside an obtain sorry (RV6-1, ISA-P1)": CLEAN,
    "a have derived from the obtained fact (ISA-P2)": CLEAN,
    "consider sorry, a case fact used (decision 4, ISA-4)": CLEAN,
    "consider sorry, a case fact not used (ISA-4c)": CLEAN,
    "a closed case premise used through metis (SORRY7-2)": CLEAN,
    "a sorry induction rule, the step uses its hypothesis (decision 4, ISA-5)": CLEAN,
    "termination sorry, f.induct's hypothesis (ISA-6)": CLEAN,
    "apply style, subgoal premises after a sorry rule (ISA-7)": CLEAN,
    "a sorry in another case (ISA-8)": CLEAN,
    "apply-style host: the host's sorry lemma used again (SORRY3-1b)": rests("b"),
    "apply-style host: a clean proof after a sorry lemma's step (SORRY3-1b)": CLEAN,
    "apply-style host after a subgoal sorry sibling (SORRY3-1a)": CLEAN,
    "apply-style host, two subgoals, a chain resting on a simp sorry rule": rests("bad"),
    "a schematic host goal, clean": CLEAN,
    "a schematic host goal, the proof uses a sorry lemma": rests("m2_false"),
    "an unnamed lemma": CLEAN,
    # ROW8-5 (seventh round): another oracle is read and named, the row proved (owner D3); a
    # chained sorry fact is in the proof's own theorem, needed or not (Isabelle's record agrees);
    # two Isar host shapes
    "a found proof using a lemma proved by eval (ROW8-2)": CLEAN + " | oracle=holds_by_evaluation",
    "a chained sorry fact the proof does not need (ROW8-5)": rests("h"),
    "a have host with if and for (ROW8-6)": CLEAN,
    "an obtain statement as the host (ROW8-7)": CLEAN,
    "a found proof that does not close its goal": "checked=0 | error=Failed to finish proof:",
    "the found proof uses a fact whose proof failed": (
        "checked=1 | skip_proof=0 | error=could not be read: "
        "Failed to apply initial proof method (line 8):"
    ),
    "a failed case beside a sorry rule (SORRY6-1)": CLEAN,
}


def fact(name: str, line: int, oracles: str = "", rests_on: str = "") -> str:
    return f"{name} line:{line}: oracles={oracles} rests_on={rests_on}"


def sorried(name: str, line: int, rests_on: str = "") -> str:
    return fact(name, line, "skip_proof", rests_on)


LEMMAS = {
    "clean: by simp": fact("c1", 6),
    "clean: using a clean lemma": fact("c2", 6),
    "clean: an Isar proof": fact("c3", 6),
    "clean: an apply chain on two subgoals": fact("c4", 6),
    "clean: a have host": fact("c5", 6),
    "a sorry lemma used by name": sorried("d1", 6, "m2_false"),
    "a simp rule resting on sorry": sorried("d2", 6, "bad"),
    "an Isar proof resting on a sorry lemma": sorried("d3", 6, "m2_false"),
    "a have host, the proof uses a sorry lemma": sorried("d4", 6, "m2_false"),
    # a local fact has no name in the stored lemma's record: the text's sorry line names it
    "a have sorry fact used (ISA-1)": sorried("h1", 6),
    # Isabelle records a sorry only where a result uses it: the record is clean, the text is not
    "a have sorry fact not used (ISA-1c)": fact("h2", 6),
    "a lemma that keeps a sorry, used (SORRY3-1a)": sorried("ha", 6)
    + " | "
    + sorried("hc", 10, "ha"),
    "control: that lemma with both subgoals proved (SORRY3-1a)": fact("ha0", 6)
    + " | "
    + fact("hc0", 10),
    "instance sorry, by (rule add.commute) (SORRY3-4)": sorried(
        "ti", 13, "arity_ab_semigroup_add_foo"
    ),
    "instance sorry, by simp (SORRY3-4)": sorried("ti2", 13, "arity_ab_semigroup_add_foo"),
    "f.simps after termination sorry": sorried("i3", 9),
    # the assumption's rule enters at the export or the enclosing goal, used or not
    "obtain sorry, the proof uses the fact (SORRY3-2, ISA-3)": sorried("o1", 6),
    "obtain sorry, the proof does not use the fact (ISA-3c)": sorried("o2", 6),
    "the obtain chain (SORRY6-4)": sorried("o3", 6),
    "a found Isar proof whose have uses the obtained fact (SORRY7-1)": sorried("o4", 6),
    "a found Isar proof whose have is unrelated (RV6-1)": sorried("o4b", 6),
    "an unrelated have beside an obtain sorry (RV6-1, ISA-P1)": sorried("o5", 6),
    "a have derived from the obtained fact (ISA-P2)": sorried("o6", 6),
    "consider sorry, a case fact used (decision 4, ISA-4)": sorried("q1", 6),
    "consider sorry, a case fact not used (ISA-4c)": sorried("q2", 6),
    "a closed case premise used through metis (SORRY7-2)": sorried("q3", 7),
    "a sorry induction rule, the step uses its hypothesis (decision 4, ISA-5)": sorried("my_ind", 6)
    + " | "
    + sorried("i1", 7, "my_ind"),
    "termination sorry, f.induct's hypothesis (ISA-6)": sorried("g.induct", 8)
    + " | "
    + sorried("i2", 9, "g.induct"),
    "apply style, subgoal premises after a sorry rule (ISA-7)": sorried("i4", 7, "my_ind"),
    "a sorry in another case (ISA-8)": sorried("i5", 6),
    "apply-style host: the host's sorry lemma used again (SORRY3-1b)": sorried("a", 8, "b"),
    "apply-style host: a clean proof after a sorry lemma's step (SORRY3-1b)": sorried("a2", 8, "b"),
    "apply-style host after a subgoal sorry sibling (SORRY3-1a)": sorried("a3", 6),
    "apply-style host, two subgoals, a chain resting on a simp sorry rule": sorried("a5", 6, "bad"),
    "a schematic host goal, clean": fact("s1", 6),
    "a schematic host goal, the proof uses a sorry lemma": sorried("s2", 6, "m2_false"),
    # a theorem with no name is not stored (specification.ML:409-410): nothing to read
    "an unnamed lemma": "stored: none",
    "a found proof using a lemma proved by eval (ROW8-2)": fact("ev", 6, "holds_by_evaluation")
    + " | "
    + fact("e1", 7, "holds_by_evaluation"),
    "a chained sorry fact the proof does not need (ROW8-5)": sorried("r8c", 6),
    "a have host with if and for (ROW8-6)": fact("r8i", 6),
    "an obtain statement as the host (ROW8-7)": fact("r8o", 6),
    "a found proof that does not close its goal": (
        "n1 line:6: failed=Failed to finish proof (line 7):"
    ),
    "the found proof uses a fact whose proof failed": (
        "fp line:6: failed=Failed to apply initial proof method (line 8):"
    ),
    "a failed case beside a sorry rule (SORRY6-1)": (
        "lf line:7: failed=Failed to apply initial proof method (line 9):"
    ),
}
LEMMA_FAILED_AT = {
    "a found proof that does not close its goal": "Failed to finish proof (line 7):",
    "the found proof uses a fact whose proof failed": (
        "Failed to apply initial proof method (line 8):"
    ),
    "a failed case beside a sorry rule (SORRY6-1)": (
        "Failed to apply initial proof method (line 9):"
    ),
}

CHECKED = {
    "two subgoals: apply, prefer 2 apply, a method that fails": (
        "rests_on_sorry=bad\tapply simp | clean=\tprefer 2 apply simp"
        " | unchecked=Failed to apply proof method:\tapply (rule TrueI)"
    ),
    "a last qed with a method": (
        'unchecked=Illegal application of proof command in "prove" mode\tqed simp'
    ),
    "an obtained fact used": "clean=\tusing hk by blast | clean=\tby blast",
    "a have sorry fact used": "rests_on_sorry=h\tusing h by simp | clean=\tby simp",
    "an instance arity": "rests_on_sorry=arity_ab_semigroup_add_foo\tby (rule add.commute)",
    "a sorry rule's hypothesis used directly": "clean=\tusing 2 by simp",
    "a fact whose proof failed": (
        "unchecked=could not be read: Failed to apply initial proof method (line 8):"
        "\tusing h by simp"
    ),
    # SORRY5-1's shape: the later case's proof does not use the failed one, so it reads clean
    "a failed earlier case, the later case's clean proof": "clean=\tby simp",
    # ROW8-1 (seventh round): Sledgehammer's `using <facts> prefer i apply <method>` line; its
    # leading `using` and `prefer` run at the host, so each closes subgoal 2 and reads clean
    "subgoal 2, using before prefer": (
        "clean=\tusing h prefer 2 apply blast | clean=\tusing h prefer 2 apply metis"
        " | clean=\tprefer 2 apply (simp add: h)"
    ),
    "subgoal 1, a using clause, no prefer": (
        "clean=\tapply (rule TrueI) | clean=\tusing h apply simp"
    ),
}

#: the fill hammer's `del:` (sorry_fact_override): every fact whose record holds skip_proof
DEL = {
    "the sorried facts of the theory and the host": "del=Scratch.bad,Scratch.m2_false,local.h",
}
CHECKED_FAILED_AT = {
    "a fact whose proof failed": "Failed to apply initial proof method (line 8):",
    "a failed earlier case, the later case's clean proof": (
        "Failed to apply initial proof method (line 9):"
    ),
}

HAMMER = {
    "simp only, two subgoals": "outcome=some | method=apply simp",
    "simp only, two subgoals, a simp sorry lemma": "outcome=some | rests_on_sorry=bad\tapply simp",
    # Isabelle's tactic prover prints try0's own line, found on the state's first subgoal
    # (sledgehammer_prover_tactic.ML:119-121): on subgoal 2 alone it fails, as Isabelle says
    "blast only, subgoal 2, try0's line names no subgoal": (
        "outcome=some | unchecked=Failed to apply proof method:\tapply blast"
    ),
    "simp only, an unrelated have chained beside an obtain sorry": "outcome=some | method=by simp",
    "simp only, Rv63Over, host show ?case": "outcome=some | method=by simp",
    "simp only, Rv63Over, host using hk k_def": "outcome=some | method=by simp",
    "simp only, Rv63Over, host using 2": "outcome=some | method=by simp",
}


def _tabs(s: str) -> str:
    """The record prints a tab as a space (one line per answer)."""
    return s.replace("\t", " ")


def _assert_modes(kind: str, spec: Dict[str, str], failed_at: Dict[str, object]) -> None:
    got = answers(kind)
    assert set(got) == set(spec), (sorted(set(spec) - set(got)), sorted(set(got) - set(spec)))
    for label, want in spec.items():
        modes = got[label]
        assert set(modes) == set(MODES), (label, modes)
        stop = failed_at.get(label)
        if stop:  # no document without parallel proofs: it stops at the failed proof
            assert modes[PLAIN] == f"document stops: {stop}", (label, modes[PLAIN])
            assert modes[PARALLEL] == modes[WORKER] == _tabs(want), (label, modes)
        else:
            assert modes[PLAIN] == modes[PARALLEL] == modes[WORKER] == _tabs(want), (label, modes)


# --- the record itself ----------------------------------------------------------------------------


def test_the_record_is_of_the_current_ml_files() -> None:
    """The pin covers the default theory the harness stages from init.thy (its imports count) and
    every ML file init.thy loads, in its order."""
    head = RECORD.read_text(encoding="utf-8").splitlines()[0]
    assert head == pin(), (
        "init.thy or an ML file changed since tests/fixtures/sorry_check_record.txt was recorded: "
        "rerun tests/ml_harness/run_in_container.sh --record in the local container"
    )
    files = ml_files()
    assert head.split(" ")[3:] == [
        f"{f.name}={hashlib.sha256(f.read_bytes()).hexdigest()}" for f in files
    ]
    assert head.split(" ")[2].startswith("IsabelleREPL.thy=")
    assert files[0].name == "IPS_Strict.ML" and SORRY_ML in files


def test_the_modes_are_what_they_say() -> None:
    """The document forks in the parallel modes and not in the plain one; the third mode's check
    runs where a PIDE query runs, an interactive worker that would fork a `by` (the check turns
    that off for its own replay, interactive.ML:36-37)."""
    got = answers("mode")
    assert (
        "fork_by=false" in got["document"][PLAIN]
        and "parallel_proofs()=0" in got["document"][PLAIN]
    )
    for mode in (PARALLEL, WORKER):
        assert (
            "interactive=true" in got["document"][mode] and "fork_by=true" in got["document"][mode]
        )
    assert "interactive=true" in got["check"][WORKER] and "fork_by=true" in got["check"][WORKER]
    assert all("proofs_level=0" in a for modes in got.values() for a in modes.values())


# --- A1: the rows (Q1) ----------------------------------------------------------------------------


def test_every_row_answers_as_specified_in_every_mode() -> None:
    _assert_modes("row", ROWS, FAILED_AT)


def test_the_check_s_own_goal_changes_no_found_proof() -> None:
    """The wrap: the found proof run as Isar commands at the host itself is accepted exactly when
    the check ran it to its end (``checked=1``), and at an Isar host ``this`` holds the oracles the
    row reads (or both readings raise)."""
    rows, wraps = answers("row"), answers("wrap")
    assert wraps and set(rows) == set(wraps)
    for label, modes in wraps.items():
        for mode, wrap in modes.items():
            row = rows[label][mode]
            if wrap.startswith("document stops:"):
                assert row == wrap
                continue
            assert wrap.startswith("direct=ok") == row.startswith("checked=1"), (
                label,
                mode,
                wrap,
                row,
            )
            if " | this=" in wrap:
                this = wrap.split(" | this=", 1)[1]
                if this.startswith("RAISED "):
                    assert "error=could not be read: " + this[len("RAISED ") :] in row, (label, row)
                else:
                    oracles = ",".join(
                        p[len("oracle=") :] for p in row.split(" | ") if p.startswith("oracle=")
                    )
                    assert this == oracles, (label, mode, this, row)


def test_the_lines_ml_writes_are_the_lines_scala_reads() -> None:
    """IPS_Sorry_Check.fill_check writes one line per field;
    Document_Utils.fill_check_at_command_json reads exactly those and makes CONTRACT §1's five keys
    of them (a check that did not run too)."""
    ml = SORRY_ML.read_text(encoding="utf-8")
    scala = (ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala").read_text(
        encoding="utf-8"
    )
    fill_check = ml[ml.index("fun fill_check timeout_s text st =") :]
    fill_check = fill_check[: fill_check.index("\n\n")]
    for line in (
        '"checked=1"',
        '"checked=0"',
        '"skip_proof=" ^',
        'prefix "oracle="',
        'prefix "rests_on="',
        '"error=" ^',
        '"error=could not be read: " ^',
    ):
        assert line in fill_check, line
    json = scala[
        scala.index("def fill_check_at_command_json(") : scala.index(
            "\n\n", scala.index("def fill_check_not_run(")
        )
    ]
    for key in (
        'values("checked")',
        'values("skip_proof")',
        'values("oracle")',
        'values("rests_on")',
        'values("error")',
    ):
        assert key in json, key
    for key in ("checked", "skip_proof", "oracles", "rests_on", "error"):
        assert json.count(f'"{key}" ->') == 2, key  # the answer, and the answer of a check not run
    assert '"outdated"' not in json and "may_rest_on" not in json and "proves" not in json


def _json_of(answer: str) -> Dict[str, object]:
    """The JSON Scala makes of the row's answer lines (Document_Utils.fill_check_at_command_json):
    the exact object of CONTRACT §1."""
    parts = answer.split(" | ")

    def values(key: str) -> List[str]:
        return [p[len(key) + 1 :] for p in parts if p.startswith(key + "=")]

    return {
        "checked": values("checked") == ["1"],
        "skip_proof": values("skip_proof") == ["1"],
        "oracles": values("oracle"),
        "rests_on": values("rests_on"),
        "error": (values("error") or [None])[0],
    }


def test_the_real_answers_fixture_is_the_record_s_server_mode() -> None:
    """``tests/fixtures/row_check_answers.json``: one real answer per row case, the JSON Scala
    makes of the record's ``[parallel, check in a worker]`` lines (the server's mode), for the fill
    job's own tests."""
    fixture = json.loads(ANSWERS.read_text(encoding="utf-8"))
    rows = answers("row")
    assert fixture == {label: _json_of(modes[WORKER]) for label, modes in sorted(rows.items())}
    assert all(
        set(a) == {"checked", "skip_proof", "oracles", "rests_on", "error"}
        for a in fixture.values()
    )


# --- A2: the lemmas (Q3) --------------------------------------------------------------------------


def test_every_lemma_record_answers_as_specified_in_every_mode() -> None:
    _assert_modes("lemma", LEMMAS, LEMMA_FAILED_AT)


def test_every_lemma_record_agrees_with_thm_oracles() -> None:
    """Each record's oracles are Isabelle's own Thm_Deps.all_oracles of the fact (the harness
    prints DISAGREES otherwise; a reading that raises raises in both)."""
    got = answers("lemma")
    assert got and not [a for modes in got.values() for a in modes.values() if "DISAGREES" in a]


def test_the_fact_records_lines_ml_writes_are_the_lines_scala_reads() -> None:
    """IPS_Sorry_Check.fact_records writes "fact\\t<name>\\t<where>\\t<oracles>\\t<rests_on>" or
    "failed\\t<name>\\t<where>\\t<error>", then goal_names "statement\\t<k>\\t<names>" for each
    statement source Scala sends; Document_Utils.fact_records_json reads exactly those and gives
    each fact {fact, name, index, oracles, rests_on, error} (CONTRACT §2), and each statement, by
    Isabelle's keyword kinds (no hand-kept list), {index, line, kind, names} (seventh round D4).
    The fields no caller read (a fact's line, command, kind) are gone (RMV8-2)."""
    ml = SORRY_ML.read_text(encoding="utf-8")
    fn = ml[ml.index("fun fact_records st =") :]
    fn = fn[: fn.index("\n\n")]
    assert '["fact", name, where_ name,' in fn and '["failed", name, where_ name,' in fn
    assert 'name = "isabelle_pool_server_fact_records"' in ml
    scala = (ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala").read_text(
        encoding="utf-8"
    )
    json_ = scala[scala.index("def fact_records_json(") : scala.index("def fill_check_budget_ms(")]
    assert '"isabelle_pool_server_fact_records_query"' in json_
    assert 'case List("fact", name, where, oracles, rests_on) =>' in json_
    assert 'case List("failed", name, where, error) =>' in json_
    for key in (
        "fact",
        "name",
        "line",
        "kind",
        "names",
        "oracles",
        "rests_on",
        "error",
        "statements",
        "ok",
        "index",
        "complete",
    ):
        assert f'"{key}" ->' in json_, key
    assert '"command" ->' not in json_
    assert "goals.map(_._1.source)" in json_ and 'case List("statement", k, ns) =>' in json_
    assert "IPS_Sorry_Check.fact_records st @ IPS_Sorry_Check.goal_names st args" in ml
    names = ml[ml.index("fun goal_names st srcs =") :]
    assert '"statement\\t" ^ string_of_int k ^ "\\t"' in names[: names.index("\n\n")]
    assert "Keyword.THY_GOAL_STMT" in json_ and "skip_end = true" in json_
    # the FILL helper's request (2): every fact, clean ones too, placed by the report index of the
    # command that bound it (the chunk report's `i`: command_iterator order), and a flag that the
    # list is whole: ML ends it with "complete\t<number of facts>", Scala checks the count
    assert '"complete\\t" ^ string_of_int (length records)' in fn
    assert "command_iterator().toList.zipWithIndex" in json_
    assert 'case List("complete", n) =>' in json_


def test_every_lemma_record_list_is_complete() -> None:
    """The harness checks ML's "complete" line against the facts it listed (INCOMPLETE
    otherwise)."""
    got = answers("lemma")
    assert got and not [a for modes in got.values() for a in modes.values() if "INCOMPLETE" in a]


def test_the_chunk_report_gives_each_command_its_keyword_kind() -> None:
    """The FILL helper's request (3): `keyword_kind` on every command of the chunk report
    (Document_Utils.node_status_report), Isabelle's own keyword table of the node (Outer_Syntax,
    or the session's for a node not yet parsed: Session.recent_syntax), never a hand-kept list."""
    scala = (ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala").read_text(
        encoding="utf-8"
    )
    report = scala[
        scala.index("def node_status_report(") : scala.index(
            "Chunk_Report(success, fields, timed_out)"
        )
    ]
    assert '"keyword_kind" -> kinds.get(command.span.name).orNull' in report
    assert "keyword_kinds(session, node_name, snapshot)" in report
    helper = scala[scala.index("def keyword_kinds(") :]
    helper = helper[: helper.index("\n\n")]
    assert "node.syntax.getOrElse(session.recent_syntax(node_name)).keywords.kinds" in helper


class _RecordsRaw:
    def __init__(self, reply: str) -> None:
        self.reply, self.calls = reply, []  # type: ignore[var-annotated]

    def fact_records(self, budget_ms: int) -> str:
        self.calls.append(budget_ms)
        return self.reply


def _records_session(reply: str):  # type: ignore[no-untyped-def]
    import concurrent.futures  # pylint: disable=import-outside-toplevel
    import uuid  # pylint: disable=import-outside-toplevel

    from server.app.sessions.session_class import MemoryAwareSession  # pylint: disable=import-outside-toplevel

    class _Backend:
        def __init__(self) -> None:
            self.raw = _RecordsRaw(reply)

        def submit(self, fn):  # type: ignore[no-untyped-def]
            fut: concurrent.futures.Future = concurrent.futures.Future()
            fut.set_result(fn())
            return fut

        def close(self) -> None:
            return None

    return MemoryAwareSession(
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(),
        task_group="default",
    )


def test_the_session_reads_the_fact_records_with_its_budget() -> None:
    reply = {
        "ok": True,
        "facts": [
            {
                "fact": "Scratch.hc",
                "name": "hc",
                "index": 3,
                "oracles": ["skip_proof"],
                "rests_on": ["ha"],
                "error": None,
            }
        ],
        "statements": [{"index": 3, "line": 10, "kind": "thy_goal_stmt", "names": ["hc"]}],
    }
    s = _records_session(json.dumps(reply))
    assert s.fill_queries.fact_records(2.5) == reply and s.backend.raw.calls == [2500]
    assert _records_session("not json").fill_queries.fact_records(1.0) == {
        "ok": False,
        "error": "unparseable backend reply",
    }


# --- A4: the interactive check --------------------------------------------------------------------


def test_every_interactive_check_answers_as_specified_in_every_mode() -> None:
    _assert_modes("checked", CHECKED, CHECKED_FAILED_AT)
    _assert_modes("hammer", HAMMER, {})


def test_no_interactive_answer_names_an_assumption_or_may_rest_on() -> None:
    got = list(answers("checked").values()) + list(answers("hammer").values())
    assert got and not [
        a for modes in got for a in modes.values() if "may_rest_on" in a or "assumption " in a
    ]


def test_the_fill_hammer_leaves_out_the_sorried_facts() -> None:
    """A6: sorry_fact_override on the oracle walk (a fact whose record holds skip_proof), the
    same in every mode."""
    _assert_modes("del", DEL, {})


def test_keep_is_gone() -> None:
    """The FILL helper's request (4): `keep` is dead under design A (a proved target still holds
    its `sorry` in the job's document, so a proof that uses it reads skip_proof anyway); the fill
    hammer's `del:` leaves out every sorried fact. No `keep` from the ML files to the Python
    wrapper."""
    ml = all_ml()
    assert not re.search(r"\bkeep\b|\bkept\b", ml), "the ML files"
    for rel in (
        "server/repl/src/main/scala/repl/document/document_utils.scala",
        "server/repl/src/main/scala/repl/document/repl_session.scala",
        "server/repl/src/main/scala/repl/document/backend_file_ops.scala",
        "server/app/gateway/repl_backend_gateway.py",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"\bkeep: |, keep\)|`keep`", text), rel
    import inspect  # pylint: disable=import-outside-toplevel

    from server.app.fill.fill_queries import FillQueries  # pylint: disable=import-outside-toplevel

    assert "keep" not in inspect.signature(FillQueries.sledgehammer_at_command).parameters


def test_the_interactive_wrap_follows_the_check() -> None:
    """Each suggestion run at the host itself: ``ok`` exactly when the check read it (clean,
    rests_on_sorry, or could not be read), ``failed`` with Isabelle's line exactly when the check
    says unchecked with that line."""
    checked, wraps = answers("checked"), answers("wrap checked")
    assert wraps and set(checked) == set(wraps)
    for label, modes in wraps.items():
        for mode, wrap in modes.items():
            if wrap.startswith("document stops:"):
                assert checked[label][mode] == wrap
                continue
            verdicts = checked[label][mode].split(" | ")
            directs = wrap.split(" | ")
            assert len(verdicts) == len(directs)
            for verdict, direct in zip(verdicts, directs):
                kind, _, why = verdict.partition("=")
                if direct.startswith("ok "):
                    assert kind in ("clean", "rests_on_sorry") or why.startswith(
                        "could not be read: "
                    ), (label, verdict)
                else:
                    assert kind == "unchecked" and direct.startswith("failed: "), (
                        label,
                        verdict,
                        direct,
                    )
                    assert why.split(" ")[0] == direct[len("failed: ") :].split(" ")[0], (
                        label,
                        verdict,
                        direct,
                    )


# --- A6: the old detection is gone ----------------------------------------------------------------

#: every function and value of the fifth round's detection the new design does not use, in the ML
#: files (A6, owner: "all the code for old unused detections are all removed")
REMOVED_ML = (
    "enclosing_goals",
    "climb_step",
    "close_with_probe",
    "probe_name",
    "goal_nodes",
    "case_instance",
    "states_case_premise",
    "shown_premises",
    "subgoal_hyps",
    "rulified",
    "block_levels",
    "block_contexts",
    "assumption_fact",
    "parallel_node",
    "node_holds",
    "node_statement",
    "link_of",
    "join_link",
    "Parallel",
    "no_rests",
    "no_rests_in",
    "merge_rests",
    "may_line",
    "may_kind",
    "prior_line",
    "hyp_line",
    "hyp_mark",
    "is_assumption",
    "assm_mark",
    "mark_locals",
    "local_mark",
    "culprit_line",
    "culprit_name",
    "culprit_names",
    "sorry_culprits",
    "statement_names",
    "check_proof",
    "fill_check_v5",
    "checked_methods_v5",
    "failed_mark",
    "not_failed",
    "sorry_parts",
    "sorry_walker",
    "walker_of",
    "walk_of",
    "body_parts",
    "generator_node",
    "generator_heads",
    "is_sorry_oracle",
    "eq_lhs_head",
    "local_key",
    "closing",
    "finished",
    "goal_of",
    "Known limits: the ONE list",
)
#: the old answers' words, in every file of the SORRY helper (the others are the FILL and MCP
#: helpers')
REMOVED_WORDS = (
    "may_rest_on",
    "sorry_hyp",
    "sorry_local",
    "sorry_unnamed",
    "proves_local",
    "prior=",
    "ips_assm",
    "ips_local",
    "ips_hyp",
    "ips_probe",
    "assumptions",
)
MINE = (
    *(str(f.relative_to(ROOT)) for f in ml_files()),
    "server/repl/src/main/scala/repl/document/document_utils.scala",
    "server/repl/src/main/scala/repl/document/repl_session.scala",
    "server/repl/src/main/scala/repl/document/backend_file_ops.scala",
    "server/repl/src/main/scala/repl/queries/backend_probes.scala",
    "server/app/api/v1/routes/automation.py",
    "server/app/api/v1/routes/positional.py",
    "server/app/api/v1/schemas/automation_models.py",
    "server/app/smallstep/success_checker.py",
    "server/app/automation/sledgehammer_results.py",
)


def _left(text: str, names: Tuple[str, ...]) -> List[str]:
    return [n for n in names if re.search(r"(?<![\w])" + re.escape(n) + r"(?![\w])", text)]


def test_the_old_detection_is_gone() -> None:
    # every ML file but the strict mode's own checks (IPS_Strict.ML keeps its own
    # `generator_heads`, quickcheck's generator equations; it never held the sorry check)
    assert not _left(
        "\n".join(f.read_text(encoding="utf-8") for f in ml_files() if f.name != "IPS_Strict.ML"),
        REMOVED_ML,
    )
    for rel in MINE:
        assert not _left((ROOT / rel).read_text(encoding="utf-8"), REMOVED_WORDS), rel
    # the FILL helper's request (5): the fifth round's interactive names are gone with their users
    # (success_checker's sledgehammer half is automation/sledgehammer_results.py since step 5)
    from server.app.automation import sledgehammer_results  # pylint: disable=import-outside-toplevel
    from server.app.smallstep import success_checker  # pylint: disable=import-outside-toplevel

    for module in (success_checker, sledgehammer_results):
        for name in ("UNNAMED_ASSUMPTION", "may_reason", "sledgehammer_may_rest_on"):
            assert not hasattr(module, name), (module.__name__, name)
    for rel in (
        "tests/fixtures/fill_check_walk.txt",
        "tests/ml_harness/fill_check_harness.ML",
        "tests/ml_harness/Fill_Check_Harness.thy",
        "tests/test_fill_check_walk.py",
    ):
        assert not (ROOT / rel).exists(), rel
    runner = (ROOT / "tests/ml_harness/run_in_container.sh").read_text(encoding="utf-8")
    assert "Fill_Check_Harness" not in runner and "fill_check_walk" not in runner


def test_the_sorry_check_points_to_the_one_known_limits_list() -> None:
    """CONTRACT §5: the known limits are one list, client/fill_limits.py; the ML files only
    point."""
    assert (
        "Known limits: one list, client/fill_limits.py (FILL_CHECK_LIMITS)."
        in SORRY_ML.read_text(encoding="utf-8")
    )
    ml = all_ml()
    assert "(11)" not in ml and "Not seen (a proof that rests on sorry may read proved)" not in ml


# --- seventh round D4: the names a statement binds, Isabelle's own grammar ------------------------

#: IPS_Strict.goal_names on each source (sorry_check_lemmas.ML `statement_sources`): a head
#: binding, a `shows` conclusion's bindings, none for an unnamed statement (`lemma "": …` too) or a
#: source that is no statement
STATEMENT_NAMES = "0:fa | 1: | 2: | 3:t | 4:a,b | 5:c | 6:s | 7:d | 8:p_1' | 9:"


def test_the_names_a_statement_binds_are_isabelles_grammar_in_every_mode() -> None:
    got = answers("statement")
    assert set(got) == {"names of statement sources"}
    assert got["names of statement sources"] == {m: STATEMENT_NAMES for m in MODES}
