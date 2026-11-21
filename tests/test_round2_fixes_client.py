"""Round 2 fixes C1 (re-audit BIG2-4): the client waits for a big-step answer for the request's
`timeout` plus a grace that covers the server's kill of a timed-out build, so the arbiter,
`run_t4` and the eval script receive the 200 `larger_timeout` and the 503 `bigstep_time_cut`
instead of a client timeout. The reviewer's scratch test (`r2audit_BIG` `test_big2_4_…`)
asserted the read timeout equal to the request's; here it is inverted."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

import httpx

from client.async_client import PoolAsyncClient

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
            c.client = httpx.AsyncClient(base_url="http://ips", timeout=c.timeout,
                                         transport=httpx.MockTransport(handler))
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
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                     b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n"
                     + body)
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
