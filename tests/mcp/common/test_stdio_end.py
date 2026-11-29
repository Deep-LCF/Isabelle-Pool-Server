"""Fixes after the re-audit of round 2 and the decisions round, MCP side (reviewer brief
2026-11-21, BUILDER_BRIEF_ROUND2_FIXES; evidence in the review's MCP.md), with fakes only (no
server, no live call). The reviewer's scratch tests asserted the wrong behaviour; these assert
the right one.

- A8 (MCP2-2): a load that failed without leaving the document as it was (a memory error
  resets it: 503 ``memory_pressure``, ``state: reset``) makes the LSP forget its cached text for
  the file, so the next sync loads the file again.
- E1 (MCP2-4): under stdio, mcp's own client closes stdin, sends SIGTERM 2 s later and SIGKILL
  2 s after that. The MCP releases what the process holds on either, and offers a busy
  session's close again within that grace; a session whose operation outlasts it stays leased
  until the server's lease reaper, and the MCP's log says so. A real child process
  (``tests/mcp_stdio_child.py``) with a fake prover-server client.
- F4 (and MCP2-8): the idle release is off by default (``0``); a value set turns it on; no
  text calls it "the server's idle timeout".
- E2, MCP part: tests that kill the reviewer's surviving mutants D1-e (a fill status without
  ``pass`` counted as pass 1; also after the read) and D2-d (``release_connection`` without
  ``registry.drop_owner``: an ended connection's memory-failure streak stayed).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import socket
import sys

import httpx
import pytest

from tests.mcp.common.test_connections import DocFake, _init, _payload, _tool, _until
from tests.mcp.lsp.test_lsp_connections import LspFake, _clear, _thy

pytest.importorskip("mcp")


def _call(coro):
    return json.loads(asyncio.run(coro))


def _err(status: int, body: dict, method: str = "PUT") -> httpx.HTTPStatusError:
    req = httpx.Request(method, "http://t/api/v1/sessions/x/document")
    resp = httpx.Response(status, json=body, request=req)
    return httpx.HTTPStatusError(str(status), request=req, response=resp)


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


# ---------------------------------------------------------------------------- A8 (MCP2-2)
OOM_RESET = {
    "error": "memory_pressure",
    "state": "reset",
    "retry": "unknown",
    "detail": "a document load ran out of memory: Out of memory; the document was "
    "reset: it is empty now",
    "memory_state": "warning",
    "memory": {},
}


class _FailingLoadFake(DocFake):
    """A load of ``bad_text`` fails with ``failure`` (built per call). A failure whose server
    ``state`` is ``reset`` empties the document, as the server's reset does
    (routes/execution.py); ``unchanged`` leaves it; a transport error leaves it unknown (here:
    the server did load it before the answer was lost)."""

    def __init__(self, failure):
        super().__init__()
        self.bad_text = None
        self.failure = failure

    async def load_document(self, session_id, text, **kw):
        if text == self.bad_text:
            exc = self.failure()
            state = (
                exc.response.json().get("state") if isinstance(exc, httpx.HTTPStatusError) else None
            )
            if state == "reset":
                self.doc[session_id] = ""
            elif state is None:  # the answer was lost: the server did load it
                self.doc[session_id] = text
            raise exc
        return await super().load_document(session_id, text, **kw)


def _revert_after_failed_load(tmp_path, pool, fake):
    """T1 is loaded; the agent writes T2, whose load fails; the agent reverts the file to T1.
    The first answer, the number of loads after the revert, the read's document and the
    server's document."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    f = _thy(tmp_path, "Oom")
    with open(f, encoding="utf-8") as fh:
        t1 = fh.read()
    t2 = t1.replace("lemma a: True sorry", "lemma a: True sorry\nlemma b: True sorry")
    _call(lsp_app.isabelle_open(file_path=f))
    sid = pool.peek_binding(f).session_id
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(t2)
    fake.bad_text = t2
    try:
        first = _call(lsp_app.isabelle_source(file_path=f))
    except httpx.TransportError as exc:  # a transport error is not translated by the guard
        first = {"error": type(exc).__name__}
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(t1)  # the agent reverts its edit
    loads = len(fake.loads)
    src = _call(lsp_app.isabelle_source(file_path=f))
    return first, len(fake.loads) - loads, src.get("document"), fake.doc[sid], t1


def test_a8_a_load_reset_by_a_memory_error_makes_the_next_call_load_again(tmp_path, doc):
    """Reviewer's N4, inverted: the T2 load answers 503 memory_pressure, state reset (the
    document is empty). After the revert to T1, the next call loads T1 again, and the read
    shows T1, not the empty document."""
    pool, _ = doc
    fake = _FailingLoadFake(lambda: _err(503, OOM_RESET))
    pool._client = fake  # pylint: disable=protected-access
    first, loads, shown, server_doc, t1 = _revert_after_failed_load(tmp_path, pool, fake)
    print(
        "A8 reset: first",
        first.get("error"),
        first.get("state"),
        "| loads after the revert",
        loads,
        "| shown",
        repr(shown),
        "| server",
        repr(server_doc),
    )
    assert first["error"] == "memory_pressure" and first["state"] == "reset"
    assert loads == 1 and shown == t1 and server_doc == t1


@pytest.mark.parametrize(
    "failure",
    [
        lambda: _err(503, {**OOM_RESET, "state": "rolled_back"}),
        lambda: _err(
            504,
            {
                "error": "backend_timeout",
                "detail": "the wait expired",
                "state": "unknown",
                "retry": "check_state",
            },
        ),
        lambda: _err(502, {"detail": "a proxy page, no contract fields"}),
        lambda: httpx.ReadTimeout("the client's read timed out"),
    ],
    ids=["rolled_back", "unknown", "no_state", "transport_error"],
)
def test_a8_a_load_that_may_have_changed_the_document_is_loaded_again(tmp_path, doc, failure):
    """Any failed load whose answer does not say ``state: unchanged`` may have changed the
    document: the binding forgets its text, so the next call loads the file."""
    pool, _ = doc
    fake = _FailingLoadFake(failure)
    pool._client = fake  # pylint: disable=protected-access
    first, loads, shown, server_doc, t1 = _revert_after_failed_load(tmp_path, pool, fake)
    print("A8:", first.get("error"), "| loads after the revert", loads, "| shown", repr(shown))
    assert loads == 1 and shown == t1 and server_doc == t1


def test_a8_a_load_refused_with_nothing_changed_keeps_the_cache(tmp_path, doc):
    """A load the server refused with ``state: unchanged`` (an admission refusal, a fill job
    that owns the document) left the document as it was: after the revert, no load runs."""
    pool, _ = doc
    fake = _FailingLoadFake(
        lambda: _err(503, {**OOM_RESET, "state": "unchanged", "detail": "admitted nothing"})
    )
    pool._client = fake  # pylint: disable=protected-access
    first, loads, shown, server_doc, t1 = _revert_after_failed_load(tmp_path, pool, fake)
    assert first["state"] == "unchanged"
    assert loads == 0 and shown == t1 and server_doc == t1


# ---------------------------------------------------------------------------- E1 (MCP2-4)
CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_stdio_child.py")


needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _child_env() -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("ISABELLE_MCP_TRANSPORT", "ISABELLE_MCP_LSP_TRANSPORT")
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _log_rows(path) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line)["what"] for line in fh if line.strip()]


async def _sdk_session_then_end(server: str, busy_s: float, tool: str, args: dict, tmp_path):
    """mcp's own stdio client (the MCP-comparison harness's client): one tool call, then the
    session ends (stdin closed, SIGTERM after 2 s, SIGKILL after 2 s more). The child's log
    rows and its stderr."""
    from mcp import ClientSession  # pylint: disable=import-outside-toplevel
    from mcp.client.stdio import (  # pylint: disable=import-outside-toplevel
        StdioServerParameters,
        stdio_client,
    )

    log, err = tmp_path / "child.log", tmp_path / "child.err"
    params = StdioServerParameters(
        command=sys.executable, args=[CHILD, server, str(log), str(busy_s)], env=_child_env()
    )
    with open(err, "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                res = await session.call_tool(tool, args)
                assert not res.isError, res
    return _log_rows(log), err.read_text(encoding="utf-8")


async def _raw_session_then_sigterm(server: str, tool: str, args: dict, tmp_path):
    """A client that stops the MCP with SIGTERM and never closes its stdin (memscale's
    StdioMCP.close does so): newline JSON-RPC by hand. The child's log rows, stderr and exit
    code."""
    from mcp.types import LATEST_PROTOCOL_VERSION  # pylint: disable=import-outside-toplevel

    log, err = tmp_path / "child.log", tmp_path / "child.err"
    with open(err, "w", encoding="utf-8") as errlog:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            CHILD,
            server,
            str(log),
            "0",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=errlog,
            env=_child_env(),
            start_new_session=True,
        )
        try:

            async def send(msg):
                proc.stdin.write((json.dumps(msg) + "\n").encode())
                await proc.stdin.drain()

            async def answer(rid):
                while True:
                    line = await asyncio.wait_for(proc.stdout.readline(), 60)
                    assert line, "the child closed its stdout"
                    msg = json.loads(line)
                    if msg.get("id") == rid:
                        return msg

            await send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": LATEST_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "e1", "version": "0"},
                    },
                }
            )
            await answer(1)
            await send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            await send(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                }
            )
            assert "result" in await answer(2)
            proc.send_signal(signal.SIGTERM)  # stdin stays open
            code = await asyncio.wait_for(proc.wait(), 30)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    return _log_rows(log), err.read_text(encoding="utf-8"), code


class _Sess:  # pylint: disable=too-few-public-methods
    """A weakly referenceable stand-in for FastMCP's ``ServerSession`` (``ctx.session``)."""


class _Ctx:  # pylint: disable=too-few-public-methods
    def __init__(self, session) -> None:
        self.session = session


class _OneBusyFake(DocFake):
    """The operation on s1 runs on (its release and close are refused 409); s2 is free."""

    @staticmethod
    def _busy():
        req = httpx.Request("POST", "http://t/api/v1/sessions/s1/release")
        resp = httpx.Response(
            409,
            json={
                "error": "session_busy",
                "detail": "busy",
                "state": "unchanged",
                "retry": "after_seconds",
                "retry_after_s": 5,
            },
            request=req,
        )
        return httpx.HTTPStatusError("409", request=req, response=resp)

    async def release_session(self, session_id, lease_id=None):
        if session_id == "s1":
            raise self._busy()
        return await super().release_session(session_id, lease_id)

    async def close_session(self, session_id, lease_id=None):
        if session_id == "s1":
            raise self._busy()
        return await super().close_session(session_id, lease_id)


def test_e1_one_busy_file_does_not_hold_back_the_release_of_the_others(tmp_path, doc):
    """A connection that ends holds two files; the first one's session is still busy. The
    second is released at once (it waited for the first one's close offers, up to 60 s, so the
    process ended before it was even offered its release)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from tests.mcp.common.test_connections import _until  # pylint: disable=import-outside-toplevel

    pool, _ = doc
    fake = _OneBusyFake()
    pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    _call(lsp_app.isabelle_open(file_path=_thy(tmp_path, "Busy"), ctx=ctx))
    _call(lsp_app.isabelle_open(file_path=_thy(tmp_path, "Free"), ctx=ctx))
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
    print("E1 two files: released", fake.released)
    assert released is True and "s1" not in fake.released


@needs_posix
def test_e1_a_session_busy_at_the_end_is_closed_within_the_stdio_clients_grace(tmp_path):
    """Reviewer's stdio check, mode busy, inverted: the connection's session still runs an
    operation for 0.3 s when the client ends the session. The release is refused (409); the
    close is offered again within the client's grace and accepted, before the client kills the
    process (before the fix the first offer came after 5 s; the process was killed at 2 s)."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(
        _sdk_session_then_end("lsp", 0.3, "isabelle_open", {"file_path": thy}, tmp_path)
    )
    print("E1 busy 0.3 s:", rows)
    assert "release s1: 409 session_busy" in rows
    assert "close s1: ok" in rows, err[-2000:]


@needs_posix
def test_e1_a_session_busy_beyond_the_grace_is_left_to_the_reaper_and_logged(tmp_path):
    """The operation outlasts the grace (30 s): the session cannot be closed before the
    process ends. The MCP says so in its log (it stays leased until the server's lease
    reaper), the case the READMEs now describe."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(
        _sdk_session_then_end("lsp", 30.0, "isabelle_open", {"file_path": thy}, tmp_path)
    )
    print("E1 busy 30 s:", rows, err[-600:])
    assert "release s1: 409 session_busy" in rows and "close s1: ok" not in rows
    assert "s1" in err and "lease reaper" in err


@needs_posix
def test_e1_lsp_a_sigterm_with_stdin_open_releases_before_the_process_ends(tmp_path):
    """SIGTERM with no stdin EOF ran no release at all: the MCP now releases the file's
    session first, then ends as a SIGTERM would."""
    thy = _thy(tmp_path, "T")
    rows, err, code = asyncio.run(
        _raw_session_then_sigterm("lsp", "isabelle_open", {"file_path": thy}, tmp_path)
    )
    print("E1 SIGTERM lsp:", rows, code)
    assert "release s1: ok" in rows, err[-2000:]
    assert code == -signal.SIGTERM


@needs_posix
def test_e1_stepwise_a_sigterm_with_stdin_open_closes_the_theory_first(tmp_path):
    """The same in stepwise: its theory session is closed before the process ends."""
    rows, err, code = asyncio.run(
        _raw_session_then_sigterm("stepwise", "enter_theory", {"name": "T"}, tmp_path)
    )
    print("E1 SIGTERM stepwise:", rows, code)
    assert "close t1: ok" in rows, err[-2000:]
    assert code == -signal.SIGTERM


# ---------------------------------------------------------------------------- F4 (MCP2-8)
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


IDLE_VARS = ("ISABELLE_MCP_IDLE_RELEASE_S", "ISABELLE_MCP_LSP_IDLE_RELEASE_S")


def _idle_release_setting(server: str, **env) -> float:
    """``Config.IDLE_RELEASE_S`` of a fresh process with exactly ``env`` for the two vars."""
    import subprocess  # pylint: disable=import-outside-toplevel

    full = {k: v for k, v in os.environ.items() if k not in IDLE_VARS}
    full.update(env, PYTHONPATH=REPO, PYTHONDONTWRITEBYTECODE="1")
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from mcp_servers.{server}.config import Config; print(Config.IDLE_RELEASE_S)",
        ],
        env=full,
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return float(out.stdout.strip())


@pytest.mark.parametrize("server", ["lsp", "stepwise"])
def test_f4_the_idle_release_is_off_by_default_and_a_value_turns_it_on(server):
    """Owner, decision 8 re-decided (2026-11-21): the idle release defaults to 0 (off) until
    D5 replaces it; a value set in the environment still turns it on."""
    var = "ISABELLE_MCP_LSP_IDLE_RELEASE_S" if server == "lsp" else "ISABELLE_MCP_IDLE_RELEASE_S"
    assert _idle_release_setting(server) == 0.0
    assert _idle_release_setting(server, **{var: "1800"}) == 1800.0


def test_f4_off_releases_nothing_and_starts_no_timer(tmp_path):
    """With the default, a connection idle for a very long time keeps its sessions, and the
    first call starts no timer task."""
    from mcp_servers.common.connections import Connections  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp.config import Config  # pylint: disable=import-outside-toplevel

    if any(v in os.environ for v in IDLE_VARS):
        pytest.skip("the idle release is set in this environment")
    released = []

    async def release(conn):
        released.append(conn)
        return ["something"]

    conns = Connections(release, lambda conn: [], idle_s=Config.IDLE_RELEASE_S)
    now = [0.0]
    conns.clock = lambda: now[0]

    async def run():
        conn = conns.key(object())
        now[0] += 10**9
        return conn, await conns.release_idle(), conns._timer  # pylint: disable=protected-access

    _, swept, timer = asyncio.run(run())
    assert swept == [] and released == [] and timer is None


def test_f4_no_text_calls_the_idle_release_the_servers_idle_timeout():
    """MCP2-8: the server's ISABELLE_IDLE_TIMEOUT applies to sessions with no lease; a held
    lease lives until ISABELLE_MAX_LEASE_AGE. No README or config comment of the MCP servers
    may call the idle release "the server's (session) idle timeout"."""
    wrong = re.compile(r"server's\s+(session\s+)?idle\s+timeout", re.I)
    hits = []
    for top, _, files in os.walk(os.path.join(REPO, "mcp_servers")):
        for name in files:
            if name.endswith((".py", ".md")):
                path = os.path.join(top, name)
                with open(path, encoding="utf-8") as fh:
                    if wrong.search(fh.read()):
                        hits.append(os.path.relpath(path, REPO))
    assert hits == []


# ---------------------------------------------------------- E2: the surviving MCP mutants
class _NoPassFake(DocFake):
    """A fill status without ``pass`` (an older server, or a body cut short) while
    ``drop_pass`` is set."""

    def __init__(self):
        super().__init__()
        self.drop_pass = False

    async def fill_status(self, sid, lease_id=None):
        body = await super().fill_status(sid, lease_id)
        if self.drop_pass:
            body.pop("pass", None)
        return body


def test_e2_d1_a_status_without_pass_before_the_read_counts_as_not_pass_one(tmp_path, doc):
    """Mutant D1-e (``before.get("pass", 1)``): the job's status says nothing of its pass, so
    the session may hold the split pass's text. The read is refused before it runs: nothing is
    read on the server, and the answer is fill_in_flight."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from tests.mcp.common.test_connections import _start_job  # pylint: disable=import-outside-toplevel

    pool, _ = doc
    fake = _NoPassFake()
    pool._client = fake  # pylint: disable=protected-access
    f = _thy(tmp_path, "NoPassBefore")
    _start_job(pool, fake, f)
    fake.drop_pass = True
    out = _call(lsp_app.isabelle_source(file_path=f))
    print("E2 D1 before:", out, fake.reads)
    assert out["error"] == "fill_in_flight" and "document" not in out
    assert "does not say which pass" in out["detail"]  # not "pass 2": the status did not say
    assert fake.reads == []


def test_e2_d1_a_status_without_pass_after_the_read_hides_the_read(tmp_path, doc):
    """The same rule after the read (``after.get("pass", 1)``): pass 1 before, a status with no
    pass after; the read ran, but it is not shown."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from tests.mcp.common.test_connections import _start_job  # pylint: disable=import-outside-toplevel

    pool, _ = doc
    fake = _NoPassFake()
    pool._client = fake  # pylint: disable=protected-access
    f = _thy(tmp_path, "NoPassAfter")
    _start_job(pool, fake, f)

    def lose_pass(_sid):
        fake.drop_pass = True

    fake.on_read = lose_pass
    out = _call(lsp_app.isabelle_source(file_path=f))
    print("E2 D1 after:", out, fake.reads)
    assert fake.reads == ["source"]
    assert out["error"] == "fill_in_flight" and "document" not in out
    assert "does not say which pass" in out["detail"]


def test_e2_d2_lsp_an_ended_connection_leaves_no_memory_failure_streak(tmp_path, doc):
    """Mutant D2-d (``release_connection`` without ``registry.drop_owner``): a connection whose
    load answered a memory 503 (its streak is 1) ends. Nothing of it stays in the registry: no
    entry and no streak keyed by its handle."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, _ = doc
    fake = _FailingLoadFake(lambda: _err(503, OOM_RESET))
    pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    f = _thy(tmp_path, "Streak")
    with open(f, encoding="utf-8") as fh:
        fake.bad_text = fh.read()
    out = _call(lsp_app.isabelle_open(file_path=f, ctx=ctx))
    conn = pool.conn_key(ctx)
    assert out["error"] == "memory_pressure" and pool.registry.memory_failures(conn) == 1
    asyncio.run(pool.end_connection(conn))
    print(
        "E2 D2 lsp: streaks",
        pool.registry._memory_failures,  # pylint: disable=protected-access
        "entries",
        pool.registry.all(),
    )
    assert pool.registry.memory_failures(conn) == 0
    assert conn not in pool.registry._memory_failures  # pylint: disable=protected-access
    assert [e for e in pool.registry.all() if e.owner is conn] == []


def test_e2_d2_stepwise_an_ended_connection_leaves_no_memory_failure_streak():
    """The same in stepwise (``release_connection`` there ends with ``drop_owner`` too)."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    from tests.mcp.common.test_connections import _StepwiseFake  # pylint: disable=import-outside-toplevel

    class _OomChunk(_StepwiseFake):
        async def verify_chunk(self, sid, text, timeout=None, lease_id=None):
            raise _err(503, {**OOM_RESET, "state": "rolled_back"}, "POST")

    fake, saved = _OomChunk(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    try:
        assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        out = json.loads(asyncio.run(sw.verify_chunk(text="lemma x: True by simp", ctx=ctx)))
        key = sw.pool.conn_key(ctx)
        assert out["error"] == "memory_pressure" and sw.pool.registry.memory_failures(key) == 1
        asyncio.run(sw.pool.end_connection(key))
        print("E2 D2 stepwise: closed", fake.closed, "streaks", sw.pool.registry._memory_failures)  # pylint: disable=protected-access
        assert fake.closed == ["t1"] and sw.pool.registry.memory_failures(key) == 0
        assert key not in sw.pool.registry._memory_failures  # pylint: disable=protected-access
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool.registry._memory_failures.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


# ------------------------------------------- B1/B2/B3, MCP side: which memory ran out
WAIT_TIME = re.compile(r"\b(retry|repeat|again|wait)\b[^.;]*\b\d+(\.\d+)? s\b", re.I)


SCOPE_FACTS = {
    "memory_state": "ok",
    "memory": {
        "used_mb": 6100.0,
        "limit_mb": 14336.0,
        "available_mb": 8236.0,
        "pressure_pct": 42.5,
        "source": "cgroup",
    },
    "evictable": [],
    "leased": [],
    "builds_in_flight": {"bigstep": 0, "heap": 0},
    "external_pressure": False,
}


def _scoped(scope: str, **over) -> dict:
    """The server's memory 503 of a step that ran out of memory, with B1/B2's fields: which
    memory ran out, the failing prover's last probe and where to look."""
    body = {
        "error": "memory_pressure",
        "state": "rolled_back",
        "retry": "unknown",
        "detail": "Isabelle ran out of memory on this step (Out of memory); it was rolled "
        "back; no verdict on the text",
        **SCOPE_FACTS,
        "memory_scope": scope,
        "heap_mb": 1900.4,
        "rss_mb": 2304.0,
        "probe_age_s": 12.2,
        "check": "/api/v1/memory",
    }
    body.update(over)
    return body


def _translate(status: int, body: dict) -> dict:
    from mcp_servers.common import SessionRegistry  # pylint: disable=import-outside-toplevel
    from mcp_servers.common.memory_advice import (  # pylint: disable=import-outside-toplevel
        translate_http_error,
    )
    from mcp_servers.lsp.server import TOOLS  # pylint: disable=import-outside-toplevel

    return translate_http_error(_err(status, body, "POST"), SessionRegistry(), "conn", tools=TOOLS)


def _passes_the_scope_through(out: dict, scope: str) -> None:
    assert out["memory_scope"] == scope
    assert out["heap_mb"] == 1900.4 and out["rss_mb"] == 2304.0 and out["probe_age_s"] == 12.2
    assert out["check"] == "isabelle_memory_status()"  # the MCP's tool, never a server path
    text = " ".join(out["advice"])
    assert "/api/v1" not in json.dumps(out)
    assert "ML heap 1900 MB" in text and "RSS 2304 MB" in text and "12 s before" in text
    assert not WAIT_TIME.search(text), text


def test_b1_prover_cap_says_the_same_text_fails_again():
    """prover_cap: one prover reached its own heap limit while the server had room. The same
    text fails again: change it or split it. No release advice (freeing other sessions does not
    raise a prover's own cap) and no "tell the user the server is out of memory"."""
    out = _translate(503, _scoped("prover_cap"))
    print("B1 prover_cap:", out["advice"])
    _passes_the_scope_through(out, "prover_cap")
    text = " ".join(out["advice"])
    assert "same text will fail again" in text and "split it" in text
    assert "Release" not in text and "tell the user" not in text
    assert out["state"] == "rolled_back" and out["retry"] == "unknown"


def test_b1_container_says_it_may_work_once_memory_frees_and_to_check_first():
    """container: the server as a whole ran out. The call may work once memory frees; the
    advice says to read the memory status tool first; the usual release advice stays."""
    out = _translate(503, _scoped("container", memory_state="critical"))
    print("B1 container:", out["advice"])
    _passes_the_scope_through(out, "container")
    text = " ".join(out["advice"])
    assert "may work once memory frees" in text and "isabelle_memory_status() first" in text
    assert "same text will fail again" not in text


def test_b1_unknown_says_the_server_cannot_tell():
    """unknown: the server cannot tell which memory ran out, and the advice says so."""
    out = _translate(
        503, _scoped("unknown", memory_state="warning", heap_mb=None, rss_mb=None, probe_age_s=None)
    )
    print("B1 unknown:", out["advice"])
    assert out["memory_scope"] == "unknown" and out["check"] == "isabelle_memory_status()"
    assert out["heap_mb"] is None and out["rss_mb"] is None  # a null probe passes through
    text = " ".join(out["advice"])
    assert "cannot tell which memory ran out" in text
    assert "last showed" not in text and not WAIT_TIME.search(text)


@pytest.mark.parametrize(
    "word, why",
    [
        (
            "bigstep_busy",
            "the memory admission check (is there room for another build?) did not "
            "finish within the request's timeout; nothing was built",
        ),
        (
            "heap_busy",
            "the memory admission check (is there room for another build?) did not "
            "finish within 30 s; nothing was built",
        ),
    ],
)
def test_b1_the_409s_of_a_memory_check_carry_the_scope_and_its_advice(word, why):
    """409 bigstep_busy for its memory reason and 409 heap_busy: retry unknown, no
    Retry-After, the scope and check, through the caller contract's answer."""
    body = {
        "error": word,
        "detail": why,
        "state": "unchanged",
        "retry": "unknown",
        "memory_scope": "container",
        "heap_mb": None,
        "rss_mb": None,
        "probe_age_s": None,
        "check": "/api/v1/memory",
    }
    out = _translate(409, body)
    print("B1", word, out)
    assert out["error"] == word and out["retry"] == "unknown"
    assert out["memory_scope"] == "container" and out["check"] == "isabelle_memory_status()"
    text = " ".join(out["advice"])
    assert "may work once memory frees" in text and not WAIT_TIME.search(text)


class _ScopedLsp(DocFake):
    """A load and a heap build that answer a configured server error."""

    def __init__(self):
        super().__init__()
        self.load_error = None
        self.heap_error = None

    async def load_document(self, session_id, text, **kw):
        if self.load_error is not None:
            exc, self.load_error = self.load_error, None
            raise exc
        return await super().load_document(session_id, text, **kw)

    async def heap_build(self, task_group, project, session_name=None):
        raise self.heap_error


def test_b2_lsp_tools_pass_the_scope_and_probe_through(tmp_path, doc):
    """A file tool whose load answered the scoped memory 503 (prover_cap), and the heap tool's
    409 heap_busy (it used to keep only the detail and status): both carry the fields."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, _ = doc
    fake = _ScopedLsp()
    pool._client = fake  # pylint: disable=protected-access
    f = _thy(tmp_path, "Scoped")
    fake.load_error = _err(503, _scoped("prover_cap", state="reset"))
    out = _call(lsp_app.isabelle_source(file_path=f))
    print("B2 lsp load:", out)
    _passes_the_scope_through(out, "prover_cap")
    assert out["state"] == "reset"
    fake.heap_error = _err(
        409,
        {
            "error": "heap_busy",
            "detail": "the memory check did not finish within 30 s; nothing was built",
            "state": "unchanged",
            "retry": "unknown",
            "memory_scope": "unknown",
            "heap_mb": None,
            "rss_mb": None,
            "probe_age_s": None,
            "check": "/api/v1/memory",
        },
        "POST",
    )
    heap = _call(lsp_app.isabelle_build_heap(task_group="g", project=str(tmp_path)))
    print("B2 lsp heap:", heap)
    assert heap["error"] == "heap_busy" and heap["retry"] == "unknown"
    assert heap["memory_scope"] == "unknown" and heap["check"] == "isabelle_memory_status()"
    assert "cannot tell which memory ran out" in " ".join(heap["advice"])


def test_b2_stepwise_verify_chunk_passes_the_scope_and_probe_through():
    """The stepwise chunk tool: the same fields through the guard."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    from tests.mcp.common.test_connections import _StepwiseFake  # pylint: disable=import-outside-toplevel

    class _ScopedChunk(_StepwiseFake):
        async def verify_chunk(self, sid, text, timeout=None, lease_id=None):
            raise _err(503, _scoped("prover_cap"), "POST")

    fake, saved = _ScopedChunk(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    try:
        assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        out = json.loads(asyncio.run(sw.verify_chunk(text="lemma x: True by auto", ctx=ctx)))
        print("B2 stepwise:", out)
        assert out["memory_scope"] == "prover_cap" and out["check"] == "memory_status()"
        assert out["heap_mb"] == 1900.4 and out["probe_age_s"] == 12.2
        assert "same text will fail again" in " ".join(out["advice"])
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool.registry._memory_failures.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


MEMORY_FACTS = {
    "state": "ok",
    "memory": {
        "used_mb": 9100.0,
        "limit_mb": 14336.0,
        "available_mb": 5236.0,
        "pressure_pct": 63.5,
        "source": "cgroup",
    },
    "sessions": [],
    "evictable": [],
    "leased": [],
    "builds_in_flight": {"bigstep": 0, "heap": 0},
    "admission": {
        "sessions": {
            "HOL": {"admit": True, "reason": None},
            "HOL-Analysis": {"admit": False, "reason": "memory"},
        },
        "build": {"admit": True, "reason": None},
    },
}


def _memory_status_checks(out: dict) -> None:
    assert out["admission"] == MEMORY_FACTS["admission"]
    assert "suspension" not in out
    text = " ".join(out["advice"])
    assert "would admit a new session for HOL" in text and "headroom" not in text
    assert "would not admit a new session for HOL-Analysis (memory is short now" in text
    assert "would admit a theory build" in text
    assert "suspen" not in text
    assert not WAIT_TIME.search(text), text


def test_b3_the_lsp_memory_status_names_admission_as_facts(tmp_path, doc):
    """GET /api/v1/memory's ``admission``: passed through and said as facts (also at tier ok,
    where there is no release advice), with no time to wait. No ``suspension``, no row's
    ``suspended`` (the memory round)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import memory_tools  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    marked, plain = _thy(tmp_path, "Marked"), _thy(tmp_path, "Plain")
    _call(lsp_app.isabelle_open(file_path=marked))
    _call(lsp_app.isabelle_open(file_path=plain))
    sid = pool.peek_binding(marked).session_id

    async def facts():
        return {**MEMORY_FACTS, "sessions": [{"session_id": sid}]}

    fake.memory_status = facts
    out = _call(memory_tools.isabelle_memory_status())
    print("B3 lsp:", out["advice"], out["your_sessions"])
    _memory_status_checks(out)
    rows = {s["for"]: s for s in out["your_sessions"]}
    assert all("suspended" not in r for r in rows.values())


def test_b3_the_stepwise_memory_status_names_admission_as_facts():
    """The same in stepwise's memory_status."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    from tests.mcp.common.test_connections import _StepwiseFake  # pylint: disable=import-outside-toplevel

    class _Facts(_StepwiseFake):
        async def memory_status(self):
            return dict(MEMORY_FACTS)

    fake, saved = _Facts(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    try:
        out = json.loads(asyncio.run(sw.memory_status(ctx=_Ctx(_Sess()))))
        print("B3 stepwise:", out["advice"])
        _memory_status_checks(out)
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access


def test_b3_an_older_server_without_the_new_fields_answers_as_before():
    """No ``memory_scope``, ``admission`` or ``suspension``: no new line, no new key."""
    from mcp_servers.common.memory_advice import (  # pylint: disable=import-outside-toplevel
        memory_status_answer,
    )
    from mcp_servers.lsp.server import TOOLS  # pylint: disable=import-outside-toplevel

    old = {k: v for k, v in MEMORY_FACTS.items() if k not in ("admission", "suspension")}
    status = memory_status_answer(old, [], tools=TOOLS)
    assert status["advice"] == [] and "admission" not in status and "suspension" not in status
    out = _translate(
        503,
        {
            k: v
            for k, v in _scoped("container").items()
            if k not in ("memory_scope", "heap_mb", "rss_mb", "probe_age_s", "check")
        },
    )
    assert "memory_scope" not in out and "check" not in out
    assert not any("memory_scope" in line for line in out["advice"])


# C3 of the third fix round (``BUILDER_BRIEF_ROUND2_FIXES3.md`` Part C; re-audit MCP4-4, owner
# 2026-11-23: "an HTTP MCP process closes its scratch pool when it ends"): a streamable-HTTP LSP
# MCP closes its warm scratch sessions when the app shuts down, after every connection's run has
# ended and released its files. One connection's end still leaves them warm for the others.
#
# Before, ``main()`` ran ``mcp.run(transport="streamable-http")`` with no end hook: at uvicorn's
# shutdown (SIGTERM, a restart) up to ``SCRATCH_POOL_SIZE`` sessions per context stayed leased
# until the server's lease reaper (7200 s). Fakes only: no server. One test runs the LSP MCP as a
# real child process under uvicorn and stops it with SIGTERM.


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


def test_c3_an_http_app_shutdown_closes_the_scratch_pool_after_the_runs_ended(
    tmp_path, lsp, fresh_app
):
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
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8849"
            ) as http:  # allowed host
                _, ha = await _init(http)
                _, hb = await _init(http)
                _payload(await _tool(http, ha, "isabelle_open", {"file_path": f}))
                _payload(await _tool(http, hb, "isabelle_open", {"file_path": f}))
                code = _payload(
                    await _tool(http, ha, "isabelle_run_code", {"chunk": "lemma x: True by simp"})
                )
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
    env.update(
        PYTHONDONTWRITEBYTECODE="1",
        ISABELLE_MCP_LSP_TRANSPORT="streamable-http",
        ISABELLE_MCP_LSP_PORT=str(port),
        ISABELLE_MCP_LSP_HOST="127.0.0.1",
    )

    async def run():
        with open(err, "w", encoding="utf-8") as errlog:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                CHILD,
                "lsp",
                str(log),
                "0",
                stderr=errlog,
                env=env,
                start_new_session=True,
            )
            try:
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
                    for _ in range(200):  # the child's uvicorn comes up
                        try:
                            await http.get("/mcp")
                            break
                        except httpx.TransportError:
                            await asyncio.sleep(0.05)
                    _, h = await _init(http)
                    res = await _tool(
                        http, h, "isabelle_run_code", {"chunk": "lemma x: True by simp"}
                    )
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
