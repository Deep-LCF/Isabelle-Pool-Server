"""Test gaps of the sorry rule (fourth fix round A7; SORRY5-7).

- The reviewer's gap tests (``r5audit_SORRY/snap/tests/test_r5audit_sorry_gaps.py``), copied: each
  asserts the correct behaviour and kills a mutant that survived the third round's tests (A2-8,
  A3-2; ``r5audit_SORRY/mutants_gap.txt``). A3-7 (the second load's re-read) went with the re-read
  (design A of the replacement round, owner 2026-11-24).
"""
from __future__ import annotations

import asyncio

from server.app.services import fill_final, fill_splits
from server.app.services import fill_sorries as fs
from tests import test_isolation_round as tir
from tests.test_round2_fixes3_a5 import SPLIT_AGAIN, SPLIT_CMDS, SPLIT_TEXT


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
