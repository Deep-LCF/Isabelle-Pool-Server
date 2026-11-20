"""Isolation round 2, the big-step items (reviewer, 2026-11-20; BUILDER_BRIEF_ISOLATION_ROUND2).

B2 (P7): a build that ran out of memory is no verdict on the text, so it answers
``retry: after_seconds``, not ``change_input``. The tests use a faked ``isabelle build``
(``asyncio.create_subprocess_exec`` patched) and a real ``BuildVerifier``; Isabelle's global
theories come from tests/conftest.py's fixed table."""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from server.app.dependencies import get_session_manager
from server.app.main import app
from server.app.services import build_verify
from server.app.services.build_verify import BuildVerifier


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


def test_p7_bigstep_memory_failure_answers_after_seconds(api, fake_build, tmp_path):
    """The reviewer's scratch test, inverted: a build that fails with Isabelle's out-of-memory
    line answers ``error_kind: memory`` with ``retry: after_seconds`` and ``Retry-After``."""
    fake_build["rc"] = 1
    fake_build["err"] = b"*** Out of memory\n"
    r = _post(api(_BigStepManager(tmp_path)))
    body = r.json()
    assert r.status_code == 200, body
    assert body["success"] is False and body["theory_verified"] is False
    assert body["error_kind"] == "memory"
    assert body["retry"] == "after_seconds" and body["state"] == "unchanged"
    assert r.headers.get("Retry-After") == "5"
    assert "no verdict" in (body["note"] or "")


def test_p7_an_interrupt_at_critical_memory_answers_after_seconds(api, fake_build, tmp_path):
    """The route's classifier also calls a bare ``Interrupt`` at the ``critical`` tier memory:
    the same answer."""
    fake_build["rc"] = 1
    fake_build["err"] = b"*** Interrupt\n"
    r = _post(api(_BigStepManager(tmp_path, memory_state="critical")))
    body = r.json()
    assert body["error_kind"] == "memory" and body["retry"] == "after_seconds", body


def test_p7_a_proof_failure_still_answers_change_input(api, fake_build, tmp_path):
    fake_build["rc"] = 1
    fake_build["err"] = b"*** Failed to finish proof\n*** At command \"by\"\n"
    r = _post(api(_BigStepManager(tmp_path)))
    body = r.json()
    assert body["error_kind"] is None and body["retry"] == "change_input", body
    assert body["state"] == "unchanged" and "Retry-After" not in r.headers
