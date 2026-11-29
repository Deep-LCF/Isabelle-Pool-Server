"""Big-step verification by an Isabelle build (``bigstep/build_verify.py``): the answer's mode, the
cache keyed by everything the build reads, the bounded timeout and its waits, the walk fields left
null."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from server.app.api.v1.deps import get_session_manager
from server.app.api.v1.schemas.execution_models import BigStepTheoryRequest, CommandResponse
from server.app.api.v1.schemas.heap_models import HeapBuildRequest
from server.app.bigstep import build_verify
from server.app.bigstep.build_verify import BuildVerifier
from server.app.core.config import Heap, Memory, Server, Timeouts
from server.app.errors import BigStepBusy, MemoryPressure, Retry, State
from server.app.heaps.heap_pool import HeapPool
from server.app.main import app
from server.app.memory import memory_monitor as mm
from server.app.sessions.session_manager import SessionManager


# The pre-merge round after the re-audit (REVIEW_FULL_OPERATION_ROUND2.md §2, G1–G6), host side:
# one section per item, each failing before its fix. Agent F's scenario tests and the missing
# tests of G5 are in tests/test_full_operation_fixes.py; the arbiter's tests (G1's other half, G2)
# are in the evaluation repository.


@pytest.mark.parametrize("allow_ml, mode", [(True, "build_permissive"), (False, "build_strict")])
def test_g6_big_step_s_mode_names_the_server_s_mode(
    fake_build,
    monkeypatch,
    tmp_path,  # noqa: F811
    allow_ml: bool,
    mode: str,
) -> None:
    """Big-step's `mode` read `build_strict` in both modes (re-audit §3 G6)."""
    from server.app.core.config import Server  # pylint: disable=import-outside-toplevel
    from server.app.bigstep import build_verify  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", allow_ml)
    monkeypatch.setattr(build_verify, "_GLOBAL_THEORIES", frozenset({"Main"}))
    fake_build.update(rc=1, out=b"", err=b'*** Bad theory name "U" for file "T.thy"\n')
    v = build_verify.BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    r = asyncio.run(
        v.verify(
            theory_name="T",
            theory_text="theory U imports Main begin\nend\n",
            dependencies=["Main"],
            field="HOL",
            timeout=60,
        )
    )  # Isabelle refuses it
    assert r.mode == mode and r.theory_verified is False, r


# Isolation round, Part B (reviewer, 2026-11-20): big-step answers that were wrong.
#
# B3 (P6): the cache key left out ``theory_name`` and had no cap. B4 (P2): big-step answers carried
# the walk fields' clean values although no walk ran. B9 (P3, P4, P5): ``timeout`` had no bounds and
# did not cover the waits, and the memory gate ran before the slot wait, so queued builds started on
# an old check. The tests use a faked ``isabelle build``
# (``asyncio.create_subprocess_exec`` patched) and a real ``BuildVerifier``; Isabelle's global
# theories come from tests/conftest.py's fixed table.


class FakeProc:
    """A fake `isabelle build`: answers after ``delay`` with ``rc``/``out``/``err``."""

    def __init__(self, rc: int, out: bytes, err: bytes, delay: float, tracker: "Tracker") -> None:
        self.returncode, self._out, self._err, self._delay = rc, out, err, delay
        self.pid = 2**22 + 12345  # no such process
        self.tracker = tracker

    async def communicate(self) -> Any:
        self.tracker.enter()
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
        finally:
            self.tracker.leave()
        return self._out, self._err

    def kill(self) -> None:
        return None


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


@pytest.fixture
def fake_build(monkeypatch):
    """Every build answers per ``spec`` (the test may change it): rc, out, err, and a delay
    (``delays`` is popped per build, else ``delay``)."""
    spec: Dict[str, Any] = {
        "rc": 0,
        "out": b"Finished\n",
        "err": b"",
        "delay": 0.0,
        "delays": [],
        "calls": [],
        "killed": [],
        "tracker": Tracker(),
    }

    async def fake(*args: Any, **_: Any) -> FakeProc:
        spec["calls"].append(args)
        delay = spec["delays"].pop(0) if spec["delays"] else spec["delay"]
        return FakeProc(spec["rc"], spec["out"], spec["err"], delay, spec["tracker"])

    async def no_kill(proc: Any, mark: Any = None, reap_timeout: float = 30.0) -> None:
        spec["killed"].append(proc)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    monkeypatch.setattr(build_verify, "kill_build_tree", no_kill)
    return spec


def _text(name: str, i: int = 0) -> str:
    return f'theory {name} imports Main begin\nlemma l{i}: "True" by simp\nend\n'


FOO = _text("Foo")


# ------------------------------------------------------------------- B3 (P6): the cache


def test_b3_a_cached_success_is_not_served_under_another_name(fake_build, tmp_path):
    """`theory Foo` verified as Foo, then the same text as Bar: built again, so Isabelle's build
    refuses the name ("Bad theory name", Pure/Thy/thy_header.scala), as on a fresh server (it
    was a cached success). Big-step reads no header itself."""
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def run():
        first = await v.verify(theory_name="Foo", theory_text=FOO, field="HOL", timeout=60)
        fake_build.update(
            rc=1,
            out=b"",
            err=b'*** Bad theory name "Foo" for file "Bar.thy" (line 1 of "Bar.thy")\n',
        )  # Isabelle's own refusal
        other = await v.verify(theory_name="Bar", theory_text=FOO, field="HOL", timeout=60)
        again = await v.verify(theory_name="Foo", theory_text=FOO, field="HOL", timeout=60)
        return first, other, again

    first, other, again = asyncio.run(run())
    assert first.success and first.theory_verified
    assert not other.success and not other.theory_verified
    assert 'Bad theory name "Foo" for file "Bar.thy"' in (other.error or "")
    assert again.success and again.execution_time == 0.0  # the same name still hits
    assert len(fake_build["calls"]) == 2  # Foo, then Bar: no header read stands in for the build


def test_b3_the_cache_is_keyed_by_field(fake_build, tmp_path):
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def run():
        await v.verify(theory_name="Foo", theory_text=FOO, field="HOL", timeout=60)
        await v.verify(theory_name="Foo", theory_text=FOO, field="HOL-Library", timeout=60)

    asyncio.run(run())
    assert len(fake_build["calls"]) == 2  # another parent session: another build


def test_b3_cache_and_locks_are_bounded(fake_build, tmp_path, monkeypatch):
    """An LRU cache with a cap (set small here), and no per-text lock left behind a build."""
    monkeypatch.setattr(build_verify, "CACHE_SIZE", 3, raising=False)
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def run(ok: bool, first: int, n: int):
        fake_build["rc"] = 0 if ok else 1
        for i in range(first, first + n):
            await v.verify(theory_name="Foo", theory_text=_text("Foo", i), field="HOL", timeout=60)

    asyncio.run(run(True, 0, 3))
    asyncio.run(run(True, 0, 1))  # a hit on the oldest makes it the newest
    asyncio.run(run(True, 3, 2))  # two more: the two least recently used leave
    assert len(v._cache) == 3
    built = len(fake_build["calls"])
    asyncio.run(run(True, 0, 1))  # still cached
    assert len(fake_build["calls"]) == built
    asyncio.run(run(True, 1, 1))  # evicted: built again
    assert len(fake_build["calls"]) == built + 1
    asyncio.run(run(False, 10, 5))  # failures are not cached
    assert len(v._cache) == 3
    assert len(v._locks) == 0  # each lock went with its build


# ------------------------------------------------- B4 (P2): no walk, so no walk values

CHEAT = (
    "theory Cheat imports Main begin\ndeclare [[quick_and_dirty]]\n"
    'lemma f: "False" sorry\nend\n'
)  # tests/live/verdict_corpus.py, declared_quick_and_dirty


class _Monitor:
    last_state = "ok"


class _BigStepManager:
    """Only what POST /bigstep touches: a real BuildVerifier over the faked build."""

    def __init__(self, tmp_path, verifier=None):
        self.memory = _Monitor()
        self.verifier = verifier or BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
        self.seen = []

    async def verify_big_step_build(
        self, *, theory_name, theory, dependencies=None, field, timeout
    ):
        self.seen.append(timeout)
        return await self.verifier.verify(
            theory_name=theory_name,
            theory_text=theory,
            dependencies=dependencies,
            field=field or "HOL",
            timeout=timeout,
        )


@pytest.fixture()
def api():
    def _make(manager):
        app.dependency_overrides[get_session_manager] = lambda: manager
        return TestClient(app, raise_server_exceptions=False)

    try:
        yield _make
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


WALK_FIELDS = ("used_sorry", "oracles", "failed_proofs")


@pytest.mark.parametrize("rc", [0, 1])
def test_b4_bigstep_answers_null_walk_fields(api, fake_build, tmp_path, monkeypatch, rc):
    """A permissive build passes this cheat (faked here); the answer must not read "a walk ran
    and found nothing". The cache hit (second call) answers the same."""
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True, raising=False)
    fake_build["rc"] = rc
    client = api(_BigStepManager(tmp_path))
    for _ in range(2):
        r = client.post(
            "/api/v1/sessions/bigstep",
            json={"theory_name": "Cheat", "theory": CHEAT, "timeout": 60},
        )
        body = r.json()
        assert r.status_code == 200, body
        assert body["success"] is (rc == 0)
        assert {k: body[k] for k in WALK_FIELDS} == {k: None for k in WALK_FIELDS}, body


def test_b4_small_step_defaults_and_field_docs():
    """Step, chunk and document answers keep their values (the routes set them; the defaults
    stay false / [] / []), and the field docs say what null means."""
    plain = CommandResponse(success=True, subgoals=[], execution_time=0.0)
    assert (plain.used_sorry, plain.oracles, plain.failed_proofs) == (False, [], [])
    props = CommandResponse.model_json_schema()["properties"]
    for k in WALK_FIELDS:
        assert "null: no walk ran" in props[k]["description"], k
        assert "big-step" in props[k]["description"], k


# ----------------------------------- B9 (P3, P4, P5): the timeout, the waits, the admission

ROOT = Path(__file__).resolve().parents[2]


MB = 1024**2


GRACE = 0.25  # scheduling slack on a loaded host


def test_b9_the_timeout_is_bounded_and_finite():
    cap = Timeouts.REQUEST_CAP_S
    for t in (0, -1, cap + 1, float("inf"), float("nan"), "inf", "nan"):
        with pytest.raises(ValidationError):
            BigStepTheoryRequest(theory_name="T", theory=_text("T"), timeout=t)
    for raw in ('"Infinity"', '"NaN"', "1e12"):
        with pytest.raises(ValidationError):
            BigStepTheoryRequest.model_validate_json(
                '{"theory_name": "T", "theory": "theory T imports Main begin end", '
                f'"timeout": {raw}}}'
            )
    assert BigStepTheoryRequest(theory_name="T", theory=_text("T"), timeout=cap).timeout == cap
    assert 0 < BigStepTheoryRequest(theory_name="T", theory=_text("T")).timeout <= cap


def test_b9_a_default_above_the_cap_is_clamped():
    code = (
        "from server.app.core.config import Timeouts\n"
        "from server.app.api.v1.schemas.execution_models import BigStepTheoryRequest as R\n"
        "assert Timeouts.BIGSTEP_DEFAULT == Timeouts.REQUEST_CAP_S == 3600.0\n"
        "assert R(theory_name='T', theory='theory T imports Main begin end').timeout == 3600.0\n"
    )
    env = {
        **os.environ,
        "ISABELLE_TIMEOUT_BIGSTEP": "7200",
        "ISABELLE_REQUEST_TIMEOUT_CAP": "3600",
        "PYTHONPATH": str(ROOT),
    }
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]


def test_b9_the_route_refuses_an_unbounded_timeout(api, fake_build, tmp_path):
    mgr = _BigStepManager(tmp_path)
    client = api(mgr)
    for raw in ("1e12", "0", "-3", "NaN", "Infinity"):
        r = client.post(
            "/api/v1/sessions/bigstep",
            headers={"Content-Type": "application/json"},
            content='{"theory_name": "Foo", "theory": "theory Foo imports Main begin\\n'
            f'end\\n", "timeout": {raw}}}',
        )
        assert r.status_code == 422, (raw, r.text)  # NaN: the 422's echo used to fail (500)
        assert r.json()["error"] == "invalid_request" and r.json()["state"] == "unchanged"
    assert mgr.seen == [] and fake_build["calls"] == []  # nothing reached the build


def _assert_busy(exc: BigStepBusy) -> None:
    assert exc.error_word == "bigstep_busy" and exc.status == 409
    assert exc.state is State.UNCHANGED and exc.retry is Retry.AFTER_SECONDS and exc.retry_after_s
    assert "nothing was built" in str(exc)


def test_b9_the_slot_wait_counts_in_the_budget(fake_build, tmp_path):
    fake_build["delays"] = [0.8, 0.05]  # A holds the one slot 0.8 s
    v = BuildVerifier(isabelle_bin="isabelle", max_concurrent_builds=1, temp_parent=tmp_path)

    async def run():
        a = asyncio.create_task(
            v.verify(theory_name="A", theory_text=_text("A"), field="HOL", timeout=60)
        )
        await asyncio.sleep(0.05)
        t0 = time.perf_counter()
        with pytest.raises(BigStepBusy) as exc:
            await v.verify(theory_name="B", theory_text=_text("B"), field="HOL", timeout=0.2)
        waited = time.perf_counter() - t0
        calls = len(fake_build["calls"])
        await a
        return exc.value, waited, calls

    exc, waited, calls = asyncio.run(run())
    _assert_busy(exc)
    assert "build slot" in str(exc)
    assert waited < 0.2 + GRACE and calls == 1  # B answered in its budget; it built nothing


def test_b9_the_same_text_lock_wait_counts_in_the_budget(fake_build, tmp_path):
    fake_build["delays"] = [0.8, 0.8]
    fake_build["rc"] = 1  # A fails, so B would build again after it
    v = BuildVerifier(isabelle_bin="isabelle", max_concurrent_builds=4, temp_parent=tmp_path)

    async def run():
        a = asyncio.create_task(
            v.verify(theory_name="A", theory_text=_text("A"), field="HOL", timeout=60)
        )
        await asyncio.sleep(0.05)
        t0 = time.perf_counter()
        with pytest.raises(BigStepBusy) as exc:
            await v.verify(theory_name="A", theory_text=_text("A"), field="HOL", timeout=0.3)
        waited = time.perf_counter() - t0
        calls = len(fake_build["calls"])
        await a
        return exc.value, waited, calls

    exc, waited, calls = asyncio.run(run())
    _assert_busy(exc)
    assert "same text" in str(exc)
    assert waited < 0.3 + GRACE and calls == 1
    assert v._locks == {}


def test_b9_the_build_gets_what_the_wait_left(fake_build, tmp_path):
    fake_build["delays"] = [0.4, 0.6]  # B waits 0.35 s for the slot, then its build needs 0.6 s
    v = BuildVerifier(isabelle_bin="isabelle", max_concurrent_builds=1, temp_parent=tmp_path)

    async def run():
        a = asyncio.create_task(
            v.verify(theory_name="A", theory_text=_text("A"), field="HOL", timeout=60)
        )
        await asyncio.sleep(0.05)
        t0 = time.perf_counter()
        b = await v.verify(theory_name="B", theory_text=_text("B"), field="HOL", timeout=0.7)
        waited = time.perf_counter() - t0
        await a
        return b, waited

    b, waited = asyncio.run(run())
    assert not b.success and "timed out" in (b.error or "") and b.retry == "larger_timeout"
    assert waited < 0.7 + GRACE  # not 0.35 s of waiting plus a whole 0.7 s build budget
    assert len(fake_build["killed"]) == 1


def test_b9_the_busy_answer_follows_the_caller_contract(fake_build, tmp_path):
    """Through HTTP, two requests on one loop: B's 409 says why, the state and when to retry."""
    fake_build["delays"] = [0.8, 0.05]
    mgr = _BigStepManager(
        tmp_path,
        BuildVerifier(isabelle_bin="isabelle", max_concurrent_builds=1, temp_parent=tmp_path),
    )
    app.dependency_overrides[get_session_manager] = lambda: mgr

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://ips") as c:
            a = asyncio.create_task(
                c.post(
                    "/api/v1/sessions/bigstep",
                    json={"theory_name": "A", "theory": _text("A"), "timeout": 60},
                )
            )
            await asyncio.sleep(0.1)
            b = await c.post(
                "/api/v1/sessions/bigstep",
                json={"theory_name": "B", "theory": _text("B"), "timeout": 0.2},
            )
            return await a, b

    try:
        a, b = asyncio.run(run())
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    assert a.status_code == 200 and a.json()["success"] is True
    body = b.json()
    assert b.status_code == 409, body
    assert body["error"] == "bigstep_busy" and body["state"] == "unchanged"
    assert body["retry"] == "after_seconds" and body["retry_after_s"] > 0
    assert b.headers["Retry-After"] == str(body["retry_after_s"]) and body["detail"]
    assert len(fake_build["calls"]) == 1


def _manager(snaps, slots, tmp_path) -> SessionManager:
    sm = SessionManager()  # no gateway, no startup
    m = mm.MemoryMonitor()
    m.pressure_threshold, m.warning_threshold, m.min_available_bytes = 85.0, 70.0, 512 * MB
    m.read = lambda: snaps[0]  # type: ignore[method-assign]
    sm.memory = m
    sm.memory_management_enabled = True
    sm.build_verifier = BuildVerifier(
        isabelle_bin="isabelle", max_concurrent_builds=slots, temp_parent=tmp_path
    )
    return sm


def test_b9_a_queued_build_is_admitted_again_at_its_start(fake_build, tmp_path, monkeypatch):
    ok = mm.MemorySnapshot(used_bytes=2048 * MB, limit_bytes=16384 * MB, source="cgroup_v2")
    critical = mm.MemorySnapshot(used_bytes=15000 * MB, limit_bytes=16384 * MB, source="cgroup_v2")
    snaps = [ok]
    sm = _manager(snaps, 1, tmp_path)  # the default: one big-step slot
    fake_build["delays"] = [0.4, 0.05]

    async def run():
        a = asyncio.create_task(
            sm.verify_big_step_build(theory_name="A", theory=_text("A"), field="HOL", timeout=60)
        )
        await asyncio.sleep(0.05)
        b = asyncio.create_task(
            sm.verify_big_step_build(theory_name="B", theory=_text("B"), field="HOL", timeout=60)
        )
        await asyncio.sleep(0.1)  # B passed the first check and waits for the slot
        snaps[0] = critical  # memory goes critical while B waits
        a_res = await a
        with pytest.raises(MemoryPressure):
            await b
        return a_res

    assert asyncio.run(run()).success
    assert fake_build["tracker"].total == 1  # B never started
    assert sm.build_verifier.inflight == 0


def test_b9_a_heap_build_is_admitted_again_with_its_slot_held(fake_build, tmp_path, monkeypatch):
    """Two heap builds, one build slot: the second meets critical memory when its slot comes
    and is refused before it writes anything (it used to build)."""
    from server.app.api.v1.routes import heaps as heap_routes

    monkeypatch.setattr(Heap, "ALLOWED_ROOTS", [str(tmp_path)])
    monkeypatch.setattr(Heap, "MAX_CONCURRENT_BUILDS", 1)
    fake_build["delays"] = [0.4, 0.05]
    pool = HeapPool(state_dir=str(tmp_path / "state"), allowed_roots=[str(tmp_path)])
    projects = []
    for name in ("pa", "pb"):
        proj = tmp_path / name
        proj.mkdir()
        (proj / "Bar.thy").write_text("theory Bar imports Main begin\nend\n")
        projects.append(str(proj))
    state = {"critical": False, "checks": []}

    class _Gate:
        memory_policy = property(lambda self: self)  # the pool and its memory policy, in one fake

        async def build_admit(self, kind, within=None):
            if within is not None:  # the route's first check, bounded (round 2 decision 4 (b))
                state["checks"].append(("first", kind))
                return
            state["checks"].append(("slot", kind))
            if state["critical"]:
                raise MemoryPressure("no room", facts={"state": "critical"})

    def request(i):
        return HeapBuildRequest(task_group="alpha", project=projects[i], session_name=f"Hp{i}")

    async def run():
        a = asyncio.create_task(heap_routes.build_heap(request(0), pool, session_manager=_Gate()))
        await asyncio.sleep(0.05)
        b = asyncio.create_task(heap_routes.build_heap(request(1), pool, session_manager=_Gate()))
        await asyncio.sleep(0.1)
        state["critical"] = True
        a_out = await a
        with pytest.raises(MemoryPressure):
            await b
        return a_out

    assert asyncio.run(run()).status == "ready"
    assert len(fake_build["calls"]) == 1
    assert pool.get("alpha", projects[1]) is None  # nothing written for B
    assert ("slot", "heap") in state["checks"] and ("first", "heap") in state["checks"]
