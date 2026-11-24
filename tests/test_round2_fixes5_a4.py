"""The fill job's Lows of the fifth fix round (A4): FILL6-2, FILL6-3, FILL6-4, RV6-2, and the test
gaps A1-m4, A2-m3, A2-m5, A5-m3, A6-m1 the reviewer's mutants showed
(``claude-work/2026-11-24-review-round2-fixes4/FILL.md``; scratch tests
``r6audit_FILL/test_fill_r6.py``, inverted here).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from server.app.services import fill_sorries as fs
from server.app.services.fill_ends import StoppedBy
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
