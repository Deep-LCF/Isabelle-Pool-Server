"""The fifth re-audit's FILL and FILLEND Lows whose code is still there after design A (round 2
fixes6 C3; ``claude-work/2026-11-24-review-round2-fixes5/FILL.md``, ``FILLEND.md``).

- FILL7-2: a split closed again by the final load named the load as why a leaf skipped for its own
  reason (a busy session, an outdated snapshot) was not tried. It now says each untried leaf says
  why, and adds why the load took a leaf's proof.
- FILL7-4 (a): the discard's record cut a pending leaf but left its split row's ``cut_by`` null.
- FILL7-4 (b), FILLEND7-3: the record of a discard during the final load said ``loads: 0``.
- FILL7-5: the ``cut_by`` setters no test held (the reviewer's surviving mutants C3-m5, m9, m10,
  m10b, m12, m17, m18, m19, m20, m21).

FILL7-1 (the cut final re-read's ``held``), FILL7-3 (an unsupported candidate) and FILL7-6 (a split
whose leaves a cut re-read dropped) went with the code design A removed.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from typing import Any, Dict

from server.app.automation.sledgehammer_slots import SlotWaitExpired
from server.app.fill import fill_cuts, fill_final, fill_results, fill_rows, fill_splits
from server.app.fill import fill_sorries as fs
from server.app.fill.fill_ends import CheckCause, StoppedBy
from tests.fill import test_fill_isolation as tir
from tests.fill import test_fill_row_model as a3
from tests.fill.test_fill_isolation import FakeClock

C = tir._cmd  # pylint: disable=protected-access
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
BUSY = "session busy: another operation held it"


def _split_job(leaf2_reason: Any = None) -> Any:
    """lemma c: "C & D", split into 2 leaves: leaf 1 proved (``by simp``), leaf 2 not tried."""
    job = fs.FillJob(
        session_id="s",
        text='lemma c: "C & D" sorry\n',
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets([C(0, "lemma", 1), C(1, "sorry", 1, 18)]),
    )
    t = job.results[0]
    t.stage, t.split_k, t.shape = fill_splits.STAGE_SPLIT, 2, "conj"
    leaves = [
        fs.TargetResult(
            target=fs.SorryTarget(
                index=3 + 2 * i,
                host_index=2 + 2 * i,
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
    leaves[1].reason = leaf2_reason
    job.leaf_results, job.leaves_by_split = leaves, {t.target.index: leaves}
    return job, t, leaves


#: the final load of _split_job's patched_text: leaf 1's proof fails there; then the text again,
#: the split reverted to its sorry
REJECT_LEAF1 = {
    "success": False,
    "commands": [
        a3.cmd(0, "lemma", 1),
        a3.cmd(1, "apply", 1, 18),
        a3.cmd(2, "subgoal", 2),
        a3.cmd(3, "by", 2, 9, "failed", "Failed to apply proof method"),
        a3.cmd(4, "subgoal", 3),
        a3.cmd(5, "sorry", 3, 9),
        a3.cmd(6, "done", 4),
    ],
}
AGAIN = {"success": True, "commands": [a3.cmd(0, "lemma", 1), a3.cmd(1, "sorry", 1, 18)]}


# --- FILL7-2 --------------------------------------------------------------------------------------


def test_fill7_2_a_split_closed_again_names_its_leaves_own_reasons_not_the_load() -> None:
    job, t, leaves = _split_job(BUSY)
    fill_splits.close_split(
        t, leaves, fill_splits.methods_of(t, leaves), None
    )  # the pass ended uncut
    assert t.reason == "split into 2 leaves, 1 proved" and t.cut_by is None
    asyncio.run(fill_final.run(tir._FMgr().fill, job, a3.Sess({}, [REJECT_LEAF1, AGAIN])))  # pylint: disable=protected-access
    assert "not tried (the final load" not in t.reason, t.reason
    assert "1 not tried (each untried leaf says why)" in t.reason, t.reason
    assert t.reason.endswith("; the final load rejected a leaf's proof"), t.reason
    assert leaves[1].reason == BUSY and leaves[0].outcome == "error"


# --- FILL7-4 (a), (b); FILLEND7-3 -----------------------------------------------------------------


def test_fill7_4a_the_discard_record_gives_a_split_the_end_word_of_the_leaf_it_cut() -> None:
    job, t, leaves = _split_job()
    t.outcome, t.replacement = "split", fill_splits.split_with_leaves(2, ["by simp", None])
    leaves[1].outcome = "skipped"
    job.status = "running"
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    row = record["results"][0]
    assert row["cut_by"] == "session_lost"
    assert [(lr["tried"], lr["cut_by"]) for lr in row["leaves"]] == [
        (True, None),
        (False, "session_lost"),
    ]


def test_fill7_4a_a_split_with_no_leaf_cut_in_the_record_keeps_its_word() -> None:
    job, t, leaves = _split_job()
    t.outcome, t.replacement = "split", fill_splits.split_with_leaves(2, ["by simp", None])
    leaves[1].outcome = "none"  # tried
    job.status = "running"
    row = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")["results"][0]
    assert row["cut_by"] is None


def test_fill7_4b_fillend7_3_the_record_of_a_discard_during_the_final_load_counts_its_loads() -> (
    None
):
    job = fs.FillJob(
        session_id="s",
        text=a3.TWO,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(a3.TWO_CMDS),
    )
    job.status, job.final_phase, job.final_loads = "running", True, 2
    assert fill_final.provisional(job)["loads"] == 2  # type: ignore[index]
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    assert (record["final_check"]["status"], record["final_check"]["loads"]) == ("not_confirmed", 2)
    job.final_phase, job.own_memory_error = False, "Run out of store"
    assert fill_final.provisional(job)["loads"] == 2  # type: ignore[index]


# --- FILL7-5: the cut_by setters ------------------------------------------------------------------


class _Parked:
    """Slots whose wait always reaches the job's deadline while parked."""

    async def acquire(self, **_k: Any) -> None:
        raise SlotWaitExpired("memory is critical")

    async def release(self) -> None:
        return None

    def snapshot(self) -> Dict[str, Any]:
        return {}


def test_c3_m5_a_step_parked_past_max_total_s_is_cut_by_it() -> None:
    sess = a3.Sess({}, [], hammer=lambda *_a: NONE)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        mgr.slots = _Parked()
        job = tir._start(mgr, sess, a3.TWO, a3.TWO_CMDS)  # pylint: disable=protected-access
        while job.status not in a3.TERMINAL:
            await asyncio.sleep(0.01)
        return job.to_dict()

    row = asyncio.run(go())["results"][0]
    assert "parked" in row["reason"] and (row["tried"], row["cut_by"]) == (False, "max_total_s")


def test_c3_m9_a_split_the_budget_kept_from_its_pass_is_cut_by_max_total_s() -> None:
    clock = FakeClock()

    def hammer(_s: Any, _i: int, _g: int, _isar: bool) -> Any:
        clock.advance(0.7)  # the hammer step ends past max_total_s: no split pass
        return NONE

    sess = a3.Sess({}, [], probes={0: tir.CONJ}, hammer=hammer)

    async def go() -> Any:
        job = clock.sync(
            tir._start(  # pylint: disable=protected-access
                tir._FMgr(),  # pylint: disable=protected-access
                sess,
                a3.SPLIT,
                a3.SPLIT_CMDS,
                split=True,
                max_total_s=0.5,
            )
        )
        while job.status not in a3.TERMINAL:
            await asyncio.sleep(0.01)
        return job.to_dict()

    with clock:
        row = asyncio.run(go())["results"][0]
    assert sess.loads == [] and row["stage"] == "sledgehammer" and row["cut_by"] == "max_total_s"


def test_c3_m10_a_split_reload_that_failed_cuts_the_split_with_load_failed() -> None:
    class _Fails(a3.Sess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            raise RuntimeError("the reload failed (stand-in)")

    sess = _Fails({}, [], probes={0: tir.CONJ}, hammer=lambda *_a: NONE)
    body = a3.run_job(sess, a3.SPLIT, a3.SPLIT_CMDS, split=True).to_dict()
    assert body["status"] == "error" and body["results"][0]["cut_by"] == "load_failed"


def test_c3_m10b_a_split_reload_out_of_memory_cuts_the_split_with_memory_error() -> None:
    from tests.fill.test_fill_memory import _split_reload  # pylint: disable=import-outside-toplevel

    _sess, job = _split_reload(tir._FMgr())  # pylint: disable=protected-access
    assert job.to_dict()["results"][0]["cut_by"] == "memory_error"


def _done(reply: Dict[str, Any]) -> "concurrent.futures.Future[Any]":
    fut: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut.set_result((reply, None))
    return fut


def _cancelled_job() -> Any:
    job = fs.FillJob(
        session_id="s",
        text=a3.TWO,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(a3.TWO_CMDS),
    )
    job.cancelled, job.stopped_by, job.status = True, StoppedBy.CANCEL, "cancelled"
    fill_cuts.close_rows(job)
    assert [r.cut_by for r in job.results] == [StoppedBy.CANCEL, StoppedBy.CANCEL]
    return job


def test_c3_m12_a_late_try0_proof_clears_the_cancel_word() -> None:
    job = _cancelled_job()
    row = job.results[0]
    fill_results.late_probe(
        job,
        row,
        _done(
            {
                "ok": True,
                "subgoals": 1,
                "goal": "A",
                "try0": "by simp",
                "check": a3.clean(),
                "check_text": "by simp",
            }
        ),
    )
    assert (row.outcome, row.cut_by) == ("proved", None)


def test_c3_m19_a_late_sledgehammer_proof_clears_the_cancel_word() -> None:
    job = _cancelled_job()
    fill_results.late_step(
        job,
        job.targets[1],
        1,
        False,
        _done(
            {
                "found": True,
                "subgoals": 1,
                "results": ["Try this: by simp (1 ms)"],
                "check": a3.clean(),
                "check_text": "by simp",
            }
        ),
    )
    assert (job.results[1].outcome, job.results[1].cut_by) == ("proved", None)


def test_c3_m17_the_final_load_s_reclose_keeps_the_split_s_cut_word() -> None:
    job, t, leaves = _split_job()
    fill_splits.close_split(
        t, leaves, fill_splits.methods_of(t, leaves), "the job was cancelled", StoppedBy.CANCEL
    )
    assert t.cut_by is StoppedBy.CANCEL
    asyncio.run(fill_final.run(tir._FMgr().fill, job, a3.Sess({}, [REJECT_LEAF1, AGAIN])))  # pylint: disable=protected-access
    assert t.cut_by is StoppedBy.CANCEL and "1 not tried (the job was cancelled)" in t.reason


def test_c3_m18_a_split_whose_leaves_are_all_tried_has_no_cut_word() -> None:
    _job, t, leaves = _split_job()
    t.cut_by = StoppedBy.CANCEL  # a word from an earlier close
    leaves[1].outcome = "none"  # its late answer came after the cut
    fill_splits.close_split(
        t, leaves, fill_splits.methods_of(t, leaves), "the job was cancelled", StoppedBy.CANCEL
    )
    assert t.cut_by is None


def test_c3_m20_a_cancel_before_the_split_pass_cuts_the_split_with_cancel() -> None:
    job = fs.FillJob(
        session_id="s",
        text=a3.SPLIT,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(a3.SPLIT_CMDS),
    )
    t = job.results[0]
    t.per_subgoal = [fs.StepResult(1, "none")]
    t.stage, t.outcome, t.replacement, t.split_k = (
        fill_splits.STAGE_SPLIT,
        "split",
        fill_splits.split_skeleton(2),
        2,
    )
    job.cancelled, job.stopped_by = True, StoppedBy.CANCEL
    fill_cuts.close_rows(job)
    assert t.replacement is None and t.cut_by is StoppedBy.CANCEL


def test_c3_m21_a_rows_cut_word_is_the_end_that_stopped_the_job() -> None:
    for by in (StoppedBy.RELEASE, StoppedBy.MEMORY_ERROR):
        job = fs.FillJob(
            session_id="s",
            text=a3.TWO,
            timeout_s=5,
            max_total_s=60.0,
            provers="",
            targets=fs.extract_targets(a3.TWO_CMDS),
        )
        job.cancelled, job.stopped_by = True, by
        job.error = "a memory error stopped the job" if by is StoppedBy.MEMORY_ERROR else None
        fill_cuts.close_rows(job)
        assert [r.cut_by for r in job.results] == [by, by], by
    job.stopped_by = None
    assert fill_cuts.cut_by(job) is CheckCause.JOB_ERROR  # its own error, nobody stopped it


# --- FILLEND7-5's C2-m8: the DELETE's 404 is read for the request's lease -------------------------


def test_c2_m8_the_deletes_404_is_read_for_the_requests_lease_not_the_sessions() -> None:
    """The session object's lease may be another's by the time ``_gone`` reads it (a release and
    a new acquire in between): the 404's record goes to the request's own lease only (J11b)."""
    import contextvars  # pylint: disable=import-outside-toplevel

    from server.app.api.v1.routes import fill as rf  # pylint: disable=import-outside-toplevel
    from server.app.smallstep import session_ops  # pylint: disable=import-outside-toplevel
    from tests.fill.test_fill_end_record import _GoneMgr  # pylint: disable=import-outside-toplevel

    mgr = _GoneMgr()
    sess = tir._FSess()  # pylint: disable=protected-access
    sess.lease_id = "B"  # the next holder's
    mgr.get_session = lambda sid, lease_id=None, require_lease=True: (_ for _ in ()).throw(  # type: ignore
        mgr.missing(sid, lease_id)
    )
    mgr.note_ended(sess.session_id, "its prover died", "A", fill_job={"status": "error"})

    def as_request(lease: str) -> Any:
        session_ops.claim_request(lease, lambda: None)
        return rf._gone(mgr, sess)  # pylint: disable=protected-access

    gone_a = contextvars.copy_context().run(as_request, "A")
    gone_b = contextvars.copy_context().run(as_request, "B")
    assert gone_a is not None and gone_a.extra().get("fill_job") == {"status": "error"}
    assert gone_b is not None and "fill_job" not in gone_b.extra()
