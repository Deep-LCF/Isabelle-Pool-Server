"""What a big-step build answers when it could not verify (``bigstep/build_verify.py``): a memory
failure is no verdict, a build its waits cut is ``bigstep_time_cut`` beyond the setup allowance, a
memory check past the deadline is ``bigstep_busy``, and a heap build is still admitted with its slot
held."""

from __future__ import annotations

import asyncio
import concurrent.futures
import re
import time
from typing import Any, Dict

import httpx
import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.api.v1.schemas.execution_models import BigStepTheoryRequest
from server.app.bigstep import build_verify
from server.app.bigstep.build_verify import BuildVerifier
from server.app.core.config import Heap, Memory, Timeouts
from server.app.errors import BigStepBusy, MemoryPressure, Retry, SessionError, State
from server.app.heaps.heap_pool import HeapPool
from server.app.main import app
from server.app.memory import memory_monitor as mm
from server.app.memory.memory_policy import MemoryPolicy
from server.app.sessions.session_manager import SessionManager



# Isolation round 2, the big-step items (reviewer, 2026-11-20; BUILDER_BRIEF_ISOLATION_ROUND2).
#
# B2 (P7): a build that ran out of memory is no verdict on the text, so it never answers
# ``change_input`` (owner, round 2 decision 1: it answers 503 ``memory_pressure``, ``retry: unknown``). B3 (owner Q2 = (c)): a build that timed out after
# the request's waits had used more than the setup allowance did not have its full time: a server
# error (503 ``bigstep_time_cut``), not the 200 timeout. The tests use a faked ``isabelle build``
# (``asyncio.create_subprocess_exec`` patched) and a real ``BuildVerifier``; Isabelle's global
# theories come from tests/conftest.py's fixed table.

GRACE = 0.25  # scheduling slack on a loaded host


class Tracker:
    """Counts the builds that run at once (peak) and in total."""

    def __init__(self) -> None:
        self.now = self.peak = self.total = 0

    def enter(self) -> None:
        self.now += 1
        self.total += 1
        self.peak = max(self.peak, self.now)

    def leave(self) -> None:
        self.now -= 1


class FakeProc:
    """A fake `isabelle build`: answers after ``delay`` with ``rc``/``out``/``err``."""

    def __init__(self, spec: Dict[str, Any], delay: float) -> None:
        self.returncode, self._spec, self._delay = spec["rc"], spec, delay
        self.pid = 2 ** 22 + 12345  # no such process

    async def communicate(self) -> Any:
        tracker: Tracker = self._spec["tracker"]
        tracker.enter()
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
        finally:
            tracker.leave()
        return self._spec["out"], self._spec["err"]

    def kill(self) -> None:
        return None


@pytest.fixture
def fake_build(monkeypatch):
    """Every build answers per ``spec`` (the test may change it): rc, out, err, and a delay
    (``delays`` is popped per build, else ``delay``). The kill after a timeout is recorded."""
    spec: Dict[str, Any] = {"rc": 0, "out": b"Finished\n", "err": b"", "delay": 0.0,
                            "delays": [], "calls": [], "killed": [], "tracker": Tracker()}

    async def fake(*args: Any, **_: Any) -> FakeProc:
        spec["calls"].append(args)
        return FakeProc(spec, spec["delays"].pop(0) if spec["delays"] else spec["delay"])

    async def no_kill(proc: Any, mark: Any = None, reap_timeout: float = 30.0) -> None:
        spec["killed"].append(proc)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    monkeypatch.setattr(build_verify, "kill_build_tree", no_kill)
    return spec


def _text(name: str, i: int = 0) -> str:
    return f"theory {name} imports Main begin\nlemma l{i}: \"True\" by simp\nend\n"


class _Monitor:
    def __init__(self, state: str = "ok") -> None:
        self.last_state = state


class _BigStepManager:
    """Only what POST /bigstep touches: a real BuildVerifier over the faked build."""

    def __init__(self, tmp_path, verifier=None, memory_state: str = "ok"):
        self.memory = _Monitor(memory_state)
        self.verifier = verifier or BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
        self.memory_policy = MemoryPolicy(self)  # the pool's memory policy over this fake

    async def verify_big_step_build(self, *, theory_name, theory, dependencies=None, field,
                                    timeout):
        return await self.verifier.verify(theory_name=theory_name, theory_text=theory,
                                          dependencies=dependencies, field=field or "HOL",
                                          timeout=timeout)


@pytest.fixture()
def api():
    def _make(manager):
        app.dependency_overrides[get_session_manager] = lambda: manager
        return TestClient(app, raise_server_exceptions=False)

    try:
        yield _make
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


def _post(client: TestClient, name: str = "Foo", timeout: float = 60) -> Any:
    return client.post("/api/v1/sessions/bigstep",
                       json={"theory_name": name, "theory": _text(name), "timeout": timeout})


# ------------------------------------------------------- B2 (P7): a memory failure is no verdict


def test_p7_bigstep_memory_failure_is_no_verdict(api, fake_build, tmp_path):
    """The reviewer's scratch test, inverted, then the owner's decision 1 (2026-11-20): a build
    that fails with Isabelle's out-of-memory line is no verdict: 503 memory_pressure, state
    unchanged, retry unknown (no wait advised; B2's 200 after_seconds is replaced)."""
    fake_build["rc"] = 137  # killed by signal 9: a process fact (second fix round B1, MEM3-1)
    fake_build["err"] = b"*** Out of memory\n"
    mgr = _BigStepManager(tmp_path)
    mgr.verifier.oom_kills = iter([0, 1]).__next__  # the OOM-kill count rose during the build
    r = _post(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["retry"] == "unknown" and body["state"] == "unchanged"
    assert "Retry-After" not in r.headers
    assert "no verdict" in body["detail"]


def test_p7_an_interrupt_in_the_log_at_critical_decides_nothing(api, fake_build, tmp_path):
    """The log is client-shaped text: an ``Interrupt`` line in it, even at the critical tier, is
    no memory fact (second fix round B1, MEM3-1); the build is a plain failure."""
    fake_build["rc"] = 1
    fake_build["err"] = b"*** Interrupt\n"
    r = _post(api(_BigStepManager(tmp_path, memory_state="critical")))
    body = r.json()
    assert r.status_code == 200 and body.get("error_kind") is None, body


def test_p7_a_proof_failure_still_answers_change_input(api, fake_build, tmp_path):
    fake_build["rc"] = 1
    fake_build["err"] = b"*** Failed to finish proof\n*** At command \"by\"\n"
    r = _post(api(_BigStepManager(tmp_path)))
    body = r.json()
    assert body["error_kind"] is None and body["retry"] == "change_input", body
    assert body["state"] == "unchanged" and "Retry-After" not in r.headers


# ------------------------------------- B3 (Q2 = (c)): a build that did not have its full time


def _two_requests(mgr, b_timeout: float):
    """A (timeout 60) takes the one build slot; 0.1 s later B (``b_timeout``) is sent: both
    through HTTP on one event loop."""
    app.dependency_overrides[get_session_manager] = lambda: mgr

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://ips") as c:
            a = asyncio.create_task(c.post("/api/v1/sessions/bigstep", json={
                "theory_name": "A", "theory": _text("A"), "timeout": 60}))
            await asyncio.sleep(0.1)
            b = await c.post("/api/v1/sessions/bigstep", json={
                "theory_name": "B", "theory": _text("B"), "timeout": b_timeout})
            return await a, b

    try:
        return asyncio.run(run())
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


def _one_slot(tmp_path) -> _BigStepManager:
    return _BigStepManager(tmp_path, BuildVerifier(isabelle_bin="isabelle",
                                                   max_concurrent_builds=1, temp_parent=tmp_path))


def test_b3_a_build_cut_by_the_slot_wait_answers_bigstep_time_cut(fake_build, tmp_path,
                                                                  monkeypatch):
    """B waits about 0.5 s of its 1.0 s for the slot (more than the allowance, 0.2 s here),
    then its build times out: 503 bigstep_time_cut, not the 200 "retry with a larger
    timeout"."""
    monkeypatch.setattr(type(Timeouts), "BIGSTEP_SETUP_ALLOWANCE_S", 0.2, raising=False)
    fake_build["delays"] = [0.6, 5.0]  # A holds the slot 0.6 s; B's build would need 5 s
    a, b = _two_requests(_one_slot(tmp_path), 1.0)
    assert a.status_code == 200 and a.json()["success"] is True
    body = b.json()
    assert b.status_code == 503, body
    assert body["error"] == "bigstep_time_cut" and body["state"] == "unchanged"
    assert body["retry"] == "unknown" and "retry_after_s" not in body  # round 2 decision 3
    assert "Retry-After" not in b.headers
    detail = body["detail"]
    assert "nothing was verified" in detail and "no verdict" in detail, detail
    assert re.search(r"ran \d+\.\d s", detail) and re.search(r"took \d+\.\d s", detail), detail
    assert body["waited_s"] >= 0.3 and 0 < body["build_s"] < 1.0 and body["timeout_s"] == 1.0
    assert len(fake_build["calls"]) == 2 and len(fake_build["killed"]) == 1  # B's build killed


def test_b3_the_global_theory_read_counts_as_a_wait(fake_build, tmp_path, monkeypatch):
    """The first read of Isabelle's global-theory table (a JVM start) is one of the waits. The
    answer's own accounting says so (round 2 fixes E3: a wall-clock bound on the whole call
    failed under CPU load): the table read is in ``waited_s``, and the build got only what the
    1.2 s left, never its full time after the read (1.2 s: a margin of 0.8 s for a stalled
    event loop before the waits use the whole timeout)."""
    monkeypatch.setattr(type(Timeouts), "BIGSTEP_SETUP_ALLOWANCE_S", 0.2, raising=False)
    builds: list = []

    async def slow_table(_bin: str):
        await asyncio.sleep(0.4)
        return frozenset({"Main", "Pure"})

    real_wait_for = asyncio.wait_for

    async def wait_for(aw, timeout=None):  # the build's own time limit, as verify gives it
        if getattr(aw, "__qualname__", "").endswith("communicate"):
            builds.append(timeout)
        return await real_wait_for(aw, timeout)

    monkeypatch.setattr(build_verify, "global_theories", slow_table)
    monkeypatch.setattr(build_verify.asyncio, "wait_for", wait_for)
    fake_build["delay"] = 5.0
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    with pytest.raises(SessionError) as exc:
        asyncio.run(v.verify(theory_name="A", theory_text=_text("A"), field="HOL", timeout=1.2))
    assert exc.value.error_word == "bigstep_time_cut" and exc.value.status == 503
    facts = exc.value.facts
    assert facts["timeout_s"] == 1.2 and facts["waited_s"] >= 0.4  # the table read counted
    (given,) = builds
    assert abs(given + facts["waited_s"] - 1.2) < 1e-6  # the build got the rest, not 1.2 s more
    assert v._locks == {} and v.inflight == 0 and v._sem._value == v.max_concurrent_builds


def test_b3_a_build_with_its_full_time_keeps_the_200_timeout(api, fake_build, tmp_path):
    """No wait: the build had its full time, so its timeout is the server's answer on the
    text (200, retry larger_timeout), as before."""
    fake_build["delay"] = 5.0
    r = _post(api(_BigStepManager(tmp_path)), timeout=0.3)
    body = r.json()
    assert r.status_code == 200, body
    assert body["success"] is False and body["theory_verified"] is False
    assert body["retry"] == "larger_timeout" and body["state"] == "unchanged"
    assert "timed out" in body["error"] and "nothing was verified" in body["error"]
    assert "Retry-After" not in r.headers


def test_b3_a_wait_within_the_allowance_keeps_the_200_timeout(fake_build, tmp_path):
    """B waits about 0.1 s for the slot, under the default allowance: the 200 timeout."""
    fake_build["delays"] = [0.2, 5.0]
    a, b = _two_requests(_one_slot(tmp_path), 0.6)
    assert a.status_code == 200
    body = b.json()
    assert b.status_code == 200, body
    assert body["retry"] == "larger_timeout" and body["success"] is False


def test_b3_the_allowance_is_one_documented_constant():
    allowance = getattr(Timeouts, "BIGSTEP_SETUP_ALLOWANCE_S", None)
    assert allowance is not None and 0 < allowance <= 5
    doc = BigStepTheoryRequest.model_json_schema()["properties"]["timeout"]["description"]
    assert "bigstep_time_cut" in doc and "larger_timeout" in doc, doc
    assert f"{allowance:g} s" in doc, doc


# -------------------------------- E1 (BIG-2): the admission checks keep the request's deadline

MB = 1024 ** 2


OK_MEMORY = mm.MemorySnapshot(used_bytes=2048 * MB, limit_bytes=16384 * MB, source="cgroup_v2")


def _manager(snaps, slots, tmp_path) -> SessionManager:
    """A real SessionManager (no gateway) whose memory reads come from ``snaps[0]``."""
    sm = SessionManager()
    m = mm.MemoryMonitor()
    m.pressure_threshold, m.warning_threshold, m.min_available_bytes = 85.0, 70.0, 512 * MB
    m.read = lambda: snaps[0]  # type: ignore[method-assign]
    sm.memory = m
    sm.memory_management_enabled = True
    sm.build_verifier = BuildVerifier(isabelle_bin="isabelle", max_concurrent_builds=slots,
                                      temp_parent=tmp_path)
    return sm


def _assert_memory_busy(exc: BigStepBusy) -> None:
    text = str(exc)
    assert exc.status == 409 and exc.error_word == "bigstep_busy", text
    assert exc.state is State.UNCHANGED and exc.retry is Retry.UNKNOWN, text  # round 2 fixes B5
    assert "memory" in text and "build slot" not in text, text
    assert "nothing was built" in text, text


def test_b9_admission_wait_is_bounded_by_the_timeout(fake_build, tmp_path):
    """The reviewer's scratch test, inverted: the default thread pool (which the session
    operations use) is full for 1.0 s; a big-step request with a 0.3 s timeout answers within
    it, and a refusal names the memory check, not a build slot (it answered after ~1.0 s with
    "every big-step build slot stayed in use")."""
    sm = _manager([OK_MEMORY], 1, tmp_path)

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=1))
        blocker = loop.run_in_executor(None, time.sleep, 1.0)  # a session op holds the worker
        await asyncio.sleep(0.01)
        t0 = time.perf_counter()
        try:
            out: Any = await sm.verify_big_step_build(theory_name="A", theory=_text("A"),
                                                     field="HOL", timeout=0.3)
        except BigStepBusy as exc:
            out = exc
        waited = time.perf_counter() - t0
        await blocker
        return waited, out

    waited, out = asyncio.run(run())
    print(f"\ntimeout 0.3 s, answered after {waited:.2f} s: {out!r}")
    assert waited < 0.3 + GRACE, (waited, out)
    if isinstance(out, BigStepBusy):
        _assert_memory_busy(out)
    else:
        assert out.success, out  # the checks ran on their own threads: the build ran


def _slow_check(sm: SessionManager, slow_calls: set, seconds: float = 1.0) -> list:
    """``require_memory_for_build`` with the calls in ``slow_calls`` (1-based) taking
    ``seconds``; returns the list of calls made."""
    calls: list = []
    real = sm.memory_policy.require_memory_for_build

    def check(kind: str) -> None:
        calls.append(kind)
        if len(calls) in slow_calls:
            time.sleep(seconds)
        real(kind)

    sm.memory_policy.require_memory_for_build = check  # type: ignore[method-assign]
    return calls


@pytest.mark.parametrize("slow", [1, 2], ids=["first_check", "second_check"])
def test_e1_a_check_that_outlasts_the_deadline_answers_bigstep_busy(fake_build, tmp_path, slow):
    """Either admission check, slow for 1.0 s: the 0.3 s request answers 409 bigstep_busy in
    its budget, naming the memory check; nothing was built, and the slot, the lock and the
    count are free (the second check holds the slot)."""
    sm = _manager([OK_MEMORY], 1, tmp_path)
    calls = _slow_check(sm, {slow})
    bv = sm.build_verifier
    t0 = time.perf_counter()
    with pytest.raises(BigStepBusy) as exc:
        asyncio.run(sm.verify_big_step_build(theory_name="A", theory=_text("A"), field="HOL",
                                             timeout=0.3))
    assert time.perf_counter() - t0 < 0.3 + GRACE
    _assert_memory_busy(exc.value)
    assert len(calls) == slow and fake_build["calls"] == []
    assert bv._sem._value == 1 and bv._locks == {} and bv.inflight == 0


def test_e1_a_heap_build_is_still_admitted(fake_build, tmp_path, monkeypatch):
    """Heap builds share build_admit and have no request timeout: the real gate admits them
    (a check with no deadline), with the slot held, as before."""
    monkeypatch.setattr(Heap, "ALLOWED_ROOTS", [str(tmp_path)])
    sm = _manager([OK_MEMORY], 1, tmp_path)
    calls = _slow_check(sm, set())
    pool = HeapPool(state_dir=str(tmp_path / "state"), allowed_roots=[str(tmp_path)])
    proj = tmp_path / "pa"
    proj.mkdir()
    (proj / "Bar.thy").write_text("theory Bar imports Main begin\nend\n")
    entry = asyncio.run(pool.build("alpha", str(proj), "Hp0",
                                   admit=lambda: sm.memory_policy.build_admit("heap")))
    assert entry["status"] == "ready" and calls == ["heap"] and len(fake_build["calls"]) == 1


# ------------------------------- E2 (B9 test gap): no room is refused before the slot queue


def test_e2_no_memory_room_is_refused_before_it_queues(fake_build, tmp_path, monkeypatch):
    """A holds the one build slot for 1.0 s; memory is critical when B comes. The first
    admission check refuses B at once (503 memory_pressure) while A still builds: B never
    waits in the slot queue. Without the first check B waits for A's slot and is refused only
    by the second check, after A ended (the "first admission removed" mutant, BIG.md)."""
    critical = mm.MemorySnapshot(used_bytes=15000 * MB, limit_bytes=16384 * MB,
                                 source="cgroup_v2")
    snaps = [OK_MEMORY]
    sm = _manager(snaps, 1, tmp_path)
    calls = _slow_check(sm, set())
    fake_build["delays"] = [1.0]

    async def run():
        a = asyncio.create_task(sm.verify_big_step_build(
            theory_name="A", theory=_text("A"), field="HOL", timeout=60))
        await asyncio.sleep(0.1)  # A passed both checks and builds, holding the slot
        snaps[0] = critical
        t0 = time.perf_counter()
        with pytest.raises(MemoryPressure) as exc:
            await sm.verify_big_step_build(theory_name="B", theory=_text("B"), field="HOL",
                                           timeout=60)
        waited, a_running = time.perf_counter() - t0, not a.done()
        return exc.value, waited, a_running, await a

    exc, waited, a_running, a_res = asyncio.run(run())
    print(f"\nB refused after {waited:.2f} s; A still building then: {a_running}; "
          f"checks {calls}")
    assert a_running and waited < 0.5, (waited, a_running)
    assert exc.state is State.UNCHANGED and exc.retry is Retry.UNKNOWN  # round 2 decision 3
    assert calls == ["bigstep", "bigstep", "bigstep"]  # A's two checks, B's first
    assert a_res.success and fake_build["tracker"].total == 1  # B never built
    assert sm.build_verifier.inflight == 0 and sm.build_verifier._locks == {}


# The owner's decisions on isolation round 2's open items (2026-11-20), server side.
#
# R3 (item 3): "it is up to the caller whether to retry, so no automatic retry should be allowed".
# The memory answers (503 ``memory_pressure``, 503 ``pool_full``, 503 ``bigstep_time_cut``) say
# ``retry: unknown`` (a new word: the server cannot tell whether a retry helps; the caller decides
# from the facts) with no ``retry_after_s`` and no ``Retry-After``; the server's own memory re-reads
# before a refusal are gone.
#
# R2 (item 2 (b)): a big-step build that timed out was cut short (503 ``bigstep_time_cut``) only
# when its waits took more than max(1 s, 5 % of the timeout).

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
    project = str(Path(__file__).resolve().parents[2] / "examples" / "heap_demo_project")
    return client.post("/api/v1/heaps/build", json={"task_group": "alpha", "project": project})
