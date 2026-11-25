"""Round 2 fixes A4–A6 (reviewer's brief BUILDER_BRIEF_ROUND2_FIXES.md): a suspension's stop of
fill jobs. The reviewer's scratch tests (``r2audit_FILL/test_fill_r2.py`` S1, S4, S8) assert the
behaviour found on ``d727f23``; here each is copied with its assertion inverted.

A4 (FILL2-1): the stop waits for the job's last step to leave the session before the status
turns terminal. A5 (FILL2-2): a fill POST whose load runs when a suspension starts starts no job.
A6 (FILL2-3): a job stopped before its task first runs ends ``error`` with every row's reason,
and a new fill POST is accepted.
"""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from server.app.fill import fill_sorries as fs
from server.app.services import memory_suspension
from server.app.smallstep import session_ops
from server.app.fill import fill_stages
from tests import test_isolation_round as tir
from tests import test_isolation_round2_fill as t2

_cmd, _FSess, _FMgr, _start, CONJ = tir._cmd, tir._FSess, tir._FMgr, tir._start, tir.CONJ
TWO, TWO_CMDS, RELOAD = tir.TWO, tir.TWO_CMDS, tir.RELOAD
ONE, ONE_CMDS, RELOAD_ONE = t2.ONE, t2.ONE_CMDS, t2.RELOAD_ONE
NONE = t2.NONE
PROVED = {"found": True, "subgoals": 1, "results": ["Try this: by auto (1 ms)"]}


def _leaves(row: Dict[str, Any]) -> List[Any]:
    return [(lf["leaf"], lf["outcome"], lf["method"], lf["reason"]) for lf in row.get("leaves") or []]


async def _until(pred: Any, limit: float = 5.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


# --- A4–A6 ------------------------------------------------------------------------------------


def test_a4_s1_a_stopped_job_turns_terminal_only_after_its_last_step_left() -> None:
    """Leaf 1 fails; leaf 2's step runs (0.5 s) and proves it. Another session's memory error
    suspends every session while leaf 2 runs. The job turns `error` only once that step has left
    the session, so its proof is in the first terminal answer and nothing changes after it (A4)."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if not s.pass2:
            return NONE if i == 0 else {"found": True, "subgoals": 1,
                                        "results": ["Try this: by simp (1 ms)"]}
        if i == 4:
            time.sleep(0.5)
            return PROVED
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD)
        job = _start(mgr, sess, TWO, TWO_CMDS, try0_s=1, split=True)
        await _until(lambda: sess.calls and sess.calls[-1][1] == 4 and sess.calls[-1][3])
        await asyncio.sleep(0.05)
        memory_suspension.suspend_all(mgr, "a step ran out of memory (Out of memory)")
        await _until(lambda: job.status in ("done", "cancelled", "error"))
        first = job.to_dict()
        busy_at_terminal = session_ops.op_lock(sess).locked()
        await session_ops.wait_free(sess, 5)
        await asyncio.sleep(0.05)
        return first, busy_at_terminal, job.to_dict()

    first, busy, later = asyncio.run(go())
    r1, r2 = first["results"][0], later["results"][0]
    print("\nS1 first terminal read: status", first["status"], "| session busy:", busy,
          "| split", r1["split"], repr(r1["reason"])[:120], "| leaves", _leaves(r1))
    print("S1 later read:          status", later["status"], "| split", r2["split"],
          repr(r2["reason"])[:120], "| leaves", _leaves(r2))
    print("S1 patched_text first:", repr(first["patched_text"]))
    print("S1 patched_text later:", repr(later["patched_text"]))
    assert first["status"] == "error" and not busy  # terminal only once the step has left
    assert later == first  # nothing changes after the terminal status
    assert "memory error" in (first["error"] or "")



def test_a6_s8_a_job_stopped_before_its_task_runs_ends_error_with_reasons() -> None:
    """start_fill creates the task; a suspension in the same event-loop turn (before the task's
    first step) stops the job: it ends `error`, every row says why, and a new job is accepted
    (A6; the case of a DELETE in that turn is tests/test_fill_c3.py's N8)."""
    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess()
        job = _start(mgr, sess, tir.THREE, tir.THREE_CMDS)
        memory_suspension.suspend_all(mgr, "a step ran out of memory (Out of memory)")
        await asyncio.sleep(0.3)
        try:
            mgr.start_fill(sess, text=tir.THREE, commands=tir.THREE_CMDS, timeout_s=5, max_total_s=60,
                           provers="")
            second = "started"
        except ValueError as exc:
            second = f"refused ({exc})"
        return job, second, sess

    job, second, sess = asyncio.run(go())
    print("\nS8 status", job.status, "| task done", job.task.done(), "| cancelled", job.cancelled,
          "| error", (job.error or "")[:50], "| a second start_fill:", second,
          "| rows", [(r.outcome, r.reason) for r in job.results], "| steps", len(sess.calls))
    assert job.status == "error" and job.task.done() and second == "started"
    assert all(r.reason for r in job.results), [(r.outcome, r.reason) for r in job.results]
    assert "memory error" in (job.error or "")


def test_a5_s4_a_suspension_while_the_fill_post_loads_starts_no_job(monkeypatch: Any) -> None:
    """The fill POST's load runs when another session's memory error suspends every session (the
    load waits for the suspension, an event, not a fixed sleep: FILL3-5). The POST was admitted
    before; it starts no job (503 memory_pressure, state kept) and no step runs (A5)."""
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
    steps: List[float] = []
    loading, suspended = threading.Event(), threading.Event()

    def slow_load(text: str, *a: Any, **k: Any) -> Any:
        loading.set()
        suspended.wait(5)  # the load ends once the suspension began
        return plain_load(text, *a, **k)

    def hammer(*_a: Any, **_k: Any) -> Any:
        steps.append(time.time())
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    sess.load_document = slow_load  # type: ignore[method-assign]
    sess.sledgehammer_at_command = hammer  # type: ignore[method-assign]
    app.dependency_overrides[get_session_manager] = lambda: sm
    app.dependency_overrides[get_heap_pool] = lambda: object()
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            a = tir._acquire(client)  # pylint: disable=protected-access
            sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
            out: Dict[str, Any] = {}

            def post() -> None:
                out["r"] = client.post(f"/api/v1/sessions/{sid}/fill_sorries", headers=h, json={
                    "text": tir.A_TEXT, "try0_s": 0, "nitpick_s": 0, "split": False})

            th = threading.Thread(target=post)
            th.start()
            assert loading.wait(5)  # the POST holds the session and loads

            async def suspend() -> float:
                return memory_suspension.suspend_all(sm, "a step ran out of memory (Out of memory)").since

            since = client.portal.call(suspend)  # type: ignore[union-attr]
            suspended.set()
            th.join(5)
            body = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=h).json()
            time.sleep(0.3)
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.dependency_overrides.pop(get_heap_pool, None)
        app.router.lifespan_context = saved
    post = out["r"].json()
    print("\nS4 POST:", out["r"].status_code, post.get("error"), post.get("state"), "| GET", body)
    assert out["r"].status_code == 503 and post["error"] == "memory_pressure", post
    assert post["state"] == "kept" and post["suspension"]["since"] == round(since, 3), post
    assert "no fill job was started" in post["detail"], post
    assert body.get("error") == "no_fill_job", body  # no job registered
    assert steps == []  # no step ran after the suspension


# --- 2. Errors and lost sessions in pass 2 -----------------------------------------------------


# --- E2 (FILL S2): a suspension stops a parked step at once --------------------------------------


def test_e2_s2_a_suspension_stops_a_parked_step_at_once() -> None:
    """At critical every sledgehammer step parks for a slot. A suspension must stop the job at
    once (its task is cancelled), not leave the parked step until ``max_total_s``."""
    from tests.test_fill_job import _JobMgr, _Mon, _Session  # noqa: PLC0415
    from tests.test_fill_job import _cmd as _jcmd  # noqa: PLC0415
    mgr = _JobMgr()
    mgr.memory = _Mon("critical")
    sess = _Session({(2, 1): PROVED})

    async def go() -> Any:
        job = mgr.start_fill(sess, text='lemma a: "A" sorry\n',
                             commands=[_jcmd(2, "lemma", 1), _jcmd(4, "sorry", 1, col=11)],
                             timeout_s=20, max_total_s=600, provers="", try0_s=0, nitpick_s=0)
        await _until(lambda: bool(job.parked_reason))
        t0 = time.time()
        memory_suspension.suspend_all(mgr, "a step ran out of memory (Out of memory)")
        await _until(lambda: job.status in ("done", "cancelled", "error"), limit=3.0)
        return job, time.time() - t0

    job, took = asyncio.run(go())
    assert job.status == "error" and "memory error" in (job.error or ""), (job.status, job.error)
    assert took < 3.0 and sess.calls == [], (took, sess.calls)
