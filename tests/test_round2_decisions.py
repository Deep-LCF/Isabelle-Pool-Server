"""The owner's decisions on isolation round 2's open items (2026-11-20), server side.

R3 (item 3): "it is up to the caller whether to retry, so no automatic retry should be allowed".
The memory answers (503 ``memory_pressure``, 503 ``pool_full``, 503 ``bigstep_time_cut``) say
``retry: unknown`` (a new word: the server cannot tell whether a retry helps; the caller decides
from the facts) with no ``retry_after_s`` and no ``Retry-After``; the server's own memory re-reads
before a refusal are gone.

R2 (item 2 (b)): a big-step build that timed out was cut short (503 ``bigstep_time_cut``) only
when its waits took more than max(1 s, 5 % of the timeout).
"""
from __future__ import annotations

import json
from typing import Any

from server.app.api.v1.answers import exception_answer
from server.app.api.v1.schemas.answer_fields import ANSWER_RETRY
from server.app.errors import (BigStepTimeCut, MemoryPressure, PoolExhausted, Retry,
                               failure_body)
from tests.test_isolation_round2_bigstep import fake_build  # noqa: F401  (a fixture)


def _answer(exc: Any) -> tuple[dict[str, Any], dict[str, str]]:
    resp = exception_answer(exc, "fallback")
    return json.loads(bytes(resp.body)), dict(resp.headers)


# ---- R3: the retry word `unknown`, the memory answers without a wait ---------------------------


def test_r3_the_contract_has_the_word_unknown():
    assert Retry("unknown") is Retry.UNKNOWN
    assert failure_body("x", "d", "unchanged", Retry.UNKNOWN)["retry"] == "unknown"
    assert "unknown" in ANSWER_RETRY


def test_r3_memory_pressure_says_unknown_with_no_wait():
    body, headers = _answer(MemoryPressure("no room", facts={"state": "critical",
                                                             "retry_after_s": 5}))
    assert (body["error"], body["retry"]) == ("memory_pressure", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers
    assert body["memory_state"] == "critical"


def test_r3_pool_full_says_unknown_with_no_wait():
    body, headers = _answer(PoolExhausted("the pool is full"))
    assert (body["error"], body["retry"]) == ("pool_full", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers


def test_r3_bigstep_time_cut_says_unknown_with_no_wait():
    body, headers = _answer(BigStepTimeCut("cut", build_s=3.0, waited_s=9.0, timeout_s=12.0))
    assert (body["error"], body["retry"]) == ("bigstep_time_cut", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers
    assert body["waited_s"] == 9.0


def test_r3_no_memory_answer_text_prescribes_a_wait():
    """The words a memory refusal carries leave the choice to the caller."""
    import inspect  # noqa: PLC0415

    from server.app.memory import memory_policy  # noqa: PLC0415
    from server.app.automation import sledgehammer_slots  # noqa: PLC0415
    from server.app.bigstep import build_verify  # noqa: PLC0415
    for mod in (memory_policy, sledgehammer_slots, build_verify):
        src = inspect.getsource(mod).lower()
        assert "try again later" not in src, mod.__name__
        assert "retry after {" not in src and "retry_after_s=int(" not in src, mod.__name__


def test_r3_a_refused_create_reads_memory_once_and_never_waits(monkeypatch):
    """The server's own re-reads before refusing a create are gone (decision 3): one relief
    (evict idle sessions, read again) decides; a refusal comes at once, with no sleep."""
    import asyncio  # noqa: PLC0415

    from server.app.memory import memory_monitor as mm  # noqa: PLC0415
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415
    from tests.memory.test_external_pressure import _FakeGateway, _monitor, _snap  # noqa: PLC0415

    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.read = lambda: _snap(13900, 14336)  # type: ignore[method-assign]  # 97 %: no room
    sm.gateway = _FakeGateway()
    sm.gateway_life.ensure = lambda: None  # type: ignore[method-assign]
    reads: list[int] = []
    real_read = sm.memory.read

    def read() -> Any:
        reads.append(1)
        return real_read()

    sm.memory.read = read  # type: ignore[method-assign]
    slept: list[float] = []
    real_sleep = asyncio.sleep

    async def no_sleep(s: float, *a: Any, **k: Any) -> Any:
        slept.append(s)
        return await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    assert mm  # the monitor module is the one the manager reads through

    async def create() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id="L1")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(create())
    assert type(got).__name__ == "MemoryPressure", got
    assert len(reads) == 1, reads  # the plan refuses on one fresh reading, closing nothing (M3)
    assert not [s for s in slept if s >= 1.0], slept
    assert sm.gateway.created == 0


# ---- R2 (item 2 (b)): the setup allowance is relative to the timeout -------------------------


def test_r2_the_allowance_is_the_larger_of_one_second_and_five_percent():
    from server.app.core.config import Timeouts  # noqa: PLC0415
    from server.app.bigstep.build_verify import setup_allowance  # noqa: PLC0415
    assert Timeouts.BIGSTEP_SETUP_ALLOWANCE_S == 1.0
    assert Timeouts.BIGSTEP_SETUP_ALLOWANCE_FRACTION == 0.05
    assert setup_allowance(10.0) == 1.0     # short requests: the 1 s floor
    assert setup_allowance(600.0) == 30.0   # a 600 s request may wait 30 s and keep its verdict
    assert setup_allowance(20.0) == 1.0


def _two_builds(tmp_path, monkeypatch, b_timeout: float) -> Any:
    """A takes the one build slot for 0.6 s; B (``b_timeout``) waits for it, then its build
    times out. Scaled: a 0.1 s floor and 50 % of the timeout."""
    from server.app.core.config import Timeouts  # noqa: PLC0415
    from tests.test_isolation_round2_bigstep import _one_slot, _two_requests  # noqa: PLC0415
    monkeypatch.setattr(type(Timeouts), "BIGSTEP_SETUP_ALLOWANCE_S", 0.1, raising=False)
    monkeypatch.setattr(type(Timeouts), "BIGSTEP_SETUP_ALLOWANCE_FRACTION", 0.5, raising=False)
    return _two_requests(_one_slot(tmp_path), b_timeout)


def test_r2_a_wait_under_the_fraction_keeps_the_verdict(fake_build, tmp_path, monkeypatch):
    """B waits about 0.5 s of 1.6 s: more than the floor, less than half: the build had its
    full time in the owner's sense, so the 200 timeout (retry larger_timeout) stands."""
    fake_build["delays"] = [0.6, 5.0]
    a, b = _two_builds(tmp_path, monkeypatch, 1.6)
    body = b.json()
    assert a.status_code == 200 and b.status_code == 200, body
    assert body["retry"] == "larger_timeout" and body["success"] is False


def test_r2_a_wait_over_the_fraction_is_cut(fake_build, tmp_path, monkeypatch):
    """B waits about 0.5 s of 0.8 s: more than half: 503 bigstep_time_cut."""
    fake_build["delays"] = [0.6, 5.0]
    _a, b = _two_builds(tmp_path, monkeypatch, 0.8)
    assert b.status_code == 503 and b.json()["error"] == "bigstep_time_cut", b.json()


# ---- R4 (item 4 (b)): the heap route's first memory check, on the admission threads, bounded --


def _heap_client(check: Any) -> Any:
    """POST /api/v1/heaps/build against a real SessionManager whose build memory check is
    ``check(kind)``; the heap pool must not start a build (it records the attempt)."""
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from server.app.api.v1.deps import get_heap_pool, get_session_manager  # noqa: PLC0415
    from server.app.main import app  # noqa: PLC0415
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415

    sm = SessionManager()  # no gateway
    sm.memory_management_enabled = True
    sm.memory_policy.require_memory_for_build = check  # type: ignore[method-assign]
    started: list[str] = []

    class _Pool:
        def get(self, task_group: str, project: str) -> None:
            return None

        async def build(self, *a: Any, **k: Any) -> Any:
            started.append("build")
            from server.app.heaps.heap_errors import HeapBuildInProgress  # noqa: PLC0415
            raise HeapBuildInProgress("stub: the test stops here")

    app.dependency_overrides[get_session_manager] = lambda: sm
    app.dependency_overrides[get_heap_pool] = lambda: _Pool()
    return TestClient(app, raise_server_exceptions=False), started, app


def _heap_post(client: Any) -> Any:
    from pathlib import Path  # noqa: PLC0415
    project = str(Path(__file__).resolve().parents[1] / "examples" / "heap_demo_project")
    return client.post("/api/v1/heaps/build", json={"task_group": "alpha", "project": project})


def test_r4_the_first_heap_check_runs_on_the_admission_threads():
    import threading  # noqa: PLC0415
    threads: list[str] = []
    client, started, app = _heap_client(lambda kind: threads.append(threading.current_thread().name))
    try:
        _heap_post(client)
    finally:
        app.dependency_overrides.clear()
    assert threads and threads[0].startswith("ips-build-admit"), threads
    assert started == ["build"]


def test_r4_a_first_heap_check_that_does_not_finish_in_time_is_refused(monkeypatch):
    import time  # noqa: PLC0415

    from server.app.core.config import Heap  # noqa: PLC0415
    monkeypatch.setattr(type(Heap), "ADMISSION_WAIT_S", 0.2, raising=False)
    client, started, app = _heap_client(lambda kind: time.sleep(1.0))
    try:
        t0 = time.monotonic()
        r = _heap_post(client)
        took = time.monotonic() - t0
    finally:
        app.dependency_overrides.clear()
    body = r.json()
    assert r.status_code == 409 and body["error"] == "heap_busy", body
    assert body["state"] == "unchanged" and body["retry"] == "unknown", body
    assert "memory" in body["detail"] and "nothing was built" in body["detail"], body
    assert took < 0.8, took
    assert started == []
