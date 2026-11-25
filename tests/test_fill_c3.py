"""Second fix round C3 (re-audit FILL3-3, FILL3-5): the reviewer's scratch tests N4, N5, N7 and N8
(``r3audit_FILL/test_fill_r3.py``), N4 and N5 inverted.

- FILL3-3: a fill POST whose load ran when a suspension began starts no job (round 2 fixes A5),
  but a load that would start none (no sorry, a timed-out load) keeps its own answer, and the
  503 forgets the lease's older job as the no-sorry answer does (J11).
- A4b: a stop waits for the session (``wait_free``), so a probe in flight (no ``inflight``) has
  its try0 proof in the first terminal answer.
- A6: a DELETE in the same event-loop turn as ``start_fill`` (before the job's task first runs)
  ends ``cancelled`` with every row's reason (``cancel_job``'s own ``close_rows``).
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Dict

from server.app.services import memory_suspension
from server.app.smallstep import session_ops
from tests import test_isolation_round as tir

_cmd, _FSess, _FMgr, _start = tir._cmd, tir._FSess, tir._FMgr, tir._start  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 5.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _post_during_a_suspension(text: str, first_text: str = "") -> Any:
    """The fill POST's load waits until the test suspends every session, then ends; returns the
    POST's answer and a GET's answer after it. ``first_text``: a job run to its end before."""
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel
    from server.app.dependencies import get_heap_pool, get_session_manager  # noqa: PLC0415
    from server.app.main import app  # noqa: PLC0415
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415

    saved = app.router.lifespan_context
    app.router.lifespan_context = tir._no_lifespan  # pylint: disable=protected-access
    sm = SessionManager()
    sm.memory_management_enabled = False
    sess = tir._session(sm)  # pylint: disable=protected-access
    plain_load = sess.load_document
    gate = {"on": False}
    loading, suspended = threading.Event(), threading.Event()

    def load(text_: str, *a: Any, **k: Any) -> Any:
        if gate["on"]:
            loading.set()
            suspended.wait(5)  # the load ends only once the suspension began
        return plain_load(text_, *a, **k)

    sess.load_document = load  # type: ignore[method-assign]
    app.dependency_overrides[get_session_manager] = lambda: sm
    app.dependency_overrides[get_heap_pool] = lambda: object()
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            a = tir._acquire(client)  # pylint: disable=protected-access
            sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
            first = tir._fill_and_wait(client, sid, a["lease_id"], first_text) if first_text else None  # pylint: disable=protected-access
            gate["on"] = True
            out: Dict[str, Any] = {}

            def post() -> None:
                out["r"] = client.post(f"/api/v1/sessions/{sid}/fill_sorries", headers=h, json={
                    "text": text, "try0_s": 0, "nitpick_s": 0, "split": False})

            th = threading.Thread(target=post)
            th.start()
            assert loading.wait(5)

            async def suspend() -> float:
                return memory_suspension.suspend_all(sm, "a step ran out of memory (Out of memory)").since

            client.portal.call(suspend)  # type: ignore[union-attr]
            suspended.set()
            th.join(5)
            got = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=h)
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.dependency_overrides.pop(get_heap_pool, None)
        app.router.lifespan_context = saved
    return first, out["r"], got


def test_n4_a_post_with_no_sorry_during_a_suspension_keeps_its_load_s_answer() -> None:
    """FILL3-3 (N4 inverted): the load would start no job, so its own answer stands (200, n 0,
    the load's facts), not the suspension's 503."""
    _first, r, _got = _post_during_a_suspension(tir.B_TEXT)
    body = r.json()
    assert r.status_code == 200, body
    assert body["n"] == 0 and body["load_success"] is True and body["patched_text"] == tir.B_TEXT


def test_n5_the_503_of_a_post_during_a_suspension_forgets_the_older_job() -> None:
    """FILL3-3 (N5 inverted): job 1 (text A) ended; the second POST (text A2) loads while a
    suspension begins: 503, no job; a GET then answers 404, never job 1 of the older text."""
    a2 = 'lemma secret_of_A: "A" sorry\nlemma newer: "True" sorry\n'
    first, r, got = _post_during_a_suspension(a2, first_text=tir.A_TEXT)
    assert first["status"] == "done"
    assert r.status_code == 503 and r.json()["state"] == "kept" and "no fill job was started" in r.json()["detail"]
    assert got.status_code == 404 and got.json()["error"] == "no_fill_job", got.json()


def test_n7_a_stop_waits_for_a_probe_in_flight_its_try0_proof_is_in_the_first_terminal_answer() -> None:
    """A4b: the probe (no ``inflight``) runs 0.5 s and finds a try0 proof; the server stops the job
    while it runs. The stop waits for the session: the first terminal answer has the proof."""
    class _Slow(_FSess):
        def fill_probe_at_command(self, index: int, subgoal: int, try0_s: int, nitpick_s: int) -> Any:
            self.probing = True  # pylint: disable=attribute-defined-outside-init
            time.sleep(0.5)
            return dict(tir.ATOM, try0="by simp")

    async def go() -> Any:
        mgr, sess = _FMgr(), _Slow()
        job = _start(mgr, sess, 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                     try0_s=1)
        await _until(lambda: getattr(sess, "probing", False))
        await asyncio.sleep(0.05)
        memory_suspension.suspend_all(mgr, "a step ran out of memory (Out of memory)")
        await _until(lambda: job.status in TERMINAL)
        first, busy = job.to_dict(), session_ops.op_lock(sess).locked()
        await asyncio.sleep(0.6)
        return first, busy, job.to_dict()

    first, busy, later = asyncio.run(go())
    r = first["results"][0]
    assert first["status"] == "error" and not busy
    assert r["outcome"] == "proved" and r["method"] == "by simp" and r["stage"] == "try0"
    assert later == first


def test_n8_a_delete_before_the_job_s_task_first_runs_gives_every_row_a_reason() -> None:
    """A6: a cancel in the same event-loop turn as start_fill, before the task's first step:
    ``cancel_job``'s own ``close_rows`` gives every row its reason, and a new job is accepted."""
    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess()
        job = _start(mgr, sess, tir.THREE, tir.THREE_CMDS)
        cancelled = await mgr.cancel_job(sess.session_id, sess, final=True)  # the task never ran
        again = _start(mgr, sess, tir.THREE, tir.THREE_CMDS)
        await _until(lambda: again.status in TERMINAL)
        return cancelled, job, sess, again

    cancelled, job, sess, again = asyncio.run(go())
    assert cancelled is True and job.status == "cancelled" and job.started_at is None
    assert [(r.outcome, r.reason) for r in job.results] == [
        ("skipped", "cancelled before this sorry was tried")] * 3
    assert job.final_check is not None and job.final_check["status"] == "not_needed"
    assert again.status == "done" and len(sess.calls) == 3  # only the second job ran steps


def test_n7b_a_stop_its_own_loop_sees_first_still_keeps_the_probe_s_try0_proof() -> None:
    """The main builder's C1: ``suspend_all`` sets ``job.cancelled`` at once and its stop's task
    comes later, so the job's own loop may see the cancel when the probe returns. The try0 proof
    the probe found still counts (J1), as when a cancel interrupts the probe (``late_probe``)."""
    class _Slow(_FSess):
        def fill_probe_at_command(self, index: int, subgoal: int, try0_s: int, nitpick_s: int) -> Any:
            self.probing = True  # pylint: disable=attribute-defined-outside-init
            time.sleep(0.3)
            return dict(tir.ATOM, try0="by simp")

    async def go() -> Any:
        mgr, sess = _FMgr(), _Slow()
        job = _start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)
        await _until(lambda: getattr(sess, "probing", False))
        job.cancelled, job.error = True, "stopped by a memory error (Out of memory)"  # no cancel_job yet
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict(), sess

    body, sess = asyncio.run(go())
    first, *rest = body["results"]
    assert body["status"] == "error" and first["outcome"] == "proved" and first["stage"] == "try0"
    assert all(r["outcome"] == "skipped" and "not tried" in r["reason"] for r in rest)
    assert not sess.calls  # no hammer step after the stop
