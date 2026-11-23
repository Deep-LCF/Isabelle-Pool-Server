"""Second fix round after the re-audit of the round 2 fixes, MCP side (reviewer brief
2026-11-23, BUILDER_BRIEF_ROUND2_FIXES2 Part E, and the MCP pieces of A5 and C2; evidence in the
review's MCP.md). Fakes only: no server, no live call. The reviewer's scratch tests asserted the
wrong behaviour; these assert the right one.

- E1 (MCP3-1): at a stdio end (stdin EOF) and at SIGTERM the LSP MCP also closes its warm
  scratch sessions (shared by every connection, so never at a streamable-HTTP connection's
  end), and it offers every file's release at once, so one slow release holds back no other.
  The SIGTERM window (MCP3-3): a session whose operation ends after the SIGTERM but within
  ``TERM_BUDGET_S`` is closed.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys

import httpx
import pytest
from test_isolation_round2_mcp import DocFake, _until
from test_isolation_round_mcp import _clear, _thy
from test_round2_fixes_mcp import (
    CHILD,
    _child_env,
    _Ctx,
    _log_rows,
    _raw_session_then_sigterm,
    _sdk_session_then_end,
    _Sess,
)

pytest.importorskip("mcp")
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _call(coro):
    return json.loads(asyncio.run(coro))


def _err(status: int, body: dict, method: str = "PUT") -> httpx.HTTPStatusError:
    req = httpx.Request(method, "http://t/api/v1/sessions/x/document")
    return httpx.HTTPStatusError(str(status), request=req,
                                 response=httpx.Response(status, json=body, request=req))


@pytest.fixture(name="doc")
def _doc():
    """The LSP process's own pool with a DocFake; emptied again after the test."""
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    pool, fake = lsp_server.pool, DocFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


# ---------------------------------------------------------------------------- E1 (MCP3-1)
async def _sdk_calls_then_end(calls, tmp_path, busy_s: float = 0.0, busy_ids: str = ""):
    """mcp's own stdio client (the MCP-comparison harness's client) runs ``calls`` on the LSP
    MCP, then ends the session: stdin closed, SIGTERM 2 s later, SIGKILL 2 s after that. The
    child's log rows (create / release / close) and its stderr."""
    from mcp import ClientSession  # pylint: disable=import-outside-toplevel
    from mcp.client.stdio import (  # pylint: disable=import-outside-toplevel
        StdioServerParameters,
        stdio_client,
    )
    log, err = tmp_path / "child.log", tmp_path / "child.err"
    params = StdioServerParameters(command=sys.executable, env=_child_env(),
                                   args=[CHILD, "lsp", str(log), str(busy_s), busy_ids])
    with open(err, "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for tool, args in calls:
                    res = await session.call_tool(tool, args)
                    assert not res.isError, res
    return _log_rows(log), err.read_text(encoding="utf-8")


def _scratch_ids(rows) -> list:
    return [r.split()[1] for r in rows if r.startswith("create ") and "label=scratch:" in r]


@needs_posix
def test_e1_a_stdio_end_closes_the_warm_scratch_sessions(tmp_path):
    """Reviewer's test_r3_stdio_scratch, inverted: isabelle_run_code keeps its scratch session
    warm (leased); the client ends the stdio session as the harness does. The file binding is
    released and the scratch session is closed before the process ends (it used to stay leased
    until the server's lease reaper, 7200 s)."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(_sdk_calls_then_end([
        ("isabelle_open", {"file_path": thy}),
        ("isabelle_run_code", {"chunk": "lemma x: True by simp"}),
    ], tmp_path))
    print("E1 stdio end:", rows)
    scratch = _scratch_ids(rows)
    assert scratch, rows
    assert "release s1: ok" in rows
    assert f"close {scratch[0]}: ok" in rows, err[-2000:]
    assert rows.index(f"close {scratch[0]}: ok") < rows.index("child exit")


@needs_posix
def test_e1_a_sigterm_with_stdin_open_closes_the_warm_scratch_sessions(tmp_path):
    """A client that stops the MCP with SIGTERM alone (memscale's): the scratch session that
    isabelle_run_code left warm is closed before the process ends."""
    rows, err, code = asyncio.run(_raw_session_then_sigterm(
        "lsp", "isabelle_run_code", {"chunk": "lemma x: True by simp"}, tmp_path))
    print("E1 SIGTERM scratch:", rows, code)
    scratch = _scratch_ids(rows)
    assert scratch and f"close {scratch[0]}: ok" in rows, err[-2000:]
    assert code == -signal.SIGTERM


@needs_posix
def test_e1_a_busy_file_does_not_hold_back_the_scratch_close_at_a_stdio_end(tmp_path):
    """The file's session stays busy past the grace (30 s), so its close is offered again and
    again; the warm scratch session is closed meanwhile, within the grace, not after the file's
    close loop (which the process does not outlive)."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(_sdk_calls_then_end([
        ("isabelle_open", {"file_path": thy}),
        ("isabelle_run_code", {"chunk": "lemma x: True by simp"}),
    ], tmp_path, busy_s=30.0, busy_ids="s1"))
    print("E1 busy file + scratch:", rows)
    scratch = _scratch_ids(rows)
    assert "release s1: 409 session_busy" in rows and "close s1: ok" not in rows
    assert scratch and f"close {scratch[0]}: ok" in rows, err[-2000:]


@needs_posix
def test_e1_a_close_accepted_in_the_sigterm_window(tmp_path):
    """MCP3-3 (the reviewer's test_r3_stdio_window_kill): the session stays busy 2.7 s after
    stdin closes, so its close is accepted after the SIGTERM (at +2 s) and within TERM_BUDGET_S.
    Fails when the SIGTERM does not wait for the end release (E1-f), when the end release is not
    registered for it (E1-g), or with no budget (E1-h)."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(_sdk_session_then_end("lsp", 2.7, "isabelle_open",
                                                  {"file_path": thy}, tmp_path))
    print("E1 SIGTERM window:", rows)
    assert "release s1: 409 session_busy" in rows
    assert "close s1: ok" in rows, err[-1500:]


class _SlowFirst(DocFake):
    """s1's release takes 10 s (the server cancels its fill job and waits for its step to leave
    the session); every other release is at once."""

    async def release_session(self, session_id, lease_id=None):
        if session_id == "s1":
            await asyncio.sleep(10.0)
        return await super().release_session(session_id, lease_id)


def test_e1_a_slow_release_does_not_hold_back_the_others(tmp_path, doc):
    """Reviewer's test_r3_slow_release, inverted: a connection ends holding two files; the
    first file's release is slow. The second file is released at once (it used to wait behind
    the first, past the stdio grace)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    fake = _SlowFirst()
    pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    _call(lsp_app.isabelle_open(file_path=_thy(tmp_path, "Fill"), ctx=ctx))
    _call(lsp_app.isabelle_open(file_path=_thy(tmp_path, "Other"), ctx=ctx))
    conn = pool.conn_key(ctx)

    async def run():
        task = asyncio.ensure_future(pool.release_connection(conn))
        released = await _until(lambda: "s2" in fake.released, 1.0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return released

    released = asyncio.run(run())
    print("E1 slow release: s2 released within 1 s:", released, fake.released)
    assert released is True and "s1" not in fake.released


class _ScratchFake(DocFake):
    """Scratch closes: a session in ``busy`` refuses its close (409) ``refusals`` times."""

    def __init__(self):
        super().__init__()
        self.busy: set = set()
        self.refusals = 2
        self.close_calls: list = []

    async def close_session(self, session_id, lease_id=None):
        self.close_calls.append(session_id)
        if session_id in self.busy and self.refusals > 0:
            self.refusals -= 1
            raise _err(409, {"error": "session_busy", "detail": "busy", "state": "unchanged",
                             "retry": "after_seconds", "retry_after_s": 5}, "DELETE")
        return await super().close_session(session_id, lease_id)


def test_e1_the_scratch_end_closes_warm_in_use_and_deferred_sessions(doc):
    """``end_scratch`` (the process's end under stdio) closes every scratch session the process
    holds, at once: a warm one (in the queue), one a call still uses (busy: refused, then offered
    again until accepted), and one whose earlier close was deferred (``_retire_later``). The
    pool keeps none of them, and a late release of the one in use does not put it back."""
    pool, _ = doc
    fake = _ScratchFake()
    pool._client = fake  # pylint: disable=protected-access
    getattr(pool, "_retiring", {}).clear()  # nothing of another test's drops
    key = pool.scratch_key(None, None, ["Main"], None)

    async def run():
        warm = await pool.acquire_scratch(key)
        used = await pool.acquire_scratch(key)
        dropped = await pool.acquire_scratch(key)
        await pool.release_scratch(key, *warm)
        fake.busy = {used[0], dropped[0]}
        fake.refusals = 1  # the drop's own close is refused: its close is deferred
        await pool.drop_scratch(key, *dropped)
        fake.refusals = 2  # the end's first offer for the one in use is refused
        await asyncio.wait_for(pool.end_scratch(), 10.0)
        await pool.release_scratch(key, *used)  # the call that used it ends late
        return warm[0], used[0], dropped[0]

    warm, used, dropped = asyncio.run(run())
    print("E1 end_scratch: closes", fake.close_calls, "closed", fake.closed)
    assert {warm, used, dropped} <= set(fake.closed)
    assert [e for e in pool.registry.all() if e.kind == "scratch"] == []
    assert all(q.empty() for q in pool._scratch.values())  # pylint: disable=protected-access


def test_e1_a_stdio_run_end_releases_the_shared_pool_with_the_connections_at_once():
    """At a stdio end (stdin EOF) the run's end release covers the connection and what the
    process holds for every connection, together: a connection whose release is slow (a busy
    file whose close is offered again and again) does not hold back the shared release; under
    a streamable-HTTP run (no process end set) the shared release does not run."""
    from mcp_servers.common import connections as cn  # pylint: disable=import-outside-toplevel
    done: list = []

    class _Server:  # the low-level server's run: one MCP session that notes its connection
        async def run(self):
            cn.note_connection("conn")

    async def on_end(key):
        await asyncio.sleep(5.0)  # its busy file's close loop
        done.append(key)

    async def shared():
        done.append("shared")

    async def run(stdio: bool):
        server = _Server()
        cn.release_on_end(server, on_end, budget_s=1.0)
        if stdio:
            cn._PROCESS_END.set(shared)  # pylint: disable=protected-access  # as run_stdio does
        await server.run()  # returns once the end release ends (its budget: 1 s)

    asyncio.run(run(stdio=True))
    assert done == ["shared"]  # the shared release ran; the connection's was cut at 1 s
    done.clear()
    asyncio.run(run(stdio=False))
    assert done == []


def test_e1_end_all_releases_every_connection_and_the_shared_pool_at_once():
    """``Connections.end_all`` (a SIGTERM under stdio): every connection's release and the
    process's shared release run together; a slow one holds back none of the others."""
    from mcp_servers.common.connections import Connections  # pylint: disable=import-outside-toplevel
    done: list = []

    async def release(conn):
        if conn.label == "#1":
            await asyncio.sleep(5.0)
        done.append(conn.label)
        return []

    async def shared():
        done.append("shared")

    async def run():
        conns = Connections(release, lambda conn: [], release_shared=shared)
        held = [_Sess(), _Sess()]
        for sess in held:
            conns.key(sess)
        task = asyncio.ensure_future(conns.end_all())
        ok = await _until(lambda: {"#2", "shared"} <= set(done), 1.0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return ok

    assert asyncio.run(run()) is True, done
