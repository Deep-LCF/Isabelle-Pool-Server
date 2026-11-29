"""Isolation round 2, Part D: the LSP MCP (reviewer brief 2026-11-20,
BUILDER_BRIEF_ISOLATION_ROUND2 §5; evidence in the re-audit's MCP.md), with fakes only (no
server, no live call). The reviewer's scratch tests asserted the wrong behaviour; these assert
the right one.

- D1 (MCP-4): while a binding follows a fill job in its split pass (the status says ``pass`` 2),
  the file's session holds the job's text, not the file: a tool that reads that document answers
  ``fill_in_flight`` and reads nothing. In pass 1 a read is shown only when the status says pass 1
  before and after it.
- D2 (MCP-1): when a connection's MCP session ends (streamable-HTTP DELETE, a closed transport),
  the sessions it held are released and the pool keeps nothing of it; the same in stepwise.
- D4 (MCP-3, tests only): two connections and the memory 503 of a scratch create, in
  ``isabelle_multi_attempt`` and ``isabelle_run_code``; each connection lists, and may close,
  the shared idle scratch sessions.
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import httpx
import pytest

from tests.mcp.lsp.test_lsp_connections import LspFake, _clear, _Conn, _fill_body, _thy

pytest.importorskip("mcp")

SKELETON = (
    "theory Split imports Main begin\nlemma a: True\n  apply (intro conjI)\n"
    "  subgoal sorry\n  done\nend\n"
)


def _call(coro):
    return json.loads(asyncio.run(coro))


class DocFake(LspFake):
    """LspFake that keeps each session's document and the job's pass, so a read shows WHICH
    text it reads; a load while the job runs is refused 409 fill_in_flight, as
    deps.editing_session does. ``on_read`` runs inside a read (a job that moves on meanwhile)."""

    def __init__(self):
        super().__init__()
        self.doc: dict = {}
        self.fill_pass: dict = {}
        self.reads: list = []
        self.on_read = None

    async def load_document(self, session_id, text, **kw):
        if self.fill_state.get(session_id) == "running":
            resp = httpx.Response(
                409,
                json={
                    "error": "fill_in_flight",
                    "detail": "job runs",
                    "state": "unchanged",
                    "retry": "after_seconds",
                    "retry_after_s": 5,
                },
                request=httpx.Request("PUT", "http://t"),
            )
            raise httpx.HTTPStatusError("409", request=resp.request, response=resp)
        out = await super().load_document(session_id, text, **kw)
        self.doc[session_id] = text
        return out

    async def fill_sorries(self, sid, text, **kw):
        self.doc[sid] = text
        self.fill_pass[sid] = 1
        return await super().fill_sorries(sid, text, **kw)

    async def fill_status(self, sid, lease_id=None):
        body = await super().fill_status(sid, lease_id)
        body["pass"] = self.fill_pass.get(sid, 1)
        return body

    def _read(self, name, sid):
        self.reads.append(name)
        if self.on_read is not None:
            hook, self.on_read = self.on_read, None
            hook(sid)
        return {"tool_read": name, "document": self.doc.get(sid)}

    async def get_source(self, sid, lease_id=None):
        return self._read("source", sid)

    async def goals_at_line(self, sid, line, lease_id=None):
        return self._read("goals_at_line", sid)

    async def command_at_line(self, sid, line, lease_id=None):
        return self._read("command_at_line", sid)

    async def get_proof_state(self, sid, lease_id=None):
        return self._read("proof_state", sid)

    async def diagnostic(self, sid, command, lease_id=None):
        return self._read("diagnostic", sid)

    async def get_local_facts(self, sid, lease_id=None):
        return self._read("local_facts", sid)

    async def get_global_facts(self, sid, limit=100, lease_id=None):
        return self._read("global_facts", sid)

    async def hover_at(self, sid, line, column, lease_id=None):
        return self._read("hover_at", sid)

    async def definition_at(self, sid, line, column, lease_id=None):
        return self._read("definition_at", sid)

    async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
        return self._read("sledgehammer", sid)

    async def sledgehammer_at(self, sid, line, subgoal=1, timeout_s=30, lease_id=None):
        return self._read("sledgehammer_at", sid)

    async def save_checkpoint(self, sid, lease_id=None):
        return self._read("save_checkpoint", sid)

    async def get_history(self, sid, lease_id=None):
        return self._read("history", sid)

    async def get_last_report(self, sid, lease_id=None):
        return self._read("last_report", sid)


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


def _start_job(pool, fake, path):
    """Open the file and start a fill job that keeps running; the session id of the binding."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    _call(lsp_app.isabelle_open(file_path=path))
    assert _call(fill_tools.isabelle_fill_sorries(file_path=path, patience_s=0.0))["continuing"]
    return pool.peek_binding(path).session_id


def _document_reads(path):
    """Every LSP tool that reads the file's session document, as (name, coroutine factory)."""
    from mcp_servers.lsp import app as a  # pylint: disable=import-outside-toplevel

    return [
        ("isabelle_source", lambda: a.isabelle_source(file_path=path)),
        ("isabelle_goal", lambda: a.isabelle_goal(file_path=path, line=2)),
        ("isabelle_command_at_line", lambda: a.isabelle_command_at_line(file_path=path, line=2)),
        ("isabelle_proof_state", lambda: a.isabelle_proof_state(file_path=path)),
        ("isabelle_query", lambda: a.isabelle_query(file_path=path, command="thm a")),
        ("isabelle_local_facts", lambda: a.isabelle_local_facts(file_path=path)),
        ("isabelle_global_facts", lambda: a.isabelle_global_facts(file_path=path)),
        ("isabelle_hover_info", lambda: a.isabelle_hover_info(file_path=path, line=2, column=7)),
        ("isabelle_definition", lambda: a.isabelle_definition(file_path=path, line=2, column=7)),
        ("isabelle_sledgehammer", lambda: a.isabelle_sledgehammer(file_path=path)),
        ("isabelle_sledgehammer@line", lambda: a.isabelle_sledgehammer(file_path=path, line=2)),
        ("isabelle_checkpoint", lambda: a.isabelle_checkpoint(file_path=path)),
        ("isabelle_history", lambda: a.isabelle_history(file_path=path)),
        ("isabelle_last_report", lambda: a.isabelle_last_report(file_path=path)),
    ]


def _is_fill_refusal(out: dict) -> bool:
    """The caller-contract answer of a read the fill job refused: nothing ran, retry later,
    with advice to poll or cancel the job."""
    advice = " ".join(out.get("advice") or [])
    return (
        out.get("error") == "fill_in_flight"
        and out.get("state") == "unchanged"
        and out.get("retry") == "after_seconds"
        and (out.get("retry_after_s") or 0) > 0
        and bool(out.get("detail"))
        and "isabelle_fill_status" in advice
        and "isabelle_fill_cancel" in advice
    )


# ---------------------------------------------------------------------------- D1 (MCP-4)
def test_r5_split_pass_document_is_never_shown_as_the_file(tmp_path, doc):
    """Reviewer's R5, inverted. While the job runs its split pass (status ``pass`` 2) the
    session holds the pass-1 patch with skeletons: every tool that reads the session's document
    answers fill_in_flight and reads nothing; the skeleton reaches no answer."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    path = _thy(tmp_path, "Split")
    sid = _start_job(pool, fake, path)
    fake.doc[sid], fake.fill_pass[sid] = SKELETON, 2  # the split pass reloaded its own text
    answers = {name: _call(make()) for name, make in _document_reads(path)}
    shown = [name for name, out in answers.items() if "subgoal sorry" in json.dumps(out)]
    refused = [name for name, out in answers.items() if _is_fill_refusal(out)]
    print("D1 pass 2: reads", fake.reads, "| shown skeleton:", shown, "| refused:", len(refused))
    assert shown == []
    assert fake.reads == []
    assert sorted(refused) == sorted(answers)
    assert answers["isabelle_source"]["fill"]["pass"] == 2
    # the file's own report (the last load of the file) is still the file's: not refused
    diag = _call(lsp_app.isabelle_diagnostic_messages(file_path=path))
    assert "error" not in diag and diag["messages"] == []


def test_d1_pass_one_reads_the_submitted_text_as_before(tmp_path, doc):
    """In pass 1 the session's document is the submitted text, the file: reads answer as
    before; the status is read before and after the read."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    path = _thy(tmp_path, "One")
    _start_job(pool, fake, path)
    polls = fake.status_calls
    src = _call(lsp_app.isabelle_source(file_path=path))
    assert src["document"] == open(path, encoding="utf-8").read()
    assert fake.reads == ["source"] and fake.status_calls - polls >= 2


def test_d1_a_read_that_overlaps_the_switch_to_the_split_pass_is_not_shown(tmp_path, doc):
    """The status says pass 1 before the read; the split pass's reload lands while the read
    runs (the read sees the skeleton), and the status after says pass 2: the read is dropped."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    path = _thy(tmp_path, "Overlap")
    sid = _start_job(pool, fake, path)

    def split_pass_starts(s):
        fake.doc[s], fake.fill_pass[s] = SKELETON, 2

    fake.on_read = split_pass_starts
    out = _call(lsp_app.isabelle_goal(file_path=path, line=2))
    print("D1 overlap:", out)
    assert "subgoal sorry" not in json.dumps(out)
    assert _is_fill_refusal(out) and fake.reads == ["goals_at_line"] and sid


def test_d1_a_job_that_ends_during_the_read_is_not_read_again(tmp_path, doc):
    """The status says pass 1 before the read; the job ends while the read runs and leaves
    its own text in the session: the read is dropped. Owner decision M3 (2026-11-20): the read
    is not repeated for the caller (it used to load the file and read again); the answer says
    the job ended and nothing is shown, and the caller's next call loads the file and reads."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    path = _thy(tmp_path, "Ends")
    sid = _start_job(pool, fake, path)

    def job_ends(s):
        fake.fill_state[s], fake.doc[s] = "done", SKELETON

    fake.on_read = job_ends
    loads = len(fake.loads)
    out = _call(lsp_app.isabelle_source(file_path=path))
    print("D1 ends during the read:", out, "| loads:", len(fake.loads) - loads)
    assert "subgoal sorry" not in json.dumps(out)
    assert out["error"] == "fill_ended_during_call" and out["state"] == "unchanged"
    assert len(fake.loads) == loads and fake.reads == ["source"]
    assert pool.peek_binding(path).fill_job is False and sid
    again = _call(lsp_app.isabelle_source(file_path=path))  # the caller's next call
    assert again["document"] == open(path, encoding="utf-8").read()
    assert len(fake.loads) == loads + 1 and fake.reads == ["source", "source"]


def test_d1_the_fill_advice_names_the_reads_refused_in_the_split_pass():
    """The advice of a continuing job says that reads of the file's session are refused while
    the split pass runs, not only document-changing tools (fill_tools.py:69-73)."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    out = fill_tools.shape(_fill_body("running"), continuing=True)
    text = " ".join(out["advice"])
    assert "split pass" in text and "reads" in text
    assert "isabelle_diagnostic_messages" in text


# ---------------------------------------------------------------------------- D2 (MCP-1)
@pytest.fixture(name="lsp")
def _lsp():
    """The LSP process's own pool with a plain LspFake; emptied again after the test."""
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, LspFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def _asgi(manager):
    async def app(scope, receive, send):
        await manager.handle_request(scope, receive, send)

    return app


HDR = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}


async def _init(http):
    r = await http.post("/mcp", json=INIT, headers=HDR)
    sid = r.headers.get("mcp-session-id")
    h = {**HDR, "mcp-protocol-version": "2025-06-18"}
    if sid:
        h["mcp-session-id"] = sid
    await http.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=h
    )
    return sid, h


async def _tool(http, h, name, args, rid=2):
    return await http.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        },
        headers=h,
    )


def _payload(r) -> dict:
    return json.loads(r.json()["result"]["content"][0]["text"])


def _text(result) -> dict:
    return json.loads(result.content[0].text)


async def _until(cond, limit_s=2.0):
    """Wait (bounded) for what the ended connection's run does after its transport ends."""
    loop = asyncio.get_running_loop()
    end = loop.time() + limit_s
    while not cond() and loop.time() < end:
        await asyncio.sleep(0.01)
    return cond()


def test_r2_a_streamable_http_connection_that_ends_releases_its_files(tmp_path, lsp):
    """Reviewer's R2, inverted. A opens two files and starts a fill job, then ends its MCP
    session (DELETE). Both of A's file sessions are released (the server ends the job with the
    lease), and nothing of A stays in the pool: no binding, no registry entry, no memory streak.
    B's file stays. A reconnect is a new connection: it cannot reach A's job, and an open
    acquires anew."""
    from mcp.server.streamable_http_manager import (  # pylint: disable=import-outside-toplevel
        StreamableHTTPSessionManager,
    )

    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    a_file, shared = _thy(tmp_path, "OnlyA"), _thy(tmp_path, "Shared")
    mgr = StreamableHTTPSessionManager(app=lsp_app.mcp._mcp_server, json_response=True)  # pylint: disable=protected-access
    out: dict = {}

    async def run():
        async with mgr.run():
            transport = httpx.ASGITransport(app=_asgi(mgr))
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
                _, ha = await _init(http)
                _, hb = await _init(http)
                _payload(await _tool(http, ha, "isabelle_open", {"file_path": shared}))
                _payload(await _tool(http, hb, "isabelle_open", {"file_path": shared}))
                _payload(await _tool(http, ha, "isabelle_open", {"file_path": a_file}))
                st = _payload(
                    await _tool(
                        http, ha, "isabelle_fill_sorries", {"file_path": a_file, "patience_s": 0}
                    )
                )
                assert st["continuing"] is True
                bindings = pool._bindings  # pylint: disable=protected-access
                a_conn = next(c for (c, p) in bindings if p == os.path.realpath(a_file))
                a_sids = {b.session_id for (c, _), b in bindings.items() if c is a_conn}
                b_bind = next(b for (c, _), b in bindings.items() if c is not a_conn)
                out["delete"] = (await http.delete("/mcp", headers=ha)).status_code
                out["released_in_time"] = await _until(lambda: a_sids <= set(fake.released))
                out["a_sids"], out["released"] = sorted(a_sids), list(fake.released)
                out["a_keys"] = [p for (c, p) in bindings if c is a_conn]
                out["a_entries"] = [e.session_id for e in pool.registry.all() if e.owner is a_conn]
                out["a_streak"] = a_conn in pool.registry._memory_failures  # pylint: disable=protected-access
                out["jobs_running"] = [s for s, v in fake.fill_state.items() if v == "running"]
                out["b_kept"] = (
                    b_bind.session_id not in fake.released
                    and bindings.get((b_bind.conn, b_bind.file_path)) is b_bind
                )
                # A's agent reconnects: a new connection, which cannot reach A's earlier job
                _, ha2 = await _init(http)
                out["reconnect"] = _payload(
                    await _tool(http, ha2, "isabelle_fill_status", {"file_path": a_file})
                ).get("error")
                acquired = len(fake.acquired)
                out["reopen"] = _payload(
                    await _tool(http, ha2, "isabelle_open", {"file_path": a_file})
                )["synced"]
                out["reopen_acquired"] = len(fake.acquired) - acquired

    asyncio.run(run())
    print("D2 R2:", json.dumps(out, indent=1, default=str))
    assert out["delete"] == 200 and out["released_in_time"] is True
    assert out["a_keys"] == [] and out["a_entries"] == [] and out["a_streak"] is False
    assert out["jobs_running"] == []  # the server ends A's job with its lease
    assert out["b_kept"] is True
    assert out["reconnect"] == "no_fill_job"  # documented: a reconnect starts anew
    assert out["reopen"] is True and out["reopen_acquired"] == 1


def test_r4_connections_that_end_leave_nothing_held(tmp_path, lsp):
    """Reviewer's R4, inverted. Five memory-transport connections each open one file and end:
    each one's session is released when it ends; no binding, no registry entry remains."""
    from mcp.shared.memory import (  # pylint: disable=import-outside-toplevel
        create_connected_server_and_client_session,
    )

    from mcp_servers.common import KIND_BINDING  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    path = _thy(tmp_path, "Same")

    async def one():
        async with create_connected_server_and_client_session(lsp_app.mcp) as c:
            assert _text(await c.call_tool("isabelle_open", {"file_path": path}))["synced"]

    async def run():
        for _ in range(5):
            await one()
        await _until(lambda: len(fake.released) >= 5)

    asyncio.run(run())
    print(
        "D2 R4: bindings",
        len(pool._bindings),
        "registry",
        len(pool.registry.all()),  # pylint: disable=protected-access
        "acquired",
        len(fake.acquired),
        "released",
        len(fake.released),
    )
    assert len(fake.acquired) == 5 and len(fake.released) == 5
    assert pool._bindings == {}  # pylint: disable=protected-access
    assert [e for e in pool.registry.all() if e.kind == KIND_BINDING] == []


class _BusyOnceFake(LspFake):
    """The first release of each session is refused 409 session_busy (an operation the ended
    connection started still runs server-side); a close is accepted."""

    def __init__(self):
        super().__init__()
        self.refused: list = []

    async def release_session(self, session_id, lease_id=None):
        if session_id not in self.refused:
            self.refused.append(session_id)
            resp = httpx.Response(
                409,
                json={
                    "error": "session_busy",
                    "detail": "busy",
                    "state": "unchanged",
                    "retry": "after_seconds",
                    "retry_after_s": 1,
                },
                request=httpx.Request("POST", "http://t"),
            )
            raise httpx.HTTPStatusError("409", request=resp.request, response=resp)
        return await super().release_session(session_id, lease_id)


def test_d2_a_busy_session_of_an_ended_connection_is_closed_once_free(tmp_path, lsp, monkeypatch):
    """The connection ends while its session still runs an operation: the release is refused
    (409); the session is closed once the server accepts, and the pool forgets it at once."""
    from mcp.shared.memory import (  # pylint: disable=import-outside-toplevel
        create_connected_server_and_client_session,
    )

    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, _ = lsp
    fake = _BusyOnceFake()
    pool._client = fake  # pylint: disable=protected-access
    try:
        from mcp_servers.common import connections  # pylint: disable=import-outside-toplevel

        monkeypatch.setattr(connections, "RETRY_EVERY_S", 0.01)
    except ImportError:  # before the fix: no such module (the test then fails on its asserts)
        pass
    path = _thy(tmp_path, "Busy")

    async def run():
        async with create_connected_server_and_client_session(lsp_app.mcp) as c:
            await c.call_tool("isabelle_open", {"file_path": path})
        await _until(lambda: bool(fake.closed))

    asyncio.run(run())
    print("D2 busy: refused", fake.refused, "closed", fake.closed)
    assert fake.refused == ["s1"] and fake.closed == ["s1"]
    assert pool._bindings == {} and pool.registry.all() == []  # pylint: disable=protected-access


class _StepwiseFake:
    def __init__(self):
        self.n = 0
        self.closed: list = []

    async def acquire_session(self, theories, field, reuse_dirty=True, **kw):
        self.n += 1
        return {"session_id": f"t{self.n}", "lease_id": f"T{self.n}"}

    async def enter_theory(self, sid, name, imports=None, lease_id=None):
        return {"success": True}

    async def close_session(self, sid, lease_id=None):
        self.closed.append(sid)
        return {}


def test_d2_stepwise_connection_that_ends_closes_its_theory_session():
    """The stepwise server has the same design (stepwise/pool.py): a connection that ended
    kept its theory session leased until the server's reaper. Now it is closed when the
    connection ends, and nothing of it stays in the pool."""
    from mcp.shared.memory import (  # pylint: disable=import-outside-toplevel
        create_connected_server_and_client_session,
    )

    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    fake, saved = _StepwiseFake(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    try:

        async def run():
            async with create_connected_server_and_client_session(sw.mcp) as c:
                r = await c.call_tool("enter_theory", {"name": "T"})
                assert "entered theory" in r.content[0].text
            await _until(lambda: bool(fake.closed))

        asyncio.run(run())
        print("D2 stepwise: closed", fake.closed, "registry", sw.pool.registry.all())
        assert fake.closed == ["t1"]
        assert sw.pool.registry.all() == [] and len(sw.pool._current) == 0  # pylint: disable=protected-access
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


# ---------------------------------------------------------------------------- D4 (MCP-3)
def _two_connections_with_idle_files(tmp_path, pool):
    """Agents A and B of one LSP process (fake contexts, as in the A5 test), each with one
    open file that has been idle for five minutes."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    a_conn, b_conn = _Conn(), _Conn()
    a_file, b_file = _thy(tmp_path, "OnlyA"), _thy(tmp_path, "OnlyB")
    _call(lsp_app.isabelle_open(file_path=a_file, ctx=a_conn))
    _call(lsp_app.isabelle_open(file_path=b_file, ctx=b_conn))
    for e in pool.registry.all():
        e.last_used_at = time.time() - 300
    return a_conn, b_conn, b_file


def _own_advice_only(out: dict) -> None:
    """A memory 503 answer of B's call: B's sessions and B's advice, nothing of A's."""
    assert out["error"] == "memory_pressure"
    assert [s["for"] for s in out["your_sessions"]] == ["file OnlyB.thy"]
    assert "OnlyA" not in json.dumps(out)
    assert out["failures_in_a_row"] == 1


def test_d4_multi_attempt_memory_503_advises_on_the_callers_own_sessions(tmp_path, lsp):
    """The scratch create of isabelle_multi_attempt is refused for memory: the candidate's
    advice covers the calling connection's sessions only (A's idle file is not B's to
    release), and the memory-failure streak is the caller's own."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    a_conn, b_conn, b_file = _two_connections_with_idle_files(tmp_path, pool)
    fake.fail_create_503 = True
    _call(lsp_app.isabelle_run_code(chunk="lemma c: True by simp", ctx=a_conn))  # A fails too
    (cand,) = _call(
        lsp_app.isabelle_multi_attempt(
            file_path=b_file, line=2, candidates=["lemma b: True by simp"], ctx=b_conn
        )
    )
    print("D4 multi_attempt 503:", cand["your_sessions"], cand["advice"])
    _own_advice_only(cand)


def test_d4_run_code_memory_503_advises_on_the_callers_own_sessions(tmp_path, lsp):
    """The same for isabelle_run_code (a scratch create refused for memory)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    a_conn, b_conn, _ = _two_connections_with_idle_files(tmp_path, pool)
    fake.fail_create_503 = True
    _call(lsp_app.isabelle_run_code(chunk="lemma c: True by simp", ctx=a_conn))  # A fails too
    out = _call(lsp_app.isabelle_run_code(chunk="lemma d: True by simp", ctx=b_conn))
    print("D4 run_code 503:", out["your_sessions"], out["advice"])
    assert out["success"] is False
    _own_advice_only(out)


def test_d4_every_connection_lists_and_may_close_the_shared_scratch_sessions(tmp_path, lsp):
    """A warm scratch session serves every connection (each use is a full reset load), so each
    connection lists it as its own, and its memory advice names it as releasable; any
    connection's isabelle_release_idle closes it while it is idle."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import memory_tools  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    a_conn, b_conn, _ = _two_connections_with_idle_files(tmp_path, pool)
    assert _call(lsp_app.isabelle_run_code(chunk="lemma c: True by simp", ctx=a_conn))["success"]
    listed = {
        name: [
            (s["kind"], s["for"])
            for s in _call(memory_tools.isabelle_list_sessions(ctx=conn))["sessions"]
        ]
        for name, conn in (("A", a_conn), ("B", b_conn))
    }
    print("D4 listings:", listed)
    assert sorted(listed["A"]) == [
        ("binding", "file OnlyA.thy"),
        ("scratch", "scratch default/plain"),
    ]
    assert sorted(listed["B"]) == [
        ("binding", "file OnlyB.thy"),
        ("scratch", "scratch default/plain"),
    ]
    fake.fail_create_503 = True  # B's next scratch context is new: its create is refused
    out = _call(
        lsp_app.isabelle_run_code(
            chunk="lemma d: True by simp", imports=["Complex_Main"], ctx=b_conn
        )
    )
    assert "scratch default/plain" in json.dumps(out["advice"])
    rel = _call(memory_tools.isabelle_release_idle(ctx=b_conn))
    assert rel["scratch_closed"] == 1 and len(fake.closed) == 1
