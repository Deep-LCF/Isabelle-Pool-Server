"""A row is not ``proved`` until the final check confirms it (third fix round A1; owner,
2026-11-23, SORRY4-1 = (a), FILL4-1).

The reviewer's scratch tests (``r4audit_SORRY/snap/tests/test_r4audit_sorry.py``
``test_sorry4_1…``; ``r4audit_FILL/test_fill_r4.py`` ``test_r1…``, ``test_r1b…``, ``test_r10…``),
copied here and inverted: each asserted what the job did wrong at ``840b3f5``.

The contract (the MCP helper relies on it):
- while the job is not over, a row whose proof rests on the job's own proofs (``depends_on``), or
  a candidate, reads ``awaiting_check``; it is not in ``filled`` and its proof is not in the
  ``patched_text`` the status shows; the final check loads its own text with those proofs in;
- confirmed, the row reads ``proved`` with ``confirmed: true``; dropped, ``rests_on_sorry``;
- every end that runs no check (a discard, the job's own exception, a release, a close, the reap,
  a memory stop) leaves it ``rests_on_sorry``, ``confirmed: false``, with a reason naming that end,
  in every record the caller can read (the 404 ``fill_job`` of ``discard_dead`` included).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from typing import Any, Dict, List

from server.app.services import fill_final, fill_results, fill_stages, memory_suspension
from server.app.services import fill_sorries as fs
from server.app.services.memory_policy import MemoryPolicyMixin
from server.app.services.session_manager_helpers import SessionManagerHelpersMixin
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_fill_sorry_fix2 import (APPLY2, APPLY2_CMDS, APPLY2_PATCHED, THEN, THEN_CMDS, _ans,
                                        _chain, _uses_a)

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")
AWAITING = "awaiting_check"


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


class _GoneMgr(tir._FMgr):  # pylint: disable=protected-access
    """The fill fake manager with the real discard_dead / note_ended / missing (G18, J11b)."""

    ENDED_KEEP = 2000
    discard_dead = MemoryPolicyMixin.discard_dead
    note_ended = SessionManagerHelpersMixin.note_ended
    missing = SessionManagerHelpersMixin.missing

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._lru: Dict[Any, Any] = {}


def _register(mgr: _GoneMgr, sess: Any) -> None:
    sess.lease_id = "L"
    sess.close = lambda: None
    sess.ml_pid = None
    mgr._lru[sess.session_id] = sess  # pylint: disable=protected-access


def _rows(body: Dict[str, Any]) -> List[Any]:
    return [(r["line"], r["outcome"], r["method"], r["confirmed"]) for r in body["results"]]


# --- SORRY4-1: a row credited on the job's own proofs is not proved while the job runs ------------

TEXT4 = APPLY2 + 'lemma d: "S" sorry\n'
CMDS4 = APPLY2_CMDS + [C(7, "lemma", 6), C(8, "sorry", 6, 15)]
PATCHED4 = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3), C(3, "sorry", 3, 11), C(4, "by", 4, 3),
    C(5, "lemma", 5), C(6, "using", 5, 15), C(7, "by", 5, 23), C(8, "lemma", 6), C(9, "sorry", 6, 15)]}


def _hammer4(_s: Any, i: int, _g: int, _isar: bool) -> Any:
    if i == 5:
        return {"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"]}
    if i == 7:
        time.sleep(0.6)  # d's step runs while the status is read
    return {"found": True, "subgoals": 1, "results": ["No proof found"]}


def test_sorry4_1_a_row_credited_by_name_awaits_the_final_check_while_the_job_runs() -> None:
    """lemma a: apply (rule conjI), subgoal sorry (t1, never proved), sorry (t2, proved: proves=a);
    c uses a (credited to t2: depends_on); d's step is slow. While d runs, c reads
    ``awaiting_check``: no method, not in ``filled``, its proof not in ``patched_text``. The final
    check drops c at the end."""
    sess = _CheckSess({(3, "by simp"): _ans(proves=["a"], prior=["an unnamed sorry"]),
                       (5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      final={(5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      probes={2: tir.ATOM, 3: dict(tir.ATOM, try0="by simp"), 5: tir.ATOM, 7: tir.ATOM},
                      hammer=_hammer4, reload_report=PATCHED4)
    texts: List[str] = []
    plain = sess.load_document

    def load(text: str, *a: Any, **k: Any) -> Any:
        texts.append(text)
        return plain(text, *a, **k)

    sess.load_document = load  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, TEXT4, CMDS4, try0_s=1)  # pylint: disable=protected-access
        mid = None
        while job.status not in TERMINAL:
            if mid is None and any(c[1] == 7 for c in sess.calls):
                await asyncio.sleep(0.1)
                mid = job.to_dict()
            await asyncio.sleep(0.02)
        return mid, job.to_dict()

    mid, end = asyncio.run(go())
    t1, t2, c, d = mid["results"]
    assert mid["status"] == "running" and mid["final_check"] is None
    assert t2["outcome"] == "proved" and t2["method"] == "by simp"
    assert c["outcome"] == AWAITING and c["method"] is None and c["depends_on"] == [t2["index"]]
    assert c["confirmed"] is None and "final check" in c["reason"] and "using a by simp" in c["reason"]
    assert "using a by simp" not in mid["patched_text"] and 'lemma c: "R" sorry' in mid["patched_text"]
    # stages: c awaits, so it is open, not "sledgehammer" (FILL5-7, kills A1m); t1 and d are open
    assert mid["filled"] == 1 and mid["stages"] == {"open": 3, "try0": 1}
    # the final check loaded its own text, with c's proof in
    assert texts and "using a by simp" in texts[0]
    # the end: the final check finds a under c's proof and drops it
    ec = end["results"][2]
    assert ec["outcome"] == "rests_on_sorry" and ec["confirmed"] is False
    assert "using a by simp" not in end["patched_text"] and end["filled"] == 1


def test_a1_a_confirmed_row_reads_awaiting_then_proved_with_confirmed_true() -> None:
    """a (clean), b from a, c from b: b and c read ``awaiting_check`` until the final check
    confirms them; then ``proved``, ``confirmed: true``, in ``patched_text`` and ``filled``."""
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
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
    assert [r["outcome"] for r in mid["results"]] == ["proved", AWAITING, AWAITING]
    assert mid["filled"] == 1 and "using a by simp" not in mid["patched_text"]
    assert mid["final_check"]["status"] == "running"
    assert [(r["outcome"], r["confirmed"]) for r in end["results"]] == [("proved", True)] * 3
    assert end["filled"] == 3 and "using b by simp" in end["patched_text"]


# --- FILL4-1: a discard's 404 fill_job ------------------------------------------------------------

APPLY2D = APPLY2 + 'lemma d: "D" sorry\n'
APPLY2D_CMDS = APPLY2_CMDS + [C(7, "lemma", 6), C(8, "sorry", 6, 15)]


def test_r1_a_prover_death_after_a_credited_row_leaves_it_not_proved_in_the_404_fill_job() -> None:
    """SORRY3-1a plus a fourth target d: while d's hammer step runs, the prover dies (the hook's
    discard_dead, in the step's thread). The 404's ``fill_job``: c (credited to t2) is not proved,
    not confirmed, its proof not in ``patched_text``, the reason names the end; the job's own
    task ended it as ``_end_fill`` would (``ended`` set, no load)."""
    holder: Dict[str, Any] = {}

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 7:  # d's step: the prover died (run_with_memory_hooks -> _discard -> discard_dead)
            holder["mgr"].discard_dead(s.session_id, "prover_died")
            return {"found": True, "subgoals": 1, "results": ["No proof found"]}
        return _uses_a(s, i, g, isar)

    sess = _CheckSess({(3, "by simp"): _ans(proves=["a"], prior=["an unnamed sorry"]),
                       (5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      final={(5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      probes={2: tir.ATOM, 3: dict(tir.ATOM, try0="by simp"), 5: tir.ATOM, 7: tir.ATOM},
                      hammer=hammer, reload_report=APPLY2_PATCHED)

    async def go() -> Any:
        mgr = _GoneMgr()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, APPLY2D, APPLY2D_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    snap = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    c = snap["results"][2]
    assert snap["status"] == "error" and "prover" in snap["error"]
    assert snap["final_check"]["status"] == "not_run" and "prover" in snap["final_check"]["reason"]
    assert c["outcome"] == "rests_on_sorry" and c["method"] is None and c["confirmed"] is False
    assert c["depends_on"] == [4] and "no final check ran" in c["reason"] and "prover" in c["reason"]
    assert "using a by simp" not in snap["patched_text"] and "subgoal sorry" in snap["patched_text"]
    assert snap["filled"] == 1 and snap["results"][1]["confirmed"] is False  # t2: clean, not confirmed
    assert not any(r["outcome"] in (AWAITING, "pending") for r in snap["results"])
    assert sess.loads == []  # no final check ran
    # the job's own task ended it (FILL4-5): no waiter waits its whole bound
    assert job.ended.is_set() and job.finished_at is not None and job.status == "error"
    assert job.results[2].outcome == "rests_on_sorry" and job.final_check["status"] == "not_run"


THEN_FINAL_REPORT = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "sorry", 3, 12),
    C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "by", 4, 17), C(7, "qed", 5)]}


def test_r1b_a_prover_death_in_the_final_load_leaves_the_candidate_not_proved() -> None:
    """have "A" sorry (t1, not proved); then show "B" (t2): try0's ``by auto`` rests on the unnamed
    have, so it is a candidate; promote() puts it in for the final check. The prover dies during
    that load: the 404's ``fill_job`` has t2 not proved, and no final check ``running`` under a
    terminal status."""
    holder: Dict[str, Any] = {}
    sess = _CheckSess({(5, "by auto"): _ans(unnamed=True)},
                      final={(5, "by auto"): _ans(unnamed=True)},
                      probes={2: tir.ATOM, 5: dict(tir.ATOM, try0="by auto")},
                      hammer=_hammer({}), reload_report=THEN_FINAL_REPORT)
    plain = sess.load_document
    mids: List[Dict[str, Any]] = []

    def load(text: str, *a: Any, **k: Any) -> Any:
        out = plain(text, *a, **k)
        mids.append(holder["mgr"].fill_status(sess.session_id))  # during the final check
        holder["mgr"].discard_dead(sess.session_id, "prover_died")  # the hook's discard (dead prover)
        return out

    sess.load_document = load  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = _GoneMgr()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, THEN, THEN_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    mid = mids[0]
    assert mid["results"][1]["outcome"] == AWAITING and 'show "B" by auto' not in mid["patched_text"]
    snap = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    t1, t2 = snap["results"]
    assert snap["status"] == "error" and snap["final_check"]["status"] == "not_confirmed"
    assert t1["outcome"] != "proved"
    assert t2["outcome"] == "rests_on_sorry" and t2["method"] is None and t2["confirmed"] is False
    assert 'have "A" sorry' in snap["patched_text"] and 'show "B" by auto' not in snap["patched_text"]
    assert job.ended.is_set() and job.results[1].outcome == "rests_on_sorry"  # in memory too


def test_r10_a_delete_waiting_for_the_job_s_end_returns_once_a_discard_ended_it() -> None:
    """The job's own final check runs (slow load); a DELETE meets it and waits for ``ended``; the
    prover dies in the load (discard_dead -> cancel_job_nowait). The task ends the job itself, so
    the DELETE returns at once, not after its whole bound (FILL4-5)."""
    holder: Dict[str, Any] = {}
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.load_document

    def load(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        out = plain(text, *a, **k)
        holder["mgr"].discard_dead(sess.session_id, "prover_died")
        return out

    sess.load_document = load  # type: ignore[method-assign]
    real_job_wait, real_final_wait = fill_stages.job_wait_s, fill_final.wait_s

    async def go() -> Any:
        mgr = _GoneMgr()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.final_phase)
        t0 = time.time()
        cancelled = await mgr.cancel_job(sess.session_id, sess, final=True)
        return time.time() - t0, cancelled, job

    fill_stages.job_wait_s = lambda job: 0.5  # type: ignore[assignment]
    fill_final.wait_s = lambda job, n: 1.0  # type: ignore[assignment]
    try:
        took, _cancelled, job = asyncio.run(go())
    finally:
        fill_stages.job_wait_s, fill_final.wait_s = real_job_wait, real_final_wait
    assert took < 3.0 and job.ended.is_set() and job.status == "error"
    a, b, c = job.to_dict()["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is False
    assert b["outcome"] == c["outcome"] == "rests_on_sorry" and b["confirmed"] is False


# --- every other end that runs no check ------------------------------------------------------------


def test_a1_the_job_s_own_exception_leaves_a_dependent_row_not_proved_and_says_so() -> None:
    """b rests on a (depends_on); c's step raises: the job ends ``error`` with no final check, b is
    ``rests_on_sorry``, ``confirmed: false``, its reason names the failure."""
    sess = _chain({})

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            raise RuntimeError("a stand-in backend failure")
        return _hammer({2: "using a by simp"})(s, i, g, isar)

    sess.hammer = hammer
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    a, b, _c = body["results"]
    assert body["status"] == "error" and body["final_check"]["status"] == "not_run"
    assert a["outcome"] == "proved" and a["confirmed"] is False
    assert b["outcome"] == "rests_on_sorry" and b["confirmed"] is False and b["method"] is None
    assert "the job failed" in b["reason"] and sess.loads == []


def test_a1_a_release_settles_a_candidate_as_not_proved() -> None:
    """THEN: try0's ``by auto`` for t2 is a candidate (it rests on the unnamed have, t1, which the job
    may prove); a release (no final check) leaves it ``rests_on_sorry``, ``confirmed: false``, and
    says why; while the job ran it read ``awaiting_check``."""
    sess = _CheckSess({(5, "by auto"): _ans(unnamed=True)},
                      probes={2: tir.ATOM, 5: dict(tir.ATOM, try0="by auto")},
                      hammer=_hammer({}))
    slow = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 5:
            time.sleep(0.3)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, THEN, THEN_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 5 for c in sess.calls))
        mid = job.to_dict()
        await mgr.cancel_job(sess.session_id, sess)  # a release or a close
        return mid, job.to_dict()

    mid, end = asyncio.run(go())
    assert mid["results"][1]["outcome"] == AWAITING and "by auto" in mid["results"][1]["reason"]
    t2 = end["results"][1]
    assert t2["outcome"] == "rests_on_sorry" and t2["confirmed"] is False and t2["method"] is None
    assert "did not run" in t2["reason"] and "lease ended" in t2["reason"]
    assert end["patched_text"] == THEN


def test_a1_a_memory_stop_leaves_dependent_rows_not_proved() -> None:
    """The reviewer's R7 (open decision 1 = (a)): a memory stop runs no final check; the clean rows
    stay proved with ``confirmed: false``, the dependent row is not proved."""
    text = tir.THREE + 'lemma d: "D" sorry\n'
    cmds = tir.THREE_CMDS + [C(6, "lemma", 4), C(7, "sorry", 4, 14)]

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 6:
            time.sleep(0.4)
            return {"found": True, "subgoals": 1, "results": ["No proof found"]}
        return _hammer({2: "using a by simp"})(s, i, g, isar)

    sess = _CheckSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                       (4, "by auto"): _ans(proves=["c"])},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: dict(tir.ATOM, try0="by auto"),
                              6: tir.ATOM},
                      hammer=hammer)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, text, cmds, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 6 for c in sess.calls))
        mgr.memory.last_state = "critical"
        memory_suspension.suspend_all(mgr, "another session ran out of memory (Out of memory)")
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    a, b, c, _d = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is False and c["outcome"] == "proved"
    assert b["outcome"] == "rests_on_sorry" and b["method"] is None and "memory error" in b["reason"]
    assert sess.loads == [] and body["final_check"]["status"] == "not_run"


def test_a1_a_proof_that_lands_after_the_end_rule_is_not_confirmed() -> None:
    """A step that outlasted the cancel's wait (J1) lands after ``skip``: a dependent proof is not
    proved, a clean one is not confirmed; no row reads ``awaiting_check`` under a terminal status."""
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    a, b, c = job.results
    a.outcome, a.replacement, a.proves = "proved", "by simp", [("fact:Scratch.a", "a")]
    fill_final.skip(job, "the session's lease ended with the job", fill_final.CheckCause.RELEASE)
    job.status = "cancelled"
    fut: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut.set_result(({"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"],
                     "check": _ans(proves=["b"], rests=["a"]), "check_text": "using a by simp"}, None))
    fill_results.late_step(job, b.target, 1, False, fut)
    assert b.outcome == "rests_on_sorry" and b.replacement is None and b.confirmed is False
    assert "after the job's final check" in b.reason
    fut2: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut2.set_result(({"found": True, "subgoals": 1, "results": ["Try this: by blast (1 ms)"],
                      "check": _ans(proves=["c"]), "check_text": "by blast"}, None))
    fill_results.late_step(job, c.target, 1, False, fut2)
    assert c.outcome == "proved" and c.confirmed is False
    body = job.to_dict()
    assert not any(r["outcome"] == AWAITING for r in body["results"])
