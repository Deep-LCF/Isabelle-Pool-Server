"""Test gaps of the sorry rule (fourth fix round A7; SORRY5-7).

- The reviewer's gap tests (``r5audit_SORRY/snap/tests/test_r5audit_sorry_gaps.py``), copied: each
  asserts the correct behaviour and kills a mutant that survived the third round's tests (A2-8,
  A3-2, A3-7; ``r5audit_SORRY/mutants_gap.txt``).
- The six lines of the offline record that no test asserted (SORRY5-7; the re-audit's 3.4): a
  change of the walk that alters one of them now fails a test after the record is made again.
"""
from __future__ import annotations

import asyncio
from typing import Any

from server.app.services import fill_final, fill_splits
from server.app.services import fill_sorries as fs
from server.app.services import success_checker as sc
from tests import test_isolation_round as tir
from tests.test_fill_check_walk import _record
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_fill_sorry_fix2 import _ans
from tests.test_round2_fixes3_a5 import SPLIT_CMDS, SPLIT_LOADED, SPLIT_TEXT

C = tir._cmd  # pylint: disable=protected-access


# --- the six record lines --------------------------------------------------------------------------

def test_sorry5_7_the_record_lines_no_test_asserted() -> None:
    rec = _record()
    # a clean proof that uses a clean lemma, and a clean apply chain: nothing to name
    assert rec["ok using good"] == "proves=Scratch.t3b\tt3b | check=ok"
    assert rec["apply chain ok"] == "proves=Scratch.t6\tt6 | check=ok"
    # an Isar proof whose inner `have` uses a sorry lemma: the closed theorem names it
    assert rec["isar proof resting on m2_false"] == "proves=Scratch.t1\tt1 | sorry=Scratch.m2_false\tm2_false"
    # the known limit: a plain assumption at an `obtain … sorry`'s level is not told apart
    assert rec["obtain + assume at one level: the plain assumption is not told apart"] == (
        "sorry_hyp=p\tline:7\t?\t? | prior=an unnamed sorry")
    # an unnamed `have … sorry` reached through `moreover`/`ultimately` (the calculation)
    assert rec["SORRY3-3 calculation"] == "sorry_unnamed=1"
    # the interactive check does not run a proof that ends with `qed <method>`: unchecked
    assert rec["checked a last qed with a method is not checked"] == (
        "unchecked=cannot check a proof that ends with `qed <method>`\tqed simp")


# --- A2-8: an assumption with no name is an assumption, not a lemma ----------------------------------

def test_gap_a2_8_an_unnamed_assumption_is_listed_as_an_assumption() -> None:
    lines = ["Try this: by blast (1 ms)", "outcome=some", "rests_on_sorry=an assumption with no name\tby blast"]
    row = sc.sledgehammer_resting(lines)[0]
    assert row["lemmas"] == [] and row["assumptions"] == ["an assumption with no name"]


# --- A3-2: a split row is not checked as a whole in the final check ---------------------------------

class _SplitFinal(tir._FSess):  # pylint: disable=protected-access
    """Isabelle's answer for a text that still holds a leaf's `subgoal sorry`: it rests on it."""

    def __init__(self) -> None:
        super().__init__(reload_report=SPLIT_LOADED)
        self.texts: list = []

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        self.texts.append(text)
        return _ans(unnamed=True) if "sorry" in text else _ans()


def test_gap_a3_2_a_split_row_with_an_unproved_leaf_keeps_its_proved_leaf() -> None:
    """A split whose leaf 2 stays `subgoal sorry`: its skeleton holds that sorry by design. The
    final check re-reads the leaves, never the skeleton as a proof (kills A3-2: the skeleton's
    own check finds the leaf's sorry and the split loses its proved leaf)."""
    job = fs.FillJob(session_id="s", text=SPLIT_TEXT, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(SPLIT_CMDS))
    split, d = job.results
    leaves = [fs.TargetResult(target=fs.SorryTarget(index=10 + i, host_index=9 + i, line=2 + i, node_line=3 + i,
                                                    col=9, end_col=14, host_kind="subgoal")) for i in range(2)]
    leaves[0].outcome, leaves[0].replacement = "proved", "by simp"
    split.stage, split.split_k = fill_splits.STAGE_SPLIT, 2
    job.leaf_results, job.leaves_by_split = leaves, {split.target.index: leaves}
    job.splits_closed = True
    fill_splits.finish_split(split, fill_splits.methods_of(split, leaves), None)
    d.outcome, d.replacement = "proved", "by simp"
    assert split.outcome == fill_splits.OUTCOME_SPLIT and "subgoal sorry" in job.patched_text()[0]

    sess = _SplitFinal()
    asyncio.run(fill_final.run(tir._FMgr(), job, sess))  # pylint: disable=protected-access
    assert split.outcome == fill_splits.OUTCOME_SPLIT and split.replacement is not None
    assert leaves[0].outcome == "proved" and "by simp" in job.patched_text()[0]
    assert job.final_check["status"] == "confirmed"


# --- A3-7: the second load re-reads the kept rows too -----------------------------------------------

A3TEXT = 'lemma a3: "(1::nat) = 1 & True"\n  apply (rule conjI)\n  subgoal sorry\n  sorry\n'
A3CMDS = [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3), C(3, "sorry", 3, 11), C(4, "sorry", 4, 3)]
A3PATCHED = {"success": True, "commands": [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3),
                                          C(3, "by", 3, 11), C(4, "by", 4, 3)]}


class _TwoLoads(_CheckSess):
    """Load 1: t1's proof now rests on x (dropped); load 2: t1's sorry is back, so t2's lemma
    rests on it again (its prior)."""

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        if self.pass2 and index == 2:
            return _ans(rests=["x"])
        if self.pass2 and index == 3:
            return _ans(proves=["a3"], prior=["an unnamed sorry"] if len(self.loads) >= 2 else [])
        return super().fill_check_at_command(index, text, check_s)


def test_gap_a3_7_the_second_load_reads_lemma_rests_on_again() -> None:
    """t1 is dropped by the first final load; in the second load's text t1's sorry is back, and
    t2's lemma rests on it: `lemma_rests_on` says so (kills A3-7: t2 keeps the first load's [])."""
    sess = _TwoLoads({(2, "by simp"): _ans(), (3, "by simp"): _ans(proves=["a3"])},
                     probes={2: dict(tir.ATOM, try0="by simp"), 3: dict(tir.ATOM, try0="by simp")},
                     hammer=_hammer({}), reload_report=A3PATCHED)
    body = _run_job(sess, A3TEXT, A3CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert len(sess.loads) == 2
    assert t1["outcome"] == "rests_on_sorry" and t2["outcome"] == "proved"
    assert t2["lemma_rests_on"] == ["an unnamed sorry"]
