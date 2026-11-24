"""The final check's re-reads keep ``max_total_s`` (fourth fix round A5, SORRY5-4).

The reviewer's scratch test (``r5audit_SORRY/snap/tests/test_r5audit_sorry.py``
``test_sorry5_4…``) showed the final load replaying every kept proof with no deadline read between
the checks. Now a check that would start past ``max_total_s`` is not run: a waiting row it did not
confirm is not proved (its reason names ``max_total_s``); a kept clean row keeps its first-pass
``lemma_rests_on``, ``confirmed: false``, with a note; ``final_check.cause`` is ``max_total_s``.
A fake clock: every check in the final load takes 0.7 s.
"""
from __future__ import annotations

import asyncio
from typing import Any, List, Tuple

from tests import test_isolation_round as tir
from tests.test_fill_sorry_fix2 import _ans, _chain
from tests.test_isolation_round import FakeClock

TERMINAL = ("done", "cancelled", "error")


def _run(max_total_s: float) -> Tuple[Any, List[Tuple[int, str, float]]]:
    """a (clean, try0), b from a, c from b; in the final load b and c are checked first (they wait),
    then a is read again (A3)."""
    clock = FakeClock()
    sess = _chain({(2, "using a by simp"): _ans(proves=["b"]), (5, "using b by simp"): _ans(proves=["c"]),
                   (0, "by simp"): _ans(proves=["a"], prior=["a lemma's own sorry"])})
    times: List[Tuple[int, str, float]] = []
    plain = sess.fill_check_at_command

    def check(index: int, text: str, check_s: int) -> Any:
        if sess.pass2:
            times.append((index, text, clock.time()))
            clock.advance(0.7)
        return plain(index, text, check_s)

    sess.fill_check_at_command = check  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                                    max_total_s=max_total_s))
        while job.status not in TERMINAL:
            await asyncio.sleep(0.02)
        return job

    with clock:
        job = asyncio.run(go())
    for _i, _t, at in times:  # no check started past the budget
        assert at - job.created_at <= job.max_total_s
    return job, times


def test_sorry5_4_a_reread_that_would_start_past_max_total_s_is_not_run() -> None:
    """max_total_s 1.0: b (0.0) and c (0.7) are checked; a's re-read would start at 1.4: not run.
    b and c are confirmed; a stays proved, not confirmed, its first-pass lemma_rests_on kept."""
    job, times = _run(1.0)
    body = job.to_dict()
    assert [(i, t) for i, t, _ in times] == [(2, "using a by simp"), (5, "using b by simp")]
    a, b, c = body["results"]
    assert (b["outcome"], b["confirmed"]) == (c["outcome"], c["confirmed"]) == ("proved", True)
    assert a["outcome"] == "proved" and a["confirmed"] is False and a["method"] == "by simp"
    assert "max_total_s" in a["reason"] and "lemma_rests_on" in a["reason"]
    assert a["lemma_rests_on"] == []  # its own check's (the re-read would have said otherwise)
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and fc["cause"] == "max_total_s" and "max_total_s" in fc["reason"]
    assert body["filled"] == 3


def test_sorry5_4_a_waiting_row_the_check_did_not_reach_is_not_proved() -> None:
    """max_total_s 0.5: b is checked (0.0); c's check would start at 0.7: not run, so c (which rests
    on the job's own proof) is not proved and names max_total_s; a is not read again. c's proof
    left patched_text, so b, checked in a text that held it, is not proved either (fifth fix round
    A3; owner Q3 (a): as when a second check disagrees); a uses no proof of the job and keeps
    ``proved``."""
    job, times = _run(0.5)
    body = job.to_dict()
    assert [(i, t) for i, t, _ in times] == [(2, "using a by simp")]
    a, b, c = body["results"]
    assert b["outcome"] == "rests_on_sorry" and b["confirmed"] is False and "max_total_s" in b["reason"]
    assert c["outcome"] == "rests_on_sorry" and c["method"] is None and c["confirmed"] is False
    assert "max_total_s" in c["reason"]
    assert a["outcome"] == "proved" and a["confirmed"] is False
    assert "using a by simp" not in body["patched_text"] and body["filled"] == 1
    assert body["final_check"]["cause"] == "max_total_s"
