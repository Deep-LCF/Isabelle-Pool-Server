"""A fill job that is being stopped (second fix round C2; owner Q7, re-audit FILL3-2, FILL3-4).

While a DELETE, a release, a close or the server stops a job, the status body says
``stopping: true`` with an ETA of 0, and the status turns terminal only once the job's last step
has left, its helpers' too; a second cancel, a release or a close in that window waits for the
same end and answers then. ``_server_stop`` below sets ``job.cancelled`` and ``job.error`` at once
(as a memory error that killed a prover of the job sets its error) and then runs ``cancel_job``:
the job's own loop may end first, and its end must wait for its helpers before the status turns.
(The suspension that stopped every job this way, and ``cancel_job``'s ``why`` it passed, were
removed by the memory round, 2026-11-25.) The fakes are the isolation
round's (``tests/test_isolation_round.py``); the reviewer's scratch tests N2, N3, N6 are inverted.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, List

from tests import test_isolation_round as tir

_cmd, _FSess, _FMgr, _start = tir._cmd, tir._FSess, tir._FMgr, tir._start  # pylint: disable=protected-access
THREE, THREE_CMDS = tir.THREE, tir.THREE_CMDS
ONE, ONE_CMDS = 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)]
PROVED = {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
TERMINAL = ("done", "cancelled", "error")
WHY = "stopped by a memory error (Out of memory, at now)"


async def _until(pred: Any, limit: float = 5.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _server_stop(mgr: Any, job: Any) -> "asyncio.Task[bool]":
    """A server stop of a job (the job's error set at once, then ``cancel_job``)."""
    job.cancelled, job.error = True, WHY
    return asyncio.get_running_loop().create_task(mgr.fill.cancel_job(job.session_id))


def test_c2_a_delete_during_a_server_stop_waits_for_its_end_and_the_window_says_stopping() -> None:
    """FILL3-2 (N2) inverted: one target, its step runs 0.6 s; the server stops the job; a DELETE
    (``cancel_job(final=True)``, as the route calls it) during the stop."""
    def hammer(_s: Any, _i: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.6)
        return PROVED

    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess(hammer=hammer)
        job = _start(mgr, sess, ONE, ONE_CMDS)
        await _until(lambda: bool(sess.calls))
        stop = _server_stop(mgr, job)
        await asyncio.sleep(0.05)
        window = mgr.fill.fill_status(sess.session_id)
        t0 = time.time()
        cancelled = await mgr.fill.cancel_job(sess.session_id, sess, final=True)
        took = time.time() - t0
        answer = mgr.fill.fill_status(sess.session_id)
        await stop
        return window, cancelled, took, answer

    window, cancelled, took, answer = asyncio.run(go())
    assert window["status"] == "running" and window["stopping"] is True
    assert window["eta_s"] == {"worst": 0.0, "typical": 0.0}
    assert cancelled is True and took > 0.3  # it waited for the step, as the stop does
    assert answer["status"] == "error" and answer["stopping"] is False and "memory error" in answer["error"]
    assert answer["results"][0]["outcome"] == "proved"  # the step it waited for
    assert answer["final_check"]["status"] == "not_run" and "memory error" in answer["final_check"]["reason"]


def test_c2_a_second_delete_and_a_release_wait_as_the_first_delete_does() -> None:
    def hammer(_s: Any, _i: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.5)
        return PROVED

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(hammer=hammer, reload_report={"success": True, "commands": [_cmd(0, "lemma", 1),
                                                                                  _cmd(1, "by", 1, 14)]})
        job = _start(mgr, sess, ONE, ONE_CMDS)
        await _until(lambda: bool(sess.calls))
        first = asyncio.ensure_future(mgr.fill.cancel_job(sess.session_id, sess, final=True))
        await asyncio.sleep(0.05)
        window = mgr.fill.fill_status(sess.session_id)
        second = asyncio.ensure_future(mgr.fill.cancel_job(sess.session_id, sess, final=True))
        release = asyncio.ensure_future(mgr.fill.cancel_job(sess.session_id, sess))  # as the release route
        results = await asyncio.gather(first, second, release)
        ended = [job.status, job.ended.is_set()]
        return window, results, ended, mgr.fill.fill_status(sess.session_id)

    window, results, ended, body = asyncio.run(go())
    assert window["stopping"] is True and window["status"] == "running"
    assert results == [True, True, True] and ended == ["cancelled", True]
    assert body["results"][0]["outcome"] == "proved" and body["final_check"]["status"] == "confirmed"


def _helper_world(main_hammer: Any, helper_hammer: Any) -> Any:
    released: List[Any] = []

    class _Mgr(_FMgr):
        async def acquire_session(self, **_kw: Any) -> Any:
            sib = _FSess(hammer=helper_hammer, reload_report={"success": True, "commands": THREE_CMDS})
            self.helper = sib  # pylint: disable=attribute-defined-outside-init
            return sib, False, uuid.uuid4().hex[:12]

        def release_session(self, sid: Any, lease: str) -> None:
            released.append((time.time(), sid))

    return _Mgr(n_slots=2), released


def test_c2_a_server_stop_the_job_s_own_loop_ends_first_waits_for_its_helper() -> None:
    """The C1 contract: ``cancelled`` is set at once and the stop's task runs later, so the job's
    own loop may end first; with a helper's step in flight (parallel 2), the job keeps
    ``stopping: true`` and a running status until the helper's step left (FILL3-1's residue,
    the main builder's note; N3 inverted)."""
    def main_hammer(_s: Any, _i: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.05)
        return NONE

    def helper_hammer(_s: Any, _i: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.5)
        return PROVED

    async def go() -> Any:
        mgr, released = _helper_world(main_hammer, helper_hammer)
        sess = _FSess(hammer=main_hammer)
        job = _start(mgr, sess, THREE, THREE_CMDS, parallel=2)
        await _until(lambda: getattr(mgr, "helper", None) is not None and bool(mgr.helper.calls))
        await asyncio.sleep(0.1)
        job.cancelled, job.error = True, WHY  # the loop sees it first: no cancel_job yet
        snapshots: List[Dict[str, Any]] = []
        while job.status not in TERMINAL:
            snapshots.append(mgr.fill.fill_status(sess.session_id))
            await asyncio.sleep(0.02)
        first = job.to_dict()
        stop = await mgr.fill.cancel_job(sess.session_id)  # the stop's task, late: nothing left to do
        await asyncio.sleep(0.6)
        return snapshots, first, stop, job.to_dict(), released

    snapshots, first, stop, later, released = asyncio.run(go())
    assert snapshots and all(s["stopping"] is True and s["eta_s"]["worst"] == 0.0 for s in snapshots)
    assert first["status"] == "error" and "memory error" in first["error"]
    assert any(r["outcome"] == "proved" for r in first["results"])  # the helper's proof, in the first answer
    assert later == first and stop is False and len(released) == 1


def test_c2_an_error_in_one_worker_turns_terminal_only_after_the_helper_s_step() -> None:
    """FILL3-4 (N6) inverted: the main session's step raises; the helper's step on another target
    runs 0.5 s and proves it. The job ends ``error`` once that step left, with its proof."""
    def main_hammer(_s: Any, _i: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.1)
        raise RuntimeError("backend failed")

    def helper_hammer(_s: Any, _i: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.5)
        return PROVED

    async def go() -> Any:
        mgr, _released = _helper_world(main_hammer, helper_hammer)
        sess = _FSess(hammer=main_hammer)
        job = _start(mgr, sess, THREE, THREE_CMDS, parallel=2)
        await _until(lambda: job.status in TERMINAL)
        first = job.to_dict()
        await asyncio.sleep(0.6)
        return first, job.to_dict()

    first, later = asyncio.run(go())
    assert first["status"] == "error" and "backend failed" in first["error"]
    assert any(r["outcome"] == "proved" and r["method"] == "by simp" for r in first["results"])
    assert later == first
