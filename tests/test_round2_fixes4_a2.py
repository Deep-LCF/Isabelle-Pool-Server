"""The final check confirms only the rows it planned and checked (fourth fix round A2, FILL5-2).

The reviewer's scratch test (``r5audit_FILL/test_fill_r5.py`` ``test_fill5_2…``), copied here and
inverted: it asserted what the job did wrong at ``fa37f7c``. A DELETE meets a step that outlasts
both of the cancel's waits (a hung backend); the step ends while the final check waits for the
session's lock. Its result lands after the check's plan was fixed, so it is handled as a result
after the end is: not confirmed; one that rests on the job's own proofs, or a candidate, is not
proved, and says why.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from server.app.services import fill_final, fill_stages
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess
from tests.test_fill_sorry_fix2 import APPLY2, APPLY2_CMDS, APPLY2_PATCHED, THEN, THEN_CMDS, _ans

TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _late_during_the_lock_wait(monkeypatch: Any, sess: _CheckSess, text: str, cmds: List[Any],
                               slow_host: int) -> Any:
    """A DELETE while ``slow_host``'s step runs; the step outlasts the cancel's waits (job_wait_s
    shrunk to 0.1 s) and ends while the final check waits for the session's lock."""
    monkeypatch.setattr(fill_stages, "job_wait_s", lambda _job: 0.1)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, text, cmds, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == slow_host for c in sess.calls))
        cancelled = await mgr.cancel_job(sess.session_id, sess, final=True)  # the DELETE
        return cancelled, job

    return asyncio.run(go())


def test_fill5_2_a_late_step_during_the_final_check_s_lock_wait_is_not_confirmed(monkeypatch: Any) -> None:
    """SORRY3-1a (lemma a keeps t1's sorry; t2's try0 proof closes a; c's proof `using a by simp`
    rests on a, credited to t2). c's step lands during the final check's lock wait: c is not
    proved (it rests on the job's own proof and no check covered it), not confirmed, not in
    patched_text; t2, which the check planned and checked, is confirmed."""
    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 5:
            time.sleep(0.8)
            return {"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"]}
        return NONE

    sess = _CheckSess({(3, "by simp"): _ans(proves=["a"], prior=["an unnamed sorry"]),
                       (5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      final={(5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      probes={2: tir.ATOM, 3: dict(tir.ATOM, try0="by simp"), 5: tir.ATOM},
                      hammer=hammer, reload_report=APPLY2_PATCHED)
    cancelled, job = _late_during_the_lock_wait(monkeypatch, sess, APPLY2, APPLY2_CMDS, 5)
    body = job.to_dict()
    c = body["results"][2]
    assert cancelled is True and body["status"] in TERMINAL
    assert c["outcome"] == "rests_on_sorry" and c["method"] is None and c["confirmed"] is False
    assert "final check" in c["reason"]
    assert "using a by simp" not in body["patched_text"] and body["filled"] == 1
    assert body["results"][1]["confirmed"] is True  # t2: planned and checked
    # c was checked once, in its own step; the final load did not check it
    assert [t for _i, t, _h in sess.checks].count("using a by simp") == 1


def test_fill5_2_a_late_clean_proof_during_the_lock_wait_stays_proved_but_not_confirmed(monkeypatch: Any) -> None:
    """A clean late proof (no depends_on): it stays proved, in patched_text, ``confirmed: false``:
    the check did not plan it."""
    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 5:
            time.sleep(0.8)
            return {"found": True, "subgoals": 1, "results": ["Try this: by blast (1 ms)"]}
        return NONE

    sess = _CheckSess({(3, "by simp"): _ans(proves=["a"], prior=["an unnamed sorry"]),
                       (5, "by blast"): _ans(proves=["c"])},
                      probes={2: tir.ATOM, 3: dict(tir.ATOM, try0="by simp"), 5: tir.ATOM},
                      hammer=hammer, reload_report=APPLY2_PATCHED)
    _cancelled, job = _late_during_the_lock_wait(monkeypatch, sess, APPLY2, APPLY2_CMDS, 5)
    body = job.to_dict()
    c = body["results"][2]
    assert c["outcome"] == "proved" and c["method"] == "by blast" and c["confirmed"] is False
    assert body["results"][1]["confirmed"] is True


def test_fill5_2_a_late_candidate_during_the_lock_wait_is_settled(monkeypatch: Any) -> None:
    """have "A" sorry (t1, never proved); then show "B" (t2): the hammer's proof rests on the unnamed
    have, so it is a candidate; it lands during the final check's lock wait: it is settled (not
    proved, not ``awaiting_check`` under the terminal status)."""
    monkeypatch.setattr(fill_stages, "job_wait_s", lambda _job: 0.1)

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 5:
            time.sleep(0.8)
            return {"found": True, "subgoals": 1, "results": ["Try this: by auto (1 ms)"]}
        return NONE

    sess = _CheckSess({(5, "by auto"): _ans(unnamed=True)},
                      probes={2: tir.ATOM, 5: tir.ATOM}, hammer=hammer)
    plain = sess.load_document
    loads: List[float] = []

    def load(text: str, *a: Any, **k: Any) -> Any:
        loads.append(time.time())
        return plain(text, *a, **k)

    sess.load_document = load  # type: ignore[method-assign]
    held: Dict[str, Any] = {}

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, THEN, THEN_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 5 for c in sess.calls))
        # a kept row so that the final check loads (t1 is never proved): pretend t1 was proved
        t1 = job.results[0]
        t1.outcome, t1.replacement = "proved", "by simp"
        held["t1"] = t1
        await mgr.cancel_job(sess.session_id, sess, final=True)
        return job

    job = asyncio.run(go())
    body = job.to_dict()
    t2 = body["results"][1]
    assert body["status"] in TERMINAL
    assert t2["outcome"] not in ("proved", fill_final.AWAITING) and t2["method"] is None
    assert job.results[1].candidate is None


# --- the plan is fixed before the lock wait: the load reads nothing of the job that may change --


def test_a2_the_final_load_checks_the_planned_proof_where_the_planned_text_holds_it() -> None:
    """``_load_and_check`` reads the plan, never the job: a late result that changes ``patched_text``
    after the plan was fixed (here an earlier row gets a two-line proof, and the planned row's
    own text changes) moves no host and changes no checked text."""
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    text = 'lemma a: "A" sorry\nlemma b: "B" sorry\n'
    cmds = [tir._cmd(0, "lemma", 1), tir._cmd(1, "sorry", 1, 14),  # pylint: disable=protected-access
            tir._cmd(2, "lemma", 2), tir._cmd(3, "sorry", 2, 14)]  # pylint: disable=protected-access
    job = fs.FillJob(session_id="s", text=text, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(cmds))
    a, b = job.results
    b.outcome, b.replacement = "proved", "by simp"
    planned = fill_final.plan_of(job, [b])
    a.outcome, a.replacement = "proved", "apply simp\n  done"  # lands after the plan was fixed
    b.replacement = "by blast"
    report = {"success": True, "commands": [
        tir._cmd(0, "lemma", 1), tir._cmd(1, "sorry", 1, 14),  # pylint: disable=protected-access
        tir._cmd(2, "lemma", 2), tir._cmd(3, "by", 2, 14)]}  # pylint: disable=protected-access
    sess = _CheckSess({(2, "by simp"): _ans(proves=["b"])}, reload_report=report)
    checks = fill_final._load_and_check(tir._FMgr(), job, sess, planned)  # pylint: disable=protected-access
    assert [(i, t) for i, t, _held in sess.checks] == [(2, "by simp")]
    assert checks[id(b)]["checked"] is True


def test_a2_confirm_marks_only_the_rows_it_checked() -> None:
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    a, b, c = job.results
    for r in (a, b, c):
        r.outcome, r.replacement = "proved", "by simp"
    fill_final._confirm(job, [a, c])  # pylint: disable=protected-access
    assert [r.confirmed for r in (a, b, c)] == [True, False, True]
