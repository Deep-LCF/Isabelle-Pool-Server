"""The client waits as long as the server may answer: a verify_chunk for the server's worst case past
the request timeout, a big-step answer for the request's timeout plus the build's grace."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

import httpx

from client.async_client import PoolAsyncClient
from client.execution import VERIFY_CHUNK_GRACE_S
from server.app.core.config import Repl, Timeouts


# CLI-2 / REPL-11: the client's verify_chunk wait covers the server's worst case past the
# request budget. The client imports nothing from the server; this test does, to add up.

HOOKS_S = 5 + 15  # the death check's session_phase, the memory probe (plan S7 item 9)


def test_the_client_grace_covers_the_servers_worst_case() -> None:
    worst = 2 * Repl.SUBGOALS_TIMEOUT_S + Timeouts.BACKEND_GRACE_S + HOOKS_S
    assert VERIFY_CHUNK_GRACE_S >= worst + 10, (VERIFY_CHUNK_GRACE_S, worst)


def test_the_client_waits_are_the_servers_own(monkeypatch) -> None:  # caller-reporting G46
    from client import execution as ce
    from server.app.core import budgets as sb
    from server.app.gateway.backend_waits import report_call_wait_s

    assert ce.SERVER_CALL_MARGIN_S >= report_call_wait_s(0.0)  # one call's margin past the budget
    assert ce.server_wait_s(60) >= 2 * report_call_wait_s(60) + HOOKS_S
    assert (ce.SLEDGEHAMMER_GRACE_MIN_S, ce.SLEDGEHAMMER_MARGIN_S) == (
        sb.GRACE_MIN_S,
        sb.PY_MARGIN_AT_S,
    )
    for t in (30, 120, 300):
        assert ce.sledgehammer_wait_s(t) >= 2 * sb.http_wait_at_s(t) + HOOKS_S


# Round 2 fixes C1 (re-audit BIG2-4): the client waits for a big-step answer for the request's
# `timeout` plus a grace that covers the server's kill of a timed-out build, so the arbiter,
# `run_t4` and the eval script receive the 200 `larger_timeout` and the 503 `bigstep_time_cut`
# instead of a client timeout. The reviewer's scratch test (`r2audit_BIG` `test_big2_4_…`)
# asserted the read timeout equal to the request's; here it is inverted.

TEXT = "theory A imports Main begin\nlemma a: True by simp\nend\n"


def test_c1_the_big_step_read_waits_past_the_request_timeout():
    from client import execution  # noqa: PLC0415

    seen: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.extensions["timeout"])
        return httpx.Response(200, json={"success": True})

    async def run() -> None:
        async with PoolAsyncClient(base_url="http://ips", timeout=960.0) as c:
            await c.client.aclose()
            c.client = httpx.AsyncClient(
                base_url="http://ips", timeout=c.timeout, transport=httpx.MockTransport(handler)
            )
            await c.verify_bigstep_text("A", TEXT, timeout=900.0)

    asyncio.run(run())
    grace = getattr(execution, "BIGSTEP_ANSWER_GRACE_S", 0.0)
    assert grace >= 30.0, grace  # at least the server's kill bound (kill_build_tree's reap)
    assert seen["read"] == 900.0 + grace, seen


def test_c1_an_answer_after_the_request_timeout_reaches_the_client():
    """A server that answers 0.4 s after a 0.2 s request (the build's time plus the kill): the
    client gets the answer, not a client timeout."""
    body = json.dumps({"success": False, "retry": "larger_timeout", "state": "unchanged"}).encode()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(0.4)
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
        )
        await writer.drain()
        writer.close()

    async def run() -> Any:
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            async with PoolAsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=1.0) as c:
                return await c.verify_bigstep_text("A", TEXT, timeout=0.2)

    resp = asyncio.run(run())
    data = resp.json() if hasattr(resp, "json") else resp
    assert data["retry"] == "larger_timeout", data
