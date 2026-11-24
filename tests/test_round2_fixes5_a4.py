"""The fill job's Lows of the fifth fix round (A4): FILL6-2, FILL6-3, FILL6-4, RV6-2, and the test
gaps A1-m4, A2-m3, A2-m5, A5-m3, A6-m1 the reviewer's mutants showed
(``claude-work/2026-11-24-review-round2-fixes4/FILL.md``; scratch tests
``r6audit_FILL/test_fill_r6.py``, inverted here).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List, Tuple

from server.app.services import fill_final, fill_splits
from server.app.services import fill_sorries as fs
from server.app.services.fill_ends import CheckCause, StoppedBy
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess

C = tir._cmd  # pylint: disable=protected-access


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
    final check not run, ``stopped_by: session_lost``."""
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
    assert job.final_check is not None and job.final_check["status"] == "not_run"
    assert job.stopped_by is StoppedBy.SESSION_LOST and job.final_check["cause"] == "session_lost"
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
