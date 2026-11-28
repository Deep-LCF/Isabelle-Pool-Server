"""C3 of the third fix round (``BUILDER_BRIEF_ROUND2_FIXES3.md`` Part C; re-audit MCP4-4, owner
2026-11-23: "an HTTP MCP process closes its scratch pool when it ends"): a streamable-HTTP LSP
MCP closes its warm scratch sessions when the app shuts down, after every connection's run has
ended and released its files. One connection's end still leaves them warm for the others.

Before, ``main()`` ran ``mcp.run(transport="streamable-http")`` with no end hook: at uvicorn's
shutdown (SIGTERM, a restart) up to ``SCRATCH_POOL_SIZE`` sessions per context stayed leased
until the server's lease reaper (7200 s). Fakes only: no server. One test runs the LSP MCP as a
real child process under uvicorn and stops it with SIGTERM."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import sys

import httpx
import pytest
from tests.test_isolation_round2_mcp import _init, _payload, _tool, _until
from tests.test_isolation_round_mcp import LspFake, _clear, _thy

pytest.importorskip("mcp")
CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_stdio_child.py")
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


@pytest.fixture(name="lsp")
def _lsp():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    pool, fake = lsp_server.pool, LspFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access
    pool.connections._shared_ended = False  # pylint: disable=protected-access


@pytest.fixture(name="fresh_app")
def _fresh_app(monkeypatch):
    """The LSP's HTTP app as ``main()`` serves it, on a new session manager (FastMCP makes one
    per instance, and it runs once), answering JSON; the instance's own one again after."""
    from mcp_servers.common import connections  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    mcp = lsp_app.mcp
    saved = mcp._session_manager  # pylint: disable=protected-access
    monkeypatch.setattr(mcp.settings, "json_response", True)
    mcp._session_manager = None  # pylint: disable=protected-access
    yield connections.http_app(mcp, lsp_app.pool.connections)
    mcp._session_manager = saved  # pylint: disable=protected-access


def test_c3_an_http_app_shutdown_closes_the_scratch_pool_after_the_runs_ended(tmp_path, lsp,
                                                                              fresh_app):
    """Two connections: one opens a file, one runs a scratch call (its session stays warm). The
    first connection's DELETE releases its file and leaves the scratch session warm. The app's
    shutdown then ends the other run (its file released) and closes the scratch session."""
    pool, fake = lsp
    f = _thy(tmp_path, "H")
    app = fresh_app
    out: dict = {}

    async def run():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://127.0.0.1:8849") as http:  # allowed host
                _, ha = await _init(http)
                _, hb = await _init(http)
                _payload(await _tool(http, ha, "isabelle_open", {"file_path": f}))
                _payload(await _tool(http, hb, "isabelle_open", {"file_path": f}))
                code = _payload(await _tool(http, ha, "isabelle_run_code",
                                            {"chunk": "lemma x: True by simp"}))
                out["code"] = code.get("success")
                out["scratch"] = [e.session_id for e in pool.registry.all() if e.kind == "scratch"]
                await http.delete("/mcp", headers=ha)
                await _until(lambda: len(fake.released) >= 1)
                out["after_delete_closed"] = list(fake.closed)
                out["after_delete_released"] = list(fake.released)
        out["closed"], out["released"] = list(fake.closed), list(fake.released)

    asyncio.run(run())
    print("C3:", json.dumps(out))
    (scratch,) = out["scratch"]
    assert out["code"] is True
    assert scratch not in out["after_delete_closed"]  # one connection's end: still warm
    assert len(out["after_delete_released"]) == 1
    assert scratch in out["closed"]  # the app's shutdown closed it
    assert len(out["released"]) == 2  # both files released, the second by the shutdown
    assert [e for e in pool.registry.all() if e.kind == "scratch"] == []


def test_c3_main_serves_http_through_the_closing_app(monkeypatch):
    """``main()`` under streamable HTTP serves the app with the shutdown hook (not
    ``mcp.run``)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    seen = []
    monkeypatch.setattr(lsp_app.Config, "TRANSPORT", "streamable-http")
    monkeypatch.setattr(lsp_app, "run_http", lambda mcp, conns: seen.append((mcp, conns)))
    monkeypatch.setattr(lsp_app.mcp, "run", lambda *a, **k: seen.append("mcp.run"))
    lsp_app.main()
    assert seen == [(lsp_app.mcp, lsp_app.pool.connections)]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _rows(path) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line)["what"] for line in fh if line.strip()]


@needs_posix
def test_c3_a_sigterm_to_an_http_lsp_mcp_closes_its_warm_scratch_sessions(tmp_path):
    """The LSP MCP under uvicorn (a real child process): one connection runs a scratch call and
    ends (DELETE): the scratch session stays warm. A SIGTERM (uvicorn's graceful shutdown) then
    closes it before the process ends."""
    port = _free_port()
    log, err = tmp_path / "child.log", tmp_path / "child.err"
    env = {k: v for k, v in os.environ.items() if k != "ISABELLE_MCP_TRANSPORT"}
    env.update(PYTHONDONTWRITEBYTECODE="1", ISABELLE_MCP_LSP_TRANSPORT="streamable-http",
               ISABELLE_MCP_LSP_PORT=str(port), ISABELLE_MCP_LSP_HOST="127.0.0.1")

    async def run():
        with open(err, "w", encoding="utf-8") as errlog:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, CHILD, "lsp", str(log), "0", stderr=errlog, env=env,
                start_new_session=True)
            try:
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
                    for _ in range(200):  # the child's uvicorn comes up
                        try:
                            await http.get("/mcp")
                            break
                        except httpx.TransportError:
                            await asyncio.sleep(0.05)
                    _, h = await _init(http)
                    res = await _tool(http, h, "isabelle_run_code", {"chunk": "lemma x: True by simp"})
                    assert res.status_code == 200, res.text
                    await http.delete("/mcp", headers=h)
                before = _rows(log)
                proc.send_signal(signal.SIGTERM)
                code = await asyncio.wait_for(proc.wait(), 30)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        return before, _rows(log), code

    before, rows, code = asyncio.run(run())
    print("C3 SIGTERM:", rows, "exit", code)
    scratch = [r.split()[1] for r in rows if r.startswith("create ") and "label=scratch:" in r]
    assert scratch, rows + [err.read_text(encoding="utf-8")[-1500:]]
    assert f"close {scratch[0]}: ok" not in before  # the connection's end left it warm
    # uvicorn ends the process by the SIGTERM it re-raises after the shutdown: no "child exit"
    assert f"close {scratch[0]}: ok" in rows, err.read_text(encoding="utf-8")[-1500:]
    assert "Application shutdown complete" in err.read_text(encoding="utf-8")

