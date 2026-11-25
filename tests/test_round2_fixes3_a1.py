"""Every end of a fill job, and the record a caller can read after it (third fix round A1; owner,
2026-11-23, FILL4-1, FILL4-5), kept under design A of the replacement round (owner, 2026-11-24,
"Adapte A").

The reviewer's scratch tests (``r4audit_FILL/test_fill_r4.py`` ``test_r1…``, ``test_r1b…``,
``test_r10…``) asserted what the job did wrong at ``840b3f5``. Under design A a row's verdict is
its step's and never waits: every end that runs no final load (a discard, the job's own exception,
a release, a close, the reap, a memory stop) leaves each row's verdict as it was, with
``confirmed: null``, and says why in ``final_check`` (in every record the caller can read, the 404
``fill_job`` of ``discard_dead`` included). The third round's tests of the waiting state
(``awaiting_check``, credit by name, candidates) went with it.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from typing import Any, Dict, List

from server.app.services import memory_suspension
from server.app.fill import fill_final, fill_results, fill_stages
from server.app.fill import fill_sorries as fs
from server.app.services.memory_policy import MemoryPolicyMixin
from server.app.services.session_manager_helpers import SessionManagerHelpersMixin
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_fill_sorry_fix2 import _ans, _chain

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")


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
    return [(r["outcome"], r["confirmed"]) for r in body["results"]]


FOUR = tir.THREE + 'lemma d: "D" sorry\n'
FOUR_CMDS = tir.THREE_CMDS + [C(6, "lemma", 4), C(7, "sorry", 4, 14)]


def test_r1_a_prover_death_in_a_step_leaves_the_found_proofs_unconfirmed_in_the_404_fill_job() -> None:
    """While d's hammer step runs, the prover dies (the hook's discard_dead, in the step's thread).
    The 404's ``fill_job``: a, b, c keep their step's verdict, ``confirmed: null``; no load ran;
    the job's own task ended it as ``_end_fill`` would (``ended`` set)."""
    holder: Dict[str, Any] = {}
    sess = _chain()
    plain = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 6:  # d's step: the prover died (run_with_memory_hooks -> _discard -> discard_dead)
            holder["mgr"].discard_dead(s.session_id, "prover_died")
            return {"found": True, "subgoals": 1, "results": ["No proof found"]}
        return plain(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = _GoneMgr()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, FOUR, FOUR_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    snap = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert snap["status"] == "error" and "prover" in snap["error"]
    assert snap["final_check"]["status"] == "not_run" and "prover" in snap["final_check"]["reason"]
    assert _rows(snap)[:3] == [("proved", None)] * 3
    assert "using b by simp" in snap["patched_text"] and sess.loads == []
    assert job.ended.is_set() and job.finished_at is not None and job.status == "error"


def test_r1b_a_prover_death_in_the_final_load_confirms_nothing() -> None:
    holder: Dict[str, Any] = {}
    sess = _chain()
    plain = sess.load_document
    mids: List[Dict[str, Any]] = []

    def load(text: str, *a: Any, **k: Any) -> Any:
        out = plain(text, *a, **k)
        mids.append(holder["mgr"].fill_status(sess.session_id))  # during the final load
        holder["mgr"].discard_dead(sess.session_id, "prover_died")  # the hook's discard (dead prover)
        return out

    sess.load_document = load  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = _GoneMgr()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    assert mids[0]["final_check"]["status"] == "running"
    snap = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert snap["status"] == "error" and snap["final_check"]["status"] == "not_confirmed"
    assert _rows(snap) == [("proved", None)] * 3
    assert job.ended.is_set()


def test_r10_a_delete_waiting_for_the_job_s_end_returns_once_a_discard_ended_it() -> None:
    """The job's own final load runs (slow); a DELETE meets it and waits for ``ended``; the prover
    dies in the load (discard_dead -> cancel_job_nowait). The task ends the job itself, so the
    DELETE returns at once, not after its whole bound (FILL4-5)."""
    holder: Dict[str, Any] = {}
    sess = _chain()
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
    fill_final.wait_s = lambda job: 1.0  # type: ignore[assignment]
    try:
        took, _cancelled, job = asyncio.run(go())
    finally:
        fill_stages.job_wait_s, fill_final.wait_s = real_job_wait, real_final_wait
    assert took < 3.0 and job.ended.is_set() and job.status == "error"
    assert _rows(job.to_dict()) == [("proved", None)] * 3


def test_a1_the_job_s_own_exception_runs_no_load_and_says_so() -> None:
    """c's step raises: the job ends ``error`` with no final load; a and b keep ``proved`` with
    ``confirmed: null``; c, never tried, names the failure."""
    sess = _chain()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            raise RuntimeError("a stand-in backend failure")
        return _hammer({2: "using a by simp"})(s, i, g, isar)

    sess.hammer = hammer
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    a, b, c = body["results"]
    assert body["status"] == "error" and body["final_check"]["status"] == "not_run"
    assert body["final_check"]["cause"] == "job_error"
    assert (a["outcome"], a["confirmed"]) == (b["outcome"], b["confirmed"]) == ("proved", None)
    assert c["outcome"] == "skipped" and "the job failed" in c["reason"] and sess.loads == []


def test_a1_a_memory_stop_runs_no_load() -> None:
    """The reviewer's R7 (open decision 1 = (a)): a memory stop runs no final load; the found
    proofs keep ``proved`` with ``confirmed: null``."""

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 6:
            time.sleep(0.4)
            return {"found": True, "subgoals": 1, "results": ["No proof found"]}
        return _hammer({2: "using a by simp"})(s, i, g, isar)

    sess = _CheckSess({(0, "by simp"): _ans(), (2, "using a by simp"): _ans(), (4, "by auto"): _ans()},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: dict(tir.ATOM, try0="by auto"),
                              6: tir.ATOM},
                      hammer=hammer)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, FOUR, FOUR_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 6 for c in sess.calls))
        mgr.memory.last_state = "critical"
        memory_suspension.suspend_all(mgr, "another session ran out of memory (Out of memory)")
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert _rows(body)[:3] == [("proved", None)] * 3
    assert sess.loads == [] and body["final_check"]["status"] == "not_run"
    assert body["final_check"]["cause"] == "memory_error"


def test_a1_a_proof_that_lands_after_the_end_rule_is_not_confirmed() -> None:
    """A step that outlasted the cancel's wait (J1) lands after ``skip``: its proof is the row's
    (its own check found no sorry), and no load covered it (``confirmed: null``)."""
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    a, b, c = job.results
    a.outcome, a.replacement = "proved", "by simp"
    fill_final.skip(job, "the session's lease ended with the job", fill_final.CheckCause.RELEASE)
    job.status = "cancelled"
    fut: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut.set_result(({"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"],
                     "check": _ans(rests=["a"]), "check_text": "using a by simp"}, None))
    fill_results.late_step(job, b.target, 1, False, fut)
    assert b.outcome == "skipped" and b.replacement is None and b.rests_on == ["a"]
    assert "answered rests_on_sorry" in str(b.reason)
    fut2: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut2.set_result(({"found": True, "subgoals": 1, "results": ["Try this: by blast (1 ms)"],
                      "check": _ans(), "check_text": "by blast"}, None))
    fill_results.late_step(job, c.target, 1, False, fut2)
    assert c.outcome == "proved" and c.confirmed is None
