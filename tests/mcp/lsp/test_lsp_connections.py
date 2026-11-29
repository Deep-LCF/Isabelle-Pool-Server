"""The isolation round's MCP items (reviewer brief 2026-11-20, BUILDER_BRIEF_ISOLATION_ROUND),
with fakes only (no server, no live call):

- A5 (verify finding M3): one LSP MCP process that serves several agents over streamable HTTP
  keeps each connection's file bindings apart. Two connections on one path get two sessions;
  one connection's close, listing, memory advice and ``isabelle_release_idle`` see and touch
  only its own files.
- B8 (verify finding M8, with N2): once a fill job is over (cancelled, or ended while nobody
  polled), the next file tool loads the file again instead of reading the job's document;
  while the job runs, a file tool loads nothing (the job owns the document).
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import httpx
import pytest

from tests.mcp.lsp.test_lsp_pool import FakeClient

pytest.importorskip("mcp")


def _call(coro):
    return json.loads(asyncio.run(coro))


class _Conn:
    """A fake FastMCP ``Context``: FastMCP passes one with every tool call, and its ``session``
    is the MCP session of the connection the call came on (one per streamable-HTTP
    connection, the only one under stdio)."""

    def __init__(self) -> None:
        self.session = object()


def _fill_body(status: str, text: str = "") -> dict:
    return {
        "status": status,
        "n": 1,
        "done": 0 if status == "running" else 1,
        "filled": 0,
        "results": [
            {
                "index": 3,
                "line": 2,
                "outcome": "pending" if status == "running" else "none",
                "method": None,
            }
        ],
        "patched_text": text,
        "eta_s": {"worst": 60.0, "typical": 6.0},
    }


class LspFake(FakeClient):
    """FakeClient + the reads and the fill endpoints the LSP tools call. ``fill_state`` is each
    session's job status as the server would report it; a release ends the job (the server
    cancels it, routes/sessions.py)."""

    def __init__(self) -> None:
        super().__init__()
        self.fill_state: dict = {}
        self.status_calls = 0

    async def command_at_line(self, sid, line, lease_id=None):
        return {"found": True, "kind": "lemma"}

    async def goals_at_line(self, sid, line, lease_id=None):
        return {"found": True}

    async def fill_sorries(self, sid, text, **kw):
        self.fill_state[sid] = "running"
        return _fill_body("running", text)

    async def fill_status(self, sid, lease_id=None):
        self.status_calls += 1
        if sid not in self.fill_state:
            resp = httpx.Response(
                404,
                json={
                    "error": "no_fill_job",
                    "detail": "none",
                    "state": "unchanged",
                    "retry": "never",
                },
                request=httpx.Request("GET", "http://t"),
            )
            raise httpx.HTTPStatusError("404", request=resp.request, response=resp)
        return _fill_body(self.fill_state[sid])

    async def fill_cancel(self, sid, lease_id=None):
        self.fill_state[sid] = "cancelled"
        return {
            "cancelled": True,
            **_fill_body("cancelled"),
            # the re-audit G3 fields of the server's cancel answer (routes/fill.py)
            "state": "unknown",
            "retry": "check_state",
            "note": "the last step still runs",
        }

    async def release_session(self, session_id, lease_id=None):
        self.fill_state.pop(session_id, None)
        return await super().release_session(session_id, lease_id)


def _clear(pool):
    for part in (
        pool._bindings,
        pool._creating,
        pool.scratch._scratch,
        pool.scratch._scratch_counts,  # pylint: disable=protected-access
        pool.registry._entries,
        pool.registry._memory_failures,
    ):  # pylint: disable=protected-access
        part.clear()


@pytest.fixture(name="lsp")
def _lsp():
    """The LSP process's own pool (the tools use it), with a fresh fake; emptied again after
    the test, so other test modules that count the pool's registry entries see none of ours."""
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, LspFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def _thy(tmp_path, name, body="lemma a: True sorry\n"):
    p = tmp_path / f"{name}.thy"
    p.write_text(f"theory {name} imports Main begin\n{body}end\n")
    return str(p)


# ---------------------------------------------------------------------------- A5 (M3)
def test_a5_every_lsp_tool_receives_its_connection():
    """FastMCP passes the call's Context only to a tool that declares one: a tool without
    ``ctx`` cannot tell its caller's files from another connection's."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    tools = lsp_app.mcp._tool_manager.list_tools()  # pylint: disable=protected-access
    assert tools
    assert [t.name for t in tools if t.context_kwarg != "ctx"] == []
    assert [t.name for t in tools if "ctx" in t.parameters.get("properties", {})] == []


def test_a5_two_connections_of_one_lsp_process_are_isolated(tmp_path, lsp):
    """Agent A and agent B are two streamable-HTTP connections of one LSP MCP process."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools, memory_tools  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    a_conn, b_conn = _Conn(), _Conn()
    shared, b_file = _thy(tmp_path, "Shared"), _thy(tmp_path, "OnlyB")

    # (1) the same path from two connections: two sessions, two leases
    a = _call(lsp_app.isabelle_open(file_path=shared, ctx=a_conn))
    b = _call(lsp_app.isabelle_open(file_path=shared, ctx=b_conn))
    assert a["synced"] is True and b["synced"] is True
    assert len(fake.acquired) == 2
    a_bind, b_bind = pool.peek_binding(shared, ctx=a_conn), pool.peek_binding(shared, ctx=b_conn)
    assert a_bind.session_id != b_bind.session_id
    # one connection twice keeps its own warm binding (as with stdio, one connection a process)
    again = _call(lsp_app.isabelle_open(file_path=shared, ctx=a_conn))
    assert again["synced"] is False and len(fake.acquired) == 2
    # A closes its file: B's binding on the same path stays
    _call(lsp_app.isabelle_close(file_path=shared, ctx=a_conn))
    assert pool.peek_binding(shared, ctx=a_conn) is None
    assert pool.peek_binding(shared, ctx=b_conn) is b_bind

    # (2) B opens another file and starts a fill job on it
    _call(lsp_app.isabelle_open(file_path=b_file, ctx=b_conn))
    started = _call(fill_tools.isabelle_fill_sorries(file_path=b_file, patience_s=0.0, ctx=b_conn))
    assert started["continuing"] is True
    # A lists, and asks for memory advice: nothing of B's
    listing = _call(memory_tools.isabelle_list_sessions(ctx=a_conn))
    assert [s["for"] for s in listing["sessions"]] == []
    status = _call(memory_tools.isabelle_memory_status(ctx=a_conn))
    assert status["your_sessions"] == []
    # B's own listing shows its two files
    mine = _call(memory_tools.isabelle_list_sessions(ctx=b_conn))
    assert sorted(s["for"] for s in mine["sessions"]) == ["file OnlyB.thy", "file Shared.thy"]
    # A's memory reminder names none of B's files
    for e in pool.registry.all():  # B thinks for a while
        e.last_used_at = time.time() - 300
    fake.last_memory_state = "warning"
    a_file = _thy(tmp_path, "OnlyA")
    opened = _call(lsp_app.isabelle_open(file_path=a_file, ctx=a_conn))
    assert "OnlyB" not in opened["memory_reminder"] and "Shared" not in opened["memory_reminder"]
    fake.last_memory_state = "ok"
    # A frees its idle files: B's files and B's job stay
    for e in pool.registry.all():
        e.last_used_at = time.time() - 120
    rel = _call(memory_tools.isabelle_release_idle(max_idle_s=60, ctx=a_conn))
    assert rel["files_released"] == [os.path.realpath(a_file)]  # A's own file only
    assert pool.peek_binding(b_file, ctx=b_conn) is not None
    assert pool.peek_binding(shared, ctx=b_conn) is b_bind
    fake.fill_state[pool.peek_binding(b_file, ctx=b_conn).session_id] = "done"
    st = _call(fill_tools.isabelle_fill_status(file_path=b_file, ctx=b_conn))
    assert st.get("error") is None and st["status"] == "done"
    # A cannot see, poll or cancel B's job by naming B's path: A holds no binding there
    assert (
        _call(fill_tools.isabelle_fill_cancel(file_path=b_file, ctx=a_conn))["error"]
        == "no_fill_job"
    )


# ---------------------------------------------------------------------------- B8 (M8, N2)
def test_b8_cancel_drops_the_cache_so_the_next_tool_reloads(tmp_path, lsp):
    """The split pass loads the pass-1 patch into the session and never loads the file back:
    after a cancel, the next file tool must load the file, not read the job's document."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    _, fake = lsp
    path = _thy(tmp_path, "Fill")
    _call(lsp_app.isabelle_open(file_path=path))
    assert _call(fill_tools.isabelle_fill_sorries(file_path=path, patience_s=0.0))["continuing"]
    cancel = _call(fill_tools.isabelle_fill_cancel(file_path=path))
    loads = len(fake.loads)
    _call(lsp_app.isabelle_goal(file_path=path, line=2))
    assert len(fake.loads) == loads + 1  # the file is loaded again
    _call(lsp_app.isabelle_goal(file_path=path, line=2))
    assert len(fake.loads) == loads + 1  # then cached as before
    # N2: the cancel answer keeps the server's state, retry and note (the last step still runs)
    assert (cancel["state"], cancel["retry"], cancel["note"]) == (
        "unknown",
        "check_state",
        "the last step still runs",
    )


def test_b8_a_job_that_ends_unpolled_drops_the_cache(tmp_path, lsp):
    """The agent gets `continuing: true` and never polls again. While the job runs, a file tool
    loads nothing (a load would replace the job's document under it); once the server says the
    job is over, the next file tool loads the file."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    path = _thy(tmp_path, "Fill2")
    _call(lsp_app.isabelle_open(file_path=path))
    assert _call(fill_tools.isabelle_fill_sorries(file_path=path, patience_s=0.0))["continuing"]
    loads = len(fake.loads)
    _call(lsp_app.isabelle_goal(file_path=path, line=2))  # the job still runs
    assert len(fake.loads) == loads
    fake.fill_state[pool.peek_binding(path).session_id] = "done"  # it ends; nobody polls
    _call(lsp_app.isabelle_command_at_line(file_path=path, line=2))
    assert len(fake.loads) == loads + 1  # the file is loaded again
    polls = fake.status_calls
    _call(lsp_app.isabelle_goal(file_path=path, line=2))
    assert len(fake.loads) == loads + 1 and fake.status_calls == polls  # settled: no more polls
