"""A timed-out answer carries the memory facts the server has (``docs/MEMORY.md``, "A timed-out
answer").

Every answer whose ``retry`` is ``larger_timeout`` (a step, a chunk, a document load, a
diagnostic, a tip Sledgehammer, a big-step build) keeps "timed out" and ``retry:
larger_timeout`` and adds ``memory_state`` (a fresh reading of the tier when the call ended) and
the session's latest heap reading with its age (``heap_mb``, ``probe_age_s``; None for a
big-step build, which has no session). Any other answer has them None. Both MCP servers pass the
fields through and add one line when ``memory_state`` is critical; neither repeats the call.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.main import app
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.memory.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401  (fixture)

HEAP = "size_heap=314572800\nage_ms=2000"  # 300 MB, read 2 s before


class _Mon:
    """A monitor whose fresh reading says ``tier``."""

    last_state = "ok"

    def __init__(self, tier: str) -> None:
        self.tier, self.reads = tier, 0

    def read(self) -> Any:
        self.reads += 1
        return object()

    def state_for(self, _snap: Any) -> str:
        return self.tier


def _setup(tier: str = "warning") -> Any:
    s = _session()
    s.prover.record_heap(HEAP)
    mgr = _Manager(s)
    mgr.memory = _Mon(tier)
    return s, mgr


TIMED_OUT = SmallStepExecuteResult(
    success=False, error="timed out after 1.0 s", subgoals=[], execution_time=1.0, timed_out=True
)


def _facts(body: Dict[str, Any], tier: str) -> None:
    assert body["retry"] == "larger_timeout", body
    assert body["memory_state"] == tier, body
    assert body["heap_mb"] == 300.0 and 1.0 <= body["probe_age_s"] < 30.0, body


def test_a_timed_out_step_carries_the_tier_and_the_heap(api):
    s, mgr = _setup("warning")
    s.canned_step = TIMED_OUT
    body = (
        api(mgr)
        .post(f"/api/v1/sessions/{SID}/commands", json={"command": "by auto"}, headers=LEASE)
        .json()
    )
    _facts(body, "warning")
    assert "timed out" in body["error"] and mgr.memory.reads >= 1


def test_a_failed_step_that_did_not_time_out_has_no_memory_fields(api):
    s, mgr = _setup("critical")
    s.canned_step = SmallStepExecuteResult(
        success=False, error="Failed to finish proof", subgoals=[], execution_time=0.1
    )
    body = (
        api(mgr)
        .post(f"/api/v1/sessions/{SID}/commands", json={"command": "by auto"}, headers=LEASE)
        .json()
    )
    assert body["retry"] == "change_input", body
    assert body["memory_state"] is None and body["heap_mb"] is None, body
    assert mgr.memory.reads == 0  # no reading for an answer that did not time out


def test_a_timed_out_chunk_carries_them(api):
    s, mgr = _setup("critical")
    s.canned_chunk = {
        "report": {
            "success": False,
            "timed_out": True,
            "commands": [{"i": 0, "line": 1, "kind": "lemma", "status": "running", "messages": []}],
        },
        "execution_time": 1.0,
    }
    body = (
        api(mgr)
        .post(f"/api/v1/sessions/{SID}/verify_chunk", json={"chunk": "lemma x"}, headers=LEASE)
        .json()
    )
    _facts(body, "critical")


def test_a_timed_out_document_load_carries_them(api):
    s, mgr = _setup("ok")
    s.canned_step = TIMED_OUT
    body = (
        api(mgr)
        .put(
            f"/api/v1/sessions/{SID}/document",
            json={"text": "theory T imports Main begin\nend\n", "report": False},
            headers=LEASE,
        )
        .json()
    )
    _facts(body, "ok")
    assert body["state"] == "reset", body


def test_a_timed_out_diagnostic_carries_them(api, monkeypatch):
    s, mgr = _setup("warning")
    monkeypatch.setattr(
        type(s),
        "run_diagnostic",
        lambda self, c, t=None: SimpleNamespace(
            success=False, output=None, error="timed out", timed_out=True, execution_time=1.0
        ),
        raising=False,
    )
    body = (
        api(mgr)
        .post(f"/api/v1/sessions/{SID}/diagnostic", json={"command": "thm conjI"}, headers=LEASE)
        .json()
    )
    _facts(body, "warning")


def test_a_timed_out_sledgehammer_carries_them(monkeypatch):
    from server.app.automation.sledgehammer_slots import SledgehammerSlots  # noqa: PLC0415

    s, mgr = _setup("ok")
    mgr.memory_management_enabled = True
    mgr.slots = SledgehammerSlots(mgr, 2)
    monkeypatch.setattr(type(s), "sledgehammer", lambda self, t: ["Timed out"], raising=False)
    app.dependency_overrides[get_session_manager] = lambda: mgr
    try:
        body = (
            TestClient(app, raise_server_exceptions=False)
            .post(f"/api/v1/sessions/{SID}/sledgehammer", json={"timeout_s": 5}, headers=LEASE)
            .json()
        )
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    assert body["outcome"] == "timeout", body
    _facts(body, "ok")


def test_a_big_step_build_that_timed_out_carries_the_tier_and_no_heap():
    class _Big:
        memory = _Mon("warning")

        async def verify_big_step_build(self, **_kw: Any) -> Any:
            return SimpleNamespace(
                success=False,
                retry="larger_timeout",
                error_kind=None,
                error="timed out",
                output="",
                subgoals=[],
                execution_time=1.0,
                mode="permissive",
                theory_verified=False,
            )

    app.dependency_overrides[get_session_manager] = lambda: _Big()
    try:
        body = (
            TestClient(app, raise_server_exceptions=False)
            .post(
                "/api/v1/sessions/bigstep",
                json={
                    "theory_name": "T",
                    "theory": "theory T imports Main begin end",
                    "timeout": 10,
                },
            )
            .json()
        )
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    assert body["retry"] == "larger_timeout" and body["memory_state"] == "warning", body
    assert body["heap_mb"] is None and body["probe_age_s"] is None, body


def test_the_openapi_models_name_the_fields():
    schemas = app.openapi()["components"]["schemas"]
    for model in (
        "CommandResponse",
        "ChunkVerifyResponse",
        "DocumentLoadResponse",
        "DiagnosticResponse",
        "SledgehammerResponse",
    ):
        props = schemas[model]["properties"]
        for name in ("memory_state", "heap_mb", "probe_age_s"):
            assert name in props and props[name].get("description"), (model, name)


# --- the MCP servers ---------------------------------------------------------------------------


def test_the_stepwise_chunk_lines_name_the_facts_and_the_critical_line():
    from mcp_servers.stepwise.app import _failure_lines  # noqa: PLC0415

    report = {
        "success": False,
        "error": "timed out",
        "state": "rolled_back",
        "retry": "larger_timeout",
        "memory_state": "critical",
        "heap_mb": 300.0,
        "probe_age_s": 2.0,
    }
    text = "\n".join(_failure_lines(report))
    assert "memory_state=critical" in text and "300" in text, text
    assert "memory was critical" in text.lower() and "memory_status" in text, text
    calm = "\n".join(_failure_lines({**report, "memory_state": "ok"}))
    assert "memory_state=ok" in calm and "memory was critical" not in calm.lower(), calm


def test_the_lsp_verdict_passes_the_fields_and_the_critical_line():
    from mcp_servers.lsp.app import _verdict  # noqa: PLC0415

    load = {
        "success": False,
        "error": "timed out",
        "state": "reset",
        "retry": "larger_timeout",
        "memory_state": "critical",
        "heap_mb": 300.0,
        "probe_age_s": 2.0,
    }
    out = _verdict(load)
    assert out["probe_age_s"] == 2.0, out
    assert out["memory_state"] == "critical" and out["heap_mb"] == 300.0, out
    assert any("isabelle_memory_status" in a for a in out.get("advice", [])), out


@pytest.mark.parametrize("tier", ["ok", "warning", "critical"])
def test_the_json_answers_get_one_line_at_critical_only(tier):
    from mcp_servers.common.memory_advice import timeout_advice  # noqa: PLC0415

    body = {"success": False, "retry": "larger_timeout", "memory_state": tier}
    out = timeout_advice(body, "memory_status")
    lines = out.get("advice", [])
    assert (len(lines) == 1) == (tier == "critical"), out
    assert out["retry"] == "larger_timeout"  # passed through as it is


def test_the_helper_reads_nothing_for_another_retry():
    from server.app.memory.timeout_facts import timeout_facts  # noqa: PLC0415

    mon = _Mon("critical")
    got = asyncio.run(timeout_facts(SimpleNamespace(memory=mon), None, "change_input"))
    assert got == {"memory_state": None, "heap_mb": None, "probe_age_s": None} and mon.reads == 0
