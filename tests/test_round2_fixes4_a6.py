"""The Lows on the final check (fourth fix round A6: FILL5-4, FILL5-5, FILL5-6).

The reviewer's scratch test ``r5audit_FILL/test_fill_r5.py`` ``test_fill5_4…``, copied here and
inverted; FILL5-5 and FILL5-6 were found by reading, and each has its test here.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from server.app.services import fill_checks, fill_final, fill_stages
from server.app.services import fill_sorries as fs
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _ans, _chain

TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


# --- FILL5-4: a candidate the final check's chain drops is settled --------------------------------


def test_fill5_4_a_candidate_dropped_by_the_chain_is_settled_not_awaiting() -> None:
    """a (clean), b from a (depends_on a), c a candidate on b and an unnamed sorry. The final check
    refuses b; the chain then drops the promoted c: it is settled (``rests_on_sorry``, no
    candidate, not pending), never ``awaiting_check`` under a terminal status."""
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    a, b, c = job.results
    a.outcome, a.replacement, a.stage, a.proves = "proved", "by simp", "try0", [("fact:Scratch.a", "a")]
    b.outcome, b.replacement, b.stage = "proved", "using a by simp", "sledgehammer"
    b.depends_on, b.proves = [a.target.index], [("fact:Scratch.b", "b")]
    c.outcome, c.stage = "none", "sledgehammer"
    c.candidate = fill_checks.Candidate("using b by auto", "sledgehammer", [b.target.index], [],
                                        [fill_checks.UNNAMED])
    c.reason = f"sledgehammer found a proof (using b by auto) ...; {fill_checks.PENDING}"
    sess = _CheckSess({(0, "by simp"): _ans(proves=["a"])},
                      final={(2, "using a by simp"): _ans(rests=["x"]), (5, "using b by auto"): _ans()},
                      reload_report=THREE_PATCHED)
    sess.pass2 = True
    asyncio.run(fill_final.run(tir._FMgr(), job, sess))  # pylint: disable=protected-access
    fill_stages.close_rows(job)
    fs._ended(job)  # pylint: disable=protected-access
    body = job.to_dict()
    assert body["status"] == "done" and body["results"][1]["outcome"] == "rests_on_sorry"
    assert body["results"][2]["outcome"] == "rests_on_sorry" and body["results"][2]["confirmed"] is False
    assert c.candidate is None and c.pending is False
    assert fill_checks.PENDING not in body["results"][2]["reason"]
    assert "using b by auto" not in body["patched_text"]


# --- FILL5-5: per_subgoal never shows a waiting or dropped row's step as proved -------------------


def test_fill5_5_per_subgoal_hides_the_method_of_a_waiting_then_a_dropped_row() -> None:
    """a (clean), b from a, c from b; the final check refuses b. While the check runs, b's step
    reads like its row (awaiting_check, no method); at the end, b's and c's steps read like
    their rows (rests_on_sorry, no method); a's step still reads proved with its method."""
    sess = _chain({(2, "using a by simp"): _ans(rests=["x"]), (5, "using b by simp"): _ans()})
    plain = sess.load_document

    def slow(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        return plain(text, *a, **k)

    sess.load_document = slow  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.final_phase)
        mid = job.to_dict()
        await _until(lambda: job.status in TERMINAL)
        return mid, job.to_dict()

    mid, end = asyncio.run(go())
    steps = [[(s["outcome"], s["method"]) for s in r["per_subgoal"]] for r in mid["results"]]
    assert steps[1] == [(fill_final.AWAITING, None)] and steps[2] == [(fill_final.AWAITING, None)]
    steps = [[(s["outcome"], s["method"]) for s in r["per_subgoal"]] for r in end["results"]]
    assert steps[1] == [("rests_on_sorry", None)] and steps[2] == [("rests_on_sorry", None)]
    assert end["results"][0]["outcome"] == "proved"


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
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: bool(entered))
        mgr.cancel_job_nowait(sess.session_id)  # a discard
        t0 = time.monotonic()
        await asyncio.wait_for(job.ended.wait(), 0.5)
        return job, time.monotonic() - t0

    job, waited = asyncio.run(go())
    body = job.to_dict()
    assert job.ended.is_set() and waited < 0.5 and body["status"] in TERMINAL
    assert body["stopped_by"] == "session_lost" and body["final_check"]["cause"] == "session_lost"
    assert body["results"][1]["outcome"] == "rests_on_sorry"  # b waited for a check that never ran
