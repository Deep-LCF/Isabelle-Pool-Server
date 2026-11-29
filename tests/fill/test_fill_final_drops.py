"""Third fix round A5, kept under design A of the replacement round (owner, 2026-11-24): the
mutants that survived the re-audit (FILL4-10) each fail a test, and the final load keeps the words
the LSP MCP reads (the main builder's contract note).

- F12 (``_reclose_splits`` does nothing): a split leaf the final load drops;
- F13 (no poisoned discard in the final load's handler): a load that poisons the session;
- F1, F2, F8, S2: ``tests/test_round2_fixes3_a4.py``.

The third round's gap tests of the final re-read (A3d, A3e) and of the chain drop (FILL4-9) went
with those rules.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

from server.app.errors import SessionPoisoned
from server.app.fill import fill_final, fill_splits
from server.app.fill import fill_sorries as fs
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_end_record import _GoneMgr, _register, _until
from tests.fill.test_fill_final import _ans, _chain
from tests.fill.test_fill_sorry_check import _CheckSess, _hammer

C = tir._cmd  # pylint: disable=protected-access


TERMINAL = ("done", "cancelled", "error")


# --- F12: a split leaf the final load drops closes its split again ---------------------------------

SPLIT_TEXT = 'lemma a: "A & B" sorry\nlemma d: "D" sorry\n'


SPLIT_CMDS = [C(0, "lemma", 1), C(1, "sorry", 1, 22), C(2, "lemma", 2), C(3, "sorry", 2, 14)]


#: patched_text: the skeleton with both leaves proved, then d's proof; leaf 2's proof fails there
SPLIT_LOADED = {
    "success": False,
    "commands": [
        C(0, "lemma", 1),
        C(1, "apply", 1, 22),
        C(2, "subgoal", 2),
        C(3, "by", 2, 9),
        C(4, "subgoal", 3),
        C(5, "using", 3, 9),
        dict(
            C(6, "by", 3, 17),
            status="failed",
            messages=[{"sev": "error", "text": "Failed to finish proof"}],
        ),
        C(7, "done", 4),
        C(8, "lemma", 5),
        C(9, "by", 5, 14),
    ],
}


#: the second load: leaf 2 back to ``subgoal sorry``
SPLIT_AGAIN = {
    "success": True,
    "commands": [
        C(0, "lemma", 1),
        C(1, "apply", 1, 22),
        C(2, "subgoal", 2),
        C(3, "by", 2, 9),
        C(4, "subgoal", 3),
        C(5, "sorry", 3, 9),
        C(6, "done", 4),
        C(7, "lemma", 5),
        C(8, "by", 5, 14),
    ],
}


def test_f12_a_split_leaf_dropped_by_the_final_load_closes_its_split_again() -> None:
    job = fs.FillJob(
        session_id="s",
        text=SPLIT_TEXT,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(SPLIT_CMDS),
    )
    split, d = job.results
    leaves = [
        fs.TargetResult(
            target=fs.SorryTarget(
                index=10 + i,
                host_index=9 + i,
                line=2 + i,
                node_line=3 + i,
                col=9,
                end_col=14,
                host_kind="subgoal",
            )
        )
        for i in range(2)
    ]
    leaves[0].outcome, leaves[0].replacement = "proved", "by simp"
    leaves[1].outcome, leaves[1].replacement = "proved", "using d by simp"
    split.stage, split.split_k = fill_splits.STAGE_SPLIT, 2
    job.leaf_results, job.leaves_by_split = leaves, {split.target.index: leaves}
    job.splits_closed = True
    fill_splits.finish_split(split, fill_splits.methods_of(split, leaves), None)
    d.outcome, d.replacement = "proved", "by simp"
    assert split.outcome == "proved" and "using d by simp" in job.to_dict()["patched_text"]

    from tests.fill.test_fill_row_model import Sess  # pylint: disable=import-outside-toplevel

    sess = Sess({}, [SPLIT_LOADED, SPLIT_AGAIN])
    asyncio.run(fill_final.run(tir._FMgr().fill, job, sess))  # pylint: disable=protected-access
    body = job.to_dict()
    assert leaves[1].outcome == "error" and leaves[1].confirmed is False
    assert "Failed to finish proof" in str(leaves[1].reason)
    assert split.outcome == fill_splits.OUTCOME_SPLIT and split.split_proved == 1
    assert (
        "using d by simp" not in job.patched_text()[0] and "subgoal sorry" in job.patched_text()[0]
    )
    assert body["results"][0]["outcome"] == "split" and body["final_check"]["loads"] == 2
    assert (d.outcome, d.confirmed) == ("proved", True)


# --- F13: the final load poisons the session -------------------------------------------------------


def test_f13_a_load_that_poisons_the_session_discards_it_and_confirms_nothing() -> None:
    """A Py4J network error in the final load reaches the memory hooks, which discard the session
    (SRV-28): nothing is confirmed, and the 404 record says so."""
    sess = _chain()
    plain = sess.load_document

    def load(text: str, *a: Any, **k: Any) -> Any:
        if sess.loads:  # the final load (the job starts on its commands: no POST load)
            raise SessionPoisoned("a Py4J network error during the final load (stand-in)")
        return plain(text, *a, **k)

    sess.load_document = load  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = _GoneMgr()
        _register(mgr, sess)
        sess.loads.append(0.0)  # the POST's load, done before the job
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    gone = mgr.missing(sess.session_id, "L")
    assert "session_poisoned" in str(gone)
    snap = gone.extra()["fill_job"]
    assert [(r["outcome"], r["confirmed"]) for r in snap["results"]] == [("proved", None)] * 3
    assert snap["final_check"]["status"] in ("not_confirmed", "not_run")
    assert job.ended.is_set() and job.status == "error"


# --- the words the LSP MCP reads (the main builder's contract note) ---------------------------------


def test_a_final_load_out_of_memory_says_ran_out_of_memory() -> None:
    from tests.fill.test_fill_final_load_rules import _CriticalMgr, _OomSess  # pylint: disable=import-outside-toplevel

    sess = _OomSess(
        {(0, "by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=_hammer({}),
    )

    async def go() -> Any:
        job = tir._start(_CriticalMgr(), sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body: Dict[str, Any] = asyncio.run(go()).to_dict()
    assert "ran out of memory" in body["final_check"]["reason"]
    assert body["final_check"]["cause"] == "memory_error"


# Test gaps of the sorry rule (fourth fix round A7; SORRY5-7).
#
# - The reviewer's gap tests (``r5audit_SORRY/snap/tests/test_r5audit_sorry_gaps.py``), copied: each
#   asserts the correct behaviour and kills a mutant that survived the third round's tests (A2-8,
#   A3-2; ``r5audit_SORRY/mutants_gap.txt``). A3-7 (the second load's re-read) went with the re-read
#   (design A of the replacement round, owner 2026-11-24).

# --- A3-2: a split row is not checked as a whole in the final check ---------------------------------


def test_gap_a3_2_a_split_row_with_an_unproved_leaf_keeps_its_proved_leaf() -> None:
    """A split whose leaf 2 stays `subgoal sorry`: its skeleton holds that sorry by design. The
    final load accepts the skeleton and its proved leaf (kills A3-2: the split loses its proved
    leaf)."""
    job = fs.FillJob(
        session_id="s",
        text=SPLIT_TEXT,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(SPLIT_CMDS),
    )
    split, d = job.results
    leaves = [
        fs.TargetResult(
            target=fs.SorryTarget(
                index=10 + i,
                host_index=9 + i,
                line=2 + i,
                node_line=3 + i,
                col=9,
                end_col=14,
                host_kind="subgoal",
            )
        )
        for i in range(2)
    ]
    leaves[0].outcome, leaves[0].replacement = "proved", "by simp"
    split.stage, split.split_k = fill_splits.STAGE_SPLIT, 2
    job.leaf_results, job.leaves_by_split = leaves, {split.target.index: leaves}
    job.splits_closed = True
    fill_splits.finish_split(split, fill_splits.methods_of(split, leaves), None)
    d.outcome, d.replacement = "proved", "by simp"
    assert split.outcome == fill_splits.OUTCOME_SPLIT and "subgoal sorry" in job.patched_text()[0]

    sess = tir._FSess(reload_report=SPLIT_AGAIN)  # pylint: disable=protected-access
    asyncio.run(fill_final.run(tir._FMgr().fill, job, sess))  # pylint: disable=protected-access
    assert split.outcome == fill_splits.OUTCOME_SPLIT and split.replacement is not None
    assert leaves[0].outcome == "proved" and "by simp" in job.patched_text()[0]
    assert (
        job.final_check["status"] == "confirmed"
        and split.confirmed is True
        and leaves[0].confirmed is True
    )
