"""Test gaps of the sorry rule (fourth fix round A7; SORRY5-7).

- The reviewer's gap tests (``r5audit_SORRY/snap/tests/test_r5audit_sorry_gaps.py``), copied: each
  asserts the correct behaviour and kills a mutant that survived the third round's tests (A2-8,
  A3-2; ``r5audit_SORRY/mutants_gap.txt``). A3-7 (the second load's re-read) went with the re-read
  (design A of the replacement round, owner 2026-11-24).
- The six lines of the offline record that no test asserted (SORRY5-7; the re-audit's 3.4): a
  change of the walk that alters one of them now fails a test after the record is made again.
"""
from __future__ import annotations

import asyncio

from server.app.services import fill_final, fill_splits
from server.app.services import fill_sorries as fs
from server.app.services import success_checker as sc
from tests import test_isolation_round as tir
from tests.test_fill_check_walk import _record
from tests.test_round2_fixes3_a5 import SPLIT_AGAIN, SPLIT_CMDS, SPLIT_TEXT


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


def test_gap_a3_2_a_split_row_with_an_unproved_leaf_keeps_its_proved_leaf() -> None:
    """A split whose leaf 2 stays `subgoal sorry`: its skeleton holds that sorry by design. The
    final load accepts the skeleton and its proved leaf (kills A3-2: the split loses its proved
    leaf)."""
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

    sess = tir._FSess(reload_report=SPLIT_AGAIN)  # pylint: disable=protected-access
    asyncio.run(fill_final.run(tir._FMgr(), job, sess))  # pylint: disable=protected-access
    assert split.outcome == fill_splits.OUTCOME_SPLIT and split.replacement is not None
    assert leaves[0].outcome == "proved" and "by simp" in job.patched_text()[0]
    assert job.final_check["status"] == "confirmed" and split.confirmed is True and leaves[0].confirmed is True
