"""The fill job's Lows of the fifth fix round (A4): FILL6-2, FILL6-3, FILL6-4, RV6-2, and the test
gaps A1-m4, A2-m3, A2-m5, A5-m3, A6-m1 the reviewer's mutants showed
(``claude-work/2026-11-24-review-round2-fixes4/FILL.md``; scratch tests
``r6audit_FILL/test_fill_r6.py``, inverted here).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Tuple

from server.app.services import fill_final, fill_rows, fill_splits
from server.app.services import fill_sorries as fs
from server.app.services.fill_ends import CheckCause, StoppedBy
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess
from tests.test_fill_sorry_fix2 import _ans, _chain
from tests.test_isolation_round import FakeClock

C = tir._cmd  # pylint: disable=protected-access
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


# --- FILL6-2: per_subgoal masks only the rows that are not proved after a proof was found ---------


def _two_subgoal_job(status: str, outcome: str) -> fs.FillJob:
    job = fs.FillJob(session_id="s", text='lemma a: "A & B" sorry\n', timeout_s=5, max_total_s=60.0,
                     provers="", targets=fs.extract_targets([C(0, "lemma", 1), C(1, "sorry", 1, 18)]))
    row = job.results[0]
    row.subgoals, row.outcome = 2, outcome
    row.per_subgoal = [fs.StepResult(1, "proved", "by simp", ms=10)]
    job.status = status
    return job


def test_fill6_2_a_running_targets_proved_subgoal_keeps_its_method() -> None:
    row = _two_subgoal_job("running", fs.OUTCOME_SKIPPED).to_dict()["results"][0]
    assert row["outcome"] == "pending"
    assert row["per_subgoal"] == [{"i": 1, "outcome": "proved", "method": "by simp", "ms": 10}]


def test_fill6_2b_a_cancelled_targets_proved_subgoal_keeps_its_method() -> None:
    job = _two_subgoal_job("cancelled", fs.OUTCOME_SKIPPED)
    job.results[0].reason = "cancelled before this sorry was tried"
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "skipped"
    assert row["per_subgoal"] == [{"i": 1, "outcome": "proved", "method": "by simp", "ms": 10}]


def test_fill6_2_control_a_row_not_proved_after_a_proof_was_found_still_masks_it() -> None:
    for outcome in ("rests_on_sorry", "error"):
        row = _two_subgoal_job("done", outcome).to_dict()["results"][0]
        assert row["per_subgoal"] == [{"i": 1, "outcome": outcome, "method": None, "ms": 10}], outcome


# --- FILL6-3: a poisoned job's own discard closes the job ------------------------------------------


def test_fill6_3_a_poisoned_jobs_own_discard_closes_the_job(monkeypatch: Any) -> None:
    """A step raises SessionPoisoned: _run_fill's ``except Exception`` discards the session in a
    thread, and the discard (``note_ended`` -> ``cancel_job_nowait``) cancels the job's task on that
    very await. The job is closed as a discard closes it: status ``error``, ``ended`` set, its
    final check settled (nothing to check: ``not_needed``, RV6-2), ``stopped_by: session_lost``."""
    from server.app.errors import SessionPoisoned  # pylint: disable=import-outside-toplevel
    from server.app.services import backend_waits, fill_stages  # pylint: disable=import-outside-toplevel

    async def boom(*_a: Any, **_k: Any) -> None:
        raise SessionPoisoned("py4j network error")

    def discard(_exc: BaseException, session: Any, mgr: Any, _why: str) -> bool:
        mgr.cancel_job_nowait(session.session_id)  # what discard_dead's note_ended does
        time.sleep(0.05)  # the close of the dead session
        return True

    monkeypatch.setattr(fill_stages, "run_pass", boom)
    monkeypatch.setattr(backend_waits, "discard_if_poisoned", discard)
    sess = _CheckSess({})

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        await asyncio.sleep(0.05)
        return job

    job = asyncio.run(go())
    assert job.task.cancelled()
    assert job.status == "error" and job.ended.is_set()
    assert job.final_check is not None and job.final_check["status"] == "not_needed"
    assert job.stopped_by is StoppedBy.SESSION_LOST
    assert all(r.reason for r in job.results)  # every untried row says why


# --- FILL6-4 and A1-m4: a reclosed split keeps its leaves' own "not tried" cause ------------------


def _split_job() -> Tuple[fs.FillJob, Any, List[Any]]:
    """lemma a (t0) proved with depends_on (waits); lemma c (t1) split into 3 leaves: leaf 1 proved
    while t0 waited (depends_on [t0]), leaf 2 tried (none), leaf 3 not tried (the job was
    cancelled)."""
    text = 'lemma a: "A" sorry\nlemma c: "C & D & E" sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "sorry", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 22)]
    job = fs.FillJob(session_id="s", text=text, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(cmds))
    t0, t1 = job.results
    t0.outcome, t0.replacement, t0.depends_on = "proved", "using b by simp", [99]  # waits
    t1.stage, t1.split_k, t1.shape = fill_splits.STAGE_SPLIT, 3, "conj"
    leaves = [fs.TargetResult(target=fs.SorryTarget(index=10 + 2 * i, host_index=9 + 2 * i, line=3 + i,
                                                    node_line=4 + i, col=9, end_col=14, host_kind="subgoal"))
              for i in range(3)]
    leaves[0].outcome, leaves[0].replacement, leaves[0].depends_on = "proved", "by simp", [t0.target.index]
    leaves[1].outcome = "none"
    leaves[2].reason = "the job was cancelled before this leaf was tried"
    job.leaf_results, job.leaves_by_split, job.pass2_waits = leaves, {t1.target.index: leaves}, [t0.target.index]
    job.splits_closed = True
    fill_splits.close_split(t1, leaves, fill_splits.methods_of(t1, leaves), "the job was cancelled")
    return job, t1, leaves


def test_fill6_4_a_reclosed_split_keeps_the_leaves_own_not_tried_cause() -> None:
    job, t1, leaves = _split_job()
    assert t1.reason == "split into 3 leaves, 1 proved; 1 not tried (the job was cancelled)"
    fill_final.skip(job, "the job stopped (cancelled)", CheckCause.RELEASE)
    assert t1.outcome == "none" and t1.replacement is None
    assert "1 not tried (the job was cancelled)" in t1.reason
    assert "not tried (the final check" not in t1.reason
    assert "the final check could not confirm a leaf's proof" in t1.reason  # why leaf 1 lost its proof
    assert leaves[2].reason == "the job was cancelled before this leaf was tried"


# --- RV6-2: a release or a close with nothing to check reads not_needed ---------------------------


def _released(by: StoppedBy, *, proofs: bool) -> Dict[str, Any]:
    """c's step is slow; the end lands while it runs. ``proofs``: a and b are found (a proof to
    check); else no row has a proof."""
    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 4:
            time.sleep(0.3)
        if proofs and i == 2:
            return {"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"]}
        return NONE

    sess = _CheckSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"])},
                      probes={0: dict(tir.ATOM, try0="by simp" if proofs else ""), 2: tir.ATOM, 4: tir.ATOM},
                      hammer=hammer)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        assert await mgr.cancel_job(sess.session_id, sess, final=False, stopped_by=by)
        return job.to_dict()

    return asyncio.run(go())


def test_rv6_2_a_release_a_close_and_the_reap_with_nothing_to_check_read_not_needed() -> None:
    for by in (StoppedBy.RELEASE, StoppedBy.CLOSE, StoppedBy.REAP):
        body = _released(by, proofs=False)
        fc = body["final_check"]
        assert body["stopped_by"] == by.value
        assert (fc["status"], fc["cause"], fc["loads"]) == ("not_needed", None, 0), by
    body = _released(StoppedBy.RELEASE, proofs=True)  # control: a proof to check
    assert (body["final_check"]["status"], body["final_check"]["cause"]) == ("not_run", "release")


def test_rv6_2_a_memory_error_with_nothing_to_check_keeps_its_cause() -> None:
    """The memory word stays: after a memory error no new job is advised (owner Q5)."""
    body = _released(StoppedBy.MEMORY_ERROR, proofs=False)
    assert (body["final_check"]["status"], body["final_check"]["cause"]) == ("not_run", "memory_error")


def test_rv6_2_a_discard_record_with_nothing_to_check_reads_not_needed() -> None:
    """The 404 record of a discard says the same as the job's own end would (``ended_record``)."""
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    job.status, job.results[0].outcome = "running", "none"
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    assert record["stopped_by"] == "session_lost"
    assert (record["final_check"]["status"], record["final_check"]["cause"]) == ("not_needed", None)
    job.results[0].outcome, job.results[0].replacement = "proved", "by simp"  # control: a proof
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    assert (record["final_check"]["status"], record["final_check"]["cause"]) == ("not_run", "session_lost")
    body = dict(job.to_dict(), stopped_by="memory_error")  # a memory error keeps its word
    body["results"] = [dict(r, outcome="none", method=None) for r in body["results"]]
    record = fill_rows.ended_record(body, "the job stopped: its prover ran out of memory")
    assert (record["final_check"]["status"], record["final_check"]["cause"]) == ("not_run", "memory_error")


def test_rv6_2_a_candidate_alone_still_needs_the_check() -> None:
    """A candidate on an unnamed sorry (no target of the job owns it) is put in by the check, so a
    release that ends the job before it leaves the check not run, with the release's word."""
    from server.app.services import fill_checks  # pylint: disable=import-outside-toplevel
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    row = job.results[1]
    row.outcome, row.reason = "rests_on_sorry", f"found a proof; {fill_checks.PENDING}"
    row.candidate = fill_checks.Candidate("by simp", "sledgehammer", [], [], [fill_checks.UNNAMED])
    assert fill_rows.check_needed(job)
    fill_final.skip(job, "the session's lease ended with the job", CheckCause.RELEASE)
    assert (job.final_check["status"], job.final_check["cause"]) == ("not_run", "release")
    assert row.candidate is None and row.outcome == "rests_on_sorry"


# --- test gaps the reviewer's mutants showed -------------------------------------------------------


def test_a2_m3_a_split_with_a_kept_leaf_the_load_did_not_check_is_not_confirmed() -> None:
    """A2-m3: ``_confirm`` marks a split only when every kept leaf was checked."""
    job, t1, leaves = _split_job()
    leaves[1].outcome, leaves[1].replacement = "proved", "by auto"  # a second kept leaf
    leaves[0].depends_on = []
    job.results[0].outcome, job.results[0].replacement = "none", None
    t1.outcome, t1.replacement = "split", fill_splits.split_with_leaves(3, ["by simp", "by auto", None])
    fill_final._confirm(job, [leaves[0]])  # pylint: disable=protected-access
    assert (leaves[0].confirmed, leaves[1].confirmed) == (True, False)
    assert t1.confirmed is False


def test_a2_m5_the_final_load_loads_the_plans_text_not_the_jobs_text_now() -> None:
    """A2-m5: a result that lands after the plan is fixed changes job.patched_text(); the load
    loads the text the plan's rows were placed in."""
    texts: List[str] = []

    class _Sess(tir._FSess):  # pylint: disable=protected-access
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            texts.append(text)
            return super().load_document(text, *a, **k)

    sess = _Sess()
    job = fs.FillJob(session_id=str(sess.session_id), text=tir.THREE, timeout_s=5, max_total_s=60.0,
                     provers="", targets=fs.extract_targets(tir.THREE_CMDS))
    plan = fill_final.plan_of(job, [])
    job.results[0].outcome, job.results[0].replacement = "proved", "by simp"  # lands meanwhile
    assert job.patched_text()[0] != plan.text
    fill_final._load_and_check(tir._FMgr(), job, sess, plan)  # pylint: disable=protected-access
    assert texts == [plan.text]


def test_a5_m3_a_cut_clean_row_with_a_reason_keeps_it_and_gains_the_note() -> None:
    """A5-m3: a's own check named what its lemma rests on (its reason says so); max_total_s cuts
    a's re-read: its reason keeps that and adds that the final check did not read it again."""
    clock = FakeClock()
    sess = _chain({(2, "using a by simp"): _ans(proves=["b"]), (5, "using b by simp"): _ans(proves=["c"])})
    sess.checks_table[(0, "by simp")] = _ans(proves=["a"], prior=["P"])
    plain = sess.fill_check_at_command

    def check(index: int, text: str, check_s: int) -> Any:
        if sess.pass2:
            clock.advance(0.7)
        return plain(index, text, check_s)

    sess.fill_check_at_command = check  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                                    max_total_s=1.0))
        await _until(lambda: job.status in ("done", "cancelled", "error"))
        return job

    with clock:
        job = asyncio.run(go())
    a = job.to_dict()["results"][0]
    assert a["outcome"] == "proved" and a["confirmed"] is False and a["lemma_rests_on"] == ["P"]
    assert "its lemma still rests on P" in a["reason"]
    assert "the final check did not read it again (max_total_s" in a["reason"]


def test_a6_m1_a_discard_record_turns_awaiting_steps_rests_on_sorry() -> None:
    """A6-m1: the 404 record's ``per_subgoal`` says what its row says."""
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    a, b, _c = job.results
    a.outcome, a.replacement = "proved", "by simp"
    b.outcome, b.replacement, b.depends_on, b.subgoals = "proved", "using a by simp", [a.target.index], 1
    b.per_subgoal = [fs.StepResult(1, "proved", "using a by simp", ms=5)]
    job.status = "running"
    body = job.to_dict()
    assert body["results"][1]["per_subgoal"][0]["outcome"] == "awaiting_check"
    row = fill_rows.ended_record(body, "the job stopped: its prover died")["results"][1]
    assert row["outcome"] == "rests_on_sorry"
    assert row["per_subgoal"] == [{"i": 1, "outcome": "rests_on_sorry", "method": None, "ms": 5}]
