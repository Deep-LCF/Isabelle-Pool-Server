"""Per-call timing: client trace headers and records (client/call_trace.py), the MCP call log
(mcp_servers/common/call_log.py via the guard), and the server request log + timed executor
(server/app/core/request_timing.py). No Isabelle needed."""
from __future__ import annotations

import asyncio
import json
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from client._base import ClientBase
from client.call_trace import CALL_ID_HEADER, CLIENT_ID_HEADER, detach_call, traced_call
from mcp_servers.common import SessionRegistry, ToolNames, call_log, make_guard
from server.app.core import request_timing
from server.app.core.config import Logging
from server.app.main import app

TOOLS = ToolNames(release_idle="r()", close="c()", list_sessions="l()", memory_status="m()",
                  reopen="reopen")


def _client(seen: list) -> ClientBase:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        if request.url.path == "/fail":
            return httpx.Response(503, json={"detail": "busy"}, request=request)
        return httpx.Response(200, json={}, headers={"X-Server-Duration-Ms": "12.5",
                                                     "X-Request-ID": "r1"})

    c = ClientBase("http://ips")
    c.client = httpx.AsyncClient(base_url="http://ips", transport=httpx.MockTransport(handler))
    return c


def test_trace_adds_ids_and_records_requests():
    seen: list = []
    c = _client(seen)

    async def go():
        await c._request("GET", "/a")  # no trace: no ids
        with traced_call("agent-1") as trace:
            await c._request("GET", "/b")
        await c._request("GET", "/c")  # closed again
        return trace

    trace = asyncio.run(go())
    assert CLIENT_ID_HEADER.lower() not in seen[0] and CLIENT_ID_HEADER.lower() not in seen[2]
    assert seen[1][CLIENT_ID_HEADER.lower()] == "agent-1"
    assert seen[1][CALL_ID_HEADER.lower()] == trace.call_id
    assert "x-tool" not in seen[1]  # no tool given
    assert [r["path"] for r in trace.requests] == ["/b"]
    rec = trace.requests[0]
    assert rec["status"] == 200 and rec["server_ms"] == 12.5 and rec["request_id"] == "r1"
    assert rec["rtt_ms"] >= 0


def test_detached_background_task_is_not_attributed():
    seen: list = []
    c = _client(seen)

    async def background():
        detach_call()
        await c._request("GET", "/renew")

    async def go():
        with traced_call("agent-1") as trace:
            await asyncio.create_task(background())
            await c._request("GET", "/b")
        return trace

    trace = asyncio.run(go())
    assert CALL_ID_HEADER.lower() not in seen[0]
    assert [r["path"] for r in trace.requests] == ["/b"]


def _guard():
    async def get_client():
        class C:
            last_memory_state = "ok"
        return C()

    return make_guard(registry=SessionRegistry(), tools=TOOLS, get_client=get_client,
                      owner_of=lambda a, k: None)


def test_guard_writes_one_call_record(tmp_path, monkeypatch):
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("ISABELLE_MCP_CALL_LOG", str(log))
    monkeypatch.setenv("ISABELLE_MCP_CLIENT_ID", "run-7")
    seen: list = []
    c = _client(seen)

    @_guard()
    async def isabelle_goal(file_path: str, line: int, text: str = "x" * 500) -> str:
        await c._request("GET", "/goals")
        await c._request("GET", "/state")
        return "{}"

    @_guard()
    async def isabelle_fail(file_path: str) -> str:
        r = await c._request("GET", "/fail")
        r.raise_for_status()
        return "{}"

    assert asyncio.run(isabelle_goal(file_path="/w/A.thy", line=3)) == "{}"
    out = asyncio.run(isabelle_fail(file_path="/w/A.thy"))
    assert "Server error" not in out  # still translated for the agent
    recs = [json.loads(x) for x in log.read_text().splitlines()]
    assert [r["tool"] for r in recs] == ["isabelle_goal", "isabelle_fail"]
    first, second = recs
    assert first["client_id"] == "run-7" and first["outcome"] == "ok"
    assert first["args"] == {"file_path": "/w/A.thy", "line": 3}
    assert [r["path"] for r in first["requests"]] == ["/goals", "/state"]
    assert {h[CALL_ID_HEADER.lower()] for h in seen[:2]} == {first["call_id"]}
    assert {h["x-tool"] for h in seen[:2]} == {"isabelle_goal"}
    assert second["outcome"] == "http_503" and second["call_id"] != first["call_id"]


def test_guard_log_off_when_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("ISABELLE_MCP_CALL_LOG", "")
    monkeypatch.setattr(call_log, "DEFAULT_LOG", str(tmp_path / "logs" / "mcp-calls.jsonl"))

    @_guard()
    async def isabelle_noop() -> str:
        return "{}"

    assert asyncio.run(isabelle_noop()) == "{}"
    assert list(tmp_path.iterdir()) == []


def test_guard_logs_by_default_with_a_process_id(tmp_path, monkeypatch):
    monkeypatch.delenv("ISABELLE_MCP_CALL_LOG", raising=False)
    monkeypatch.delenv("ISABELLE_MCP_CLIENT_ID", raising=False)
    log = tmp_path / "logs" / "mcp-calls.jsonl"  # directory made on first write
    monkeypatch.setattr(call_log, "DEFAULT_LOG", str(log))

    @_guard()
    async def isabelle_noop() -> str:
        return "{}"

    asyncio.run(isabelle_noop())
    asyncio.run(isabelle_noop())
    recs = [json.loads(x) for x in log.read_text().splitlines()]
    assert len(recs) == 2 and recs[0]["client_id"] == recs[1]["client_id"] == call_log.client_id()
    assert recs[0]["client_id"].rsplit("-", 1)[1] != str(os.getpid())  # random, not the pid


def test_guard_answers_when_log_cannot_be_written(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv("ISABELLE_MCP_CALL_LOG", str(blocker / "sub" / "calls.jsonl"))

    @_guard()
    async def isabelle_noop() -> str:
        return "{}"

    assert asyncio.run(isabelle_noop()) == "{}"


def test_server_request_log_and_duration_header(tmp_path, monkeypatch):
    log = tmp_path / "requests.jsonl"
    monkeypatch.setattr(Logging, "REQUEST_LOG", str(log))
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/healthz", headers={"X-Client-Id": "run-7", "X-Call-Id": "c1",
                                           "X-Tool": "isabelle_goal"})
    assert resp.status_code == 200
    assert float(resp.headers["X-Server-Duration-Ms"]) >= 0
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["client_id"] == "run-7" and rec["call_id"] == "c1" and rec["tool"] == "isabelle_goal"
    assert rec["path"] == "/healthz" and rec["status"] == 200
    assert rec["request_id"] == resp.headers["X-Request-ID"]
    assert rec["total_ms"] == float(resp.headers["X-Server-Duration-Ms"])


def test_server_request_log_off(tmp_path, monkeypatch):
    monkeypatch.setattr(Logging, "REQUEST_LOG", "")
    monkeypatch.setattr(Logging, "LOG_DIR", str(tmp_path))
    TestClient(app).get("/healthz")
    assert list(tmp_path.iterdir()) == []


def test_timed_executor_splits_wait_and_run():
    async def one(results: dict, key: str):
        timing, token = request_timing.begin()
        try:
            await asyncio.to_thread(time.sleep, 0.1)
        finally:
            request_timing.end(token)
        results[key] = timing.snapshot()

    async def go():
        asyncio.get_running_loop().set_default_executor(
            request_timing.TimedExecutor(max_workers=1))
        results: dict = {}
        await asyncio.gather(one(results, "a"), one(results, "b"))
        await asyncio.to_thread(lambda: None)  # outside a request: not recorded, no error
        return results

    results = asyncio.run(go())
    for snap in results.values():
        assert snap["worker_calls"] == 1 and snap["worker_ms"] >= 90
    waits = sorted(s["worker_wait_ms"] for s in results.values())
    assert waits[0] < 50 and waits[1] >= 80  # one waited for the single worker


def test_overlapping_jobs_count_wall_time_once():
    async def go():
        asyncio.get_running_loop().set_default_executor(
            request_timing.TimedExecutor(max_workers=4))
        timing, token = request_timing.begin()
        try:
            t0 = time.perf_counter()
            await asyncio.gather(asyncio.to_thread(time.sleep, 0.1),
                                 asyncio.to_thread(time.sleep, 0.1))
            wall = (time.perf_counter() - t0) * 1000
        finally:
            request_timing.end(token)
        return timing.snapshot(), wall

    snap, wall = asyncio.run(go())
    assert snap["worker_calls"] == 2
    assert snap["worker_sum_ms"] >= 190
    assert 90 <= snap["worker_ms"] <= wall + 1  # the union, not the sum


def test_slot_wait_recorded():
    from server.app.api.v1.deps import sledgehammer_slot

    class SM:
        sledgehammer_sem = asyncio.Semaphore(1)

    async def go():
        timing, token = request_timing.begin()
        try:
            async with sledgehammer_slot(SM()):
                pass
        finally:
            request_timing.end(token)
        return timing.snapshot()

    snap = asyncio.run(go())
    assert "slot_wait_ms" in snap


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
