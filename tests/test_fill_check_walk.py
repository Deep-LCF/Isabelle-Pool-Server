"""The fill check's ML walk, as recorded (second fix round A1, A6: mutants M15, M16 of the re-audit).

The host has no Isabelle, so the walk's answers are recorded: ``tests/ml_harness/run_in_container.sh
--record`` runs ``Repl.fill_check`` / ``Repl.sorry_culprits`` (server/repl/src/ml/REPL.ML) on fixed
theory bodies in the local container (``isabelle process_theories`` on the HOL heap, no build)
and writes ``tests/fixtures/fill_check_walk.txt`` with the sha256 of the REPL.ML it ran. This test
fails when REPL.ML changed since the record (rerun the harness) and checks what the walk answered:
- SORRY3-2: a proof that uses a fact of ``obtain … sorry`` rests on it (``sorry_hyp``); one that
  does not use it is clean, and the obtain is what the lemma still rests on (``prior``);
- SORRY3-4: a proof that ``instance … sorry`` makes ``simp``-provable rests on the arity;
- SORRY3-1: the host goal's own sorry lemma is not the proof's, but a reuse of it is; a new
  unnamed sorry is not hidden by an earlier unnamed one;
- the earlier E4 cases (M2, a ``[simp]`` sorry lemma, local facts, clean proofs).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/fill_check_walk.txt"
REPL_ML = ROOT / "server/repl/src/ml/REPL.ML"


def _record() -> Dict[str, str]:
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    out: Dict[str, str] = {}
    for line in lines[1:]:
        if line.startswith("CASE "):
            label, _, answer = line[len("CASE "):].partition(" => ")
            out[label] = answer
    return out


def test_the_record_is_of_the_current_repl_ml():
    head = FIXTURE.read_text(encoding="utf-8").splitlines()[0]
    sha = hashlib.sha256(REPL_ML.read_bytes()).hexdigest()
    assert head == f"# REPL.ML sha256 {sha}", (
        "REPL.ML changed since tests/fixtures/fill_check_walk.txt was recorded: rerun "
        "tests/ml_harness/run_in_container.sh --record in the local container")


def test_an_obtained_fact_a_proof_uses_rests_on_the_obtain_s_sorry():
    rec = _record()
    for label in ("SORRY3-2 obtain: show using hk, by blast", "SORRY3-2 obtain: the proof uses hk itself"):
        assert rec[label].startswith("sorry_hyp=hk\tline:7\t?\t?"), rec[label]
        assert "check=ok" not in rec[label]
    assert rec["tip SORRY3-2 obtain: by blast"].startswith("ips_hyp:hk")  # an assumption (A2)
    assert rec["obtain: unnamed obtained fact, chained"].startswith("sorry_hyp=\t\t?\t?")
    # a clean proof of the obtain that rests on a sorry lemma: that lemma is named
    assert "sorry_hyp=hk\tline:7\tScratch.m2_false\tm2_false" in rec[
        "obtain: a clean proof of the obtain that uses m2_false"]
    # a proof that does not use the obtained fact is clean; the lemma still rests on the obtain
    assert rec["obtain: a proof that does not use the obtained fact"] == "check=ok | prior=an unnamed sorry"
    # the obtain's own target stores the fact: the job credits it to that target
    assert rec["statement names of an obtain host"].startswith("proves_local=hk\tline:7")


def test_an_instance_sorry_enters_the_closed_theorem():
    rec = _record()
    for how in ("by simp", "by (rule add.commute)", "apply (rule add.commute) done", "by (fact add.commute)",
                "an Isar proof"):
        assert "sorry=Scratch.arity_ab_semigroup_add_foo" in rec[f"SORRY3-4 instance sorry, {how}"], how
    assert rec["tip SORRY3-4 instance sorry, by simp"] == "Scratch.arity_ab_semigroup_add_foo"


def test_the_host_goal_s_prior_is_not_the_proof_s_but_a_reuse_is():
    rec = _record()
    assert "sorry=Scratch.b\tb" in rec["SORRY3-1b reuse of the host's sorry lemma"]
    assert rec["SORRY3-1b a clean proof after a sorry lemma's step"].endswith("check=ok | prior=b2")
    assert rec["SORRY3-1a after a subgoal sorry sibling"].endswith("check=ok | prior=an unnamed sorry")
    assert "sorry_unnamed=1" in rec["SORRY3-1c a new unnamed [simp] sorry fact after a subgoal sorry"]
    # a schematic host goal cannot be assumed: when it already rests on sorry the check cannot
    # tell what the proof itself uses, and says so (A3, Q2 (ii)); a clean one is walked
    assert "error=the host goal has schematic variables and already rests on sorry" in rec["schematic goal"]
    assert "sorry=Scratch.m2_false" in rec["schematic goal, the proof uses m2_false"]
    assert rec["schematic goal with a clean prior"].endswith("check=ok")


def test_sorry4_3b_a_consider_case_fact_rests_on_the_consider_s_sorry_and_prior_names_it():
    """Third fix round A3 (SORRY4-3 (b); owner decision 4): a ``consider … sorry`` rule enters
    the enclosing goal at ``proof cases``; ``prior`` walks every goal on the proof stack, so it
    names it, and the case fact a proof uses rests on it, as an obtain's fact does."""
    rec = _record()
    assert rec["consider sorry, case a, using a"] == "sorry_hyp=a\tline:10\t?\t? | prior=an unnamed sorry"
    assert rec["tip consider sorry, case a, using a"].startswith("ips_hyp:a\tline:10")
    # a proof that does not use the case fact is clean; the lemma still rests on the consider
    assert rec["consider sorry, case b, a proof that does not use the case fact"] == \
        "check=ok | prior=an unnamed sorry"
    assert rec["consider proved, case a, using a"] == "check=ok"


def test_sorry4_3b_every_enclosing_goal_is_in_prior_and_a_sibling_s_sorry_is_not_the_proof_s():
    """A ``using`` fact and an induction rule enter an enclosing goal: ``prior`` names them. An
    earlier sibling case's ``sorry`` is in the enclosing goal too, but a later case's fact does
    not rest on it (only a rule's case premise does)."""
    rec = _record()
    assert rec["using a sorry lemma, proof -"] == "check=ok | prior=m2_false"
    assert rec["induct, a sorry base case, the step uses its hypothesis"] == "check=ok | prior=an unnamed sorry"
    assert rec["a sorry induction rule, the step uses its hypothesis"] == (
        "sorry_hyp=2\tline:10\tScratch.my_ind\tmy_ind | prior=my_ind")


def test_the_earlier_cases_keep_their_answers():
    rec = _record()
    assert rec["M2 using m2_false by auto"] == "proves=Scratch.t1\tt1 | sorry=Scratch.m2_false\tm2_false"
    assert rec["simp-sorry by auto"] == "proves=Scratch.t2\tt2 | sorry=Scratch.bad\tbad"
    assert rec["ok rev"] == "proves=Scratch.t3\tt3 | check=ok"
    assert rec["local using h1"] == "sorry_local=h1\tline:8"
    assert rec["local using p ok"] == "check=ok"
    assert rec["subgoal leaf with premises"] == "check=ok"
    assert rec["SORRY3-3a unnamed have then show"] == "sorry_unnamed=1"
