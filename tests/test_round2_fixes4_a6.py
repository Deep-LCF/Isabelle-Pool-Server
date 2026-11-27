"""The Lows on the final load (fourth fix round A6: FILL5-5, FILL5-6), kept under design A of the
replacement round (owner, 2026-11-24). FILL5-4 (a candidate the chain drops) went with candidates.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from server.app.fill import fill_stages
from tests import test_isolation_round as tir
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _chain, _failed

TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


# --- FILL5-5: per_subgoal never shows a dropped row's step as proved -------------------------------


def test_fill5_5_per_subgoal_hides_the_method_of_a_dropped_row() -> None:
    """a, b, c proved; the final load rejects b's proof. At the end b's step reads like its row
    (``error``, no method); a's and c's steps still read proved with their methods."""
    sess = _chain(report=_failed(THREE_PATCHED, 4))
    body = _run(sess)
    steps = [[(s["outcome"], s["method"]) for s in r["per_subgoal"]] for r in body["results"]]
    assert steps[1] == [("error", None)]
    assert steps[2] == [("proved", "using b by simp")] and body["results"][0]["outcome"] == "proved"


def _run(sess: Any) -> Any:
    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()
    return asyncio.run(go())


# --- FILL5-6: a discard during the job's own release of its helpers closes the job ----------------


def test_fill5_6_a_cancel_during_the_own_end_s_helper_release_closes_the_job(monkeypatch: Any) -> None:
    """The job's own end awaits its helpers' release; a discard (cancel_job_nowait) lands then: the
    CancelledError leaves the finally, and the job is closed (``ended`` set, terminal, its rows
    say why), so a waiter does not wait its whole bound."""
    entered: List[bool] = []

    async def slow_release(_mgr: Any, _siblings: Any, _wait_s: float) -> None:
        entered.append(True)
        await asyncio.sleep(1.0)  # a helper whose operation outlasts the wait

    monkeypatch.setattr(fill_stages, "release_siblings", slow_release)
    sess = _chain()

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: bool(entered))
        mgr.fill.cancel_job_nowait(sess.session_id)  # a discard
        t0 = time.monotonic()
        await asyncio.wait_for(job.ended.wait(), 0.5)
        return job, time.monotonic() - t0

    job, waited = asyncio.run(go())
    body = job.to_dict()
    assert job.ended.is_set() and waited < 0.5 and body["status"] in TERMINAL
    assert body["stopped_by"] == "session_lost" and body["final_check"]["cause"] == "session_lost"
    assert (body["results"][1]["outcome"], body["results"][1]["confirmed"]) == ("proved", None)  # no load ran
