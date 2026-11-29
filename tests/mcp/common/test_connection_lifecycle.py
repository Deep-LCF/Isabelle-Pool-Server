"""The owner's round-2 decisions on the MCP servers (2026-11-20), with fakes only (no server, no
live call):

- M7 (weak references as a second safety): no structure of either MCP server keeps a caller's
  MCP session object (``ctx.session``) alive. When that object is collected without ``on_end``
  having run, its records go: released on its own event loop while it runs, else dropped and
  each held session recorded as a residue for the server's lease reaper.
- M8 (our own idle release in both MCP servers): a connection with no tool call for the idle
  release time (default 1800 s; 0 disables) is released through the same path as ``on_end``,
  by a timer of the MCP process; the first call it makes afterwards is told so, and starts
  fresh. A fake clock stands in for the time.
- M3, MCP side (no automatic retry; the retry word ``unknown``): the server's memory answers say
  ``retry: unknown`` with no time; a step whose prover ran out of memory answers the memory 503
  with ``state`` ``rolled_back`` (a load: ``reset``; no ``suspension`` since the memory round).
  The MCP names no time of its own, says what the call left, passes the fields through every
  tool that adds text, keeps the memory-failure streak, and never
  repeats a caller's call (a lost scratch or file session, a read during which a fill job
  ended): the caller decides. The fakes give the server's new shapes.
"""

from __future__ import annotations

import asyncio
import gc
import json
import re
import time
import weakref

import httpx
import pytest

from tests.mcp.common.test_connections import SKELETON, DocFake, _start_job, _StepwiseFake, _until
from tests.mcp.lsp.test_lsp_connections import LspFake, _clear, _thy

pytest.importorskip("mcp")


def _call(coro):
    return json.loads(asyncio.run(coro))


class _Sess:  # pylint: disable=too-few-public-methods
    """A weakly referenceable stand-in for FastMCP's ``ServerSession`` (``ctx.session``)."""


class _Ctx:  # pylint: disable=too-few-public-methods
    """A fake FastMCP ``Context`` whose ``session`` is the connection's MCP session object."""

    def __init__(self, session) -> None:
        self.session = session


@pytest.fixture(name="lsp")
def _lsp():
    """The LSP process's own pool with a fresh LspFake; emptied again after the test."""
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, LspFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    residue = getattr(getattr(pool, "connections", None), "residue", None)
    if residue is not None:
        residue.clear()
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


@pytest.fixture(name="stepwise")
def _stepwise():
    """The stepwise process's own pool with a fake client; emptied again after the test."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    fake, saved = _StepwiseFake(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    yield sw, fake
    sw.pool._client = saved  # pylint: disable=protected-access
    sw.pool.registry._entries.clear()  # pylint: disable=protected-access
    sw.pool.registry._memory_failures.clear()  # pylint: disable=protected-access
    sw.pool._current.clear()  # pylint: disable=protected-access


# ---------------------------------------------------------------------------------- M7
def test_m7_lsp_a_collected_session_object_leaves_no_record(tmp_path, lsp):
    """A connection opens a file; its MCP session object is then dropped while the MCP's loop
    runs, and on_end never ran. Nothing of the pool kept the object alive, and the file's
    session is released through the same path as on_end: no binding, no registry entry."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    path = _thy(tmp_path, "Gone")

    async def run():
        sess = _Sess()
        opened = json.loads(await lsp_app.isabelle_open(file_path=path, ctx=_Ctx(sess)))
        sid = next(iter(pool._bindings.values())).session_id  # pylint: disable=protected-access
        ref = weakref.ref(sess)
        del sess
        gc.collect()
        collected = ref() is None
        released = await _until(lambda: sid in fake.released)
        return opened, sid, collected, released

    opened, sid, collected, released = asyncio.run(run())
    print(
        "M7 lsp:",
        sid,
        "collected",
        collected,
        "released",
        fake.released,
        "bindings",
        len(pool._bindings),  # pylint: disable=protected-access
        "registry",
        pool.registry.all(),
    )
    assert opened["synced"] is True
    assert collected is True  # no structure of the pool kept the session object alive
    assert released is True  # released as on_end would
    assert pool._bindings == {} and pool.registry.all() == []  # pylint: disable=protected-access


def test_m7_stepwise_a_collected_session_object_leaves_no_record(stepwise):
    """The same in stepwise: the registry entry used to hold the session object strongly, so
    the weak key never let go. Now the object is collected and its theory session closed."""
    sw, fake = stepwise

    async def run():
        sess = _Sess()
        entered = await sw.enter_theory(name="T", ctx=_Ctx(sess))
        ref = weakref.ref(sess)
        del sess
        gc.collect()
        collected = ref() is None
        closed = await _until(lambda: bool(fake.closed))
        return entered, collected, closed

    entered, collected, closed = asyncio.run(run())
    print("M7 stepwise:", entered, "collected", collected, "closed", fake.closed)
    assert "entered theory" in entered
    assert collected is True and closed is True and fake.closed == ["t1"]
    assert sw.pool.registry.all() == [] and len(sw.pool._current) == 0  # pylint: disable=protected-access


def test_m7_collected_with_no_loop_of_its_own_is_dropped_and_left_as_residue(tmp_path, lsp):
    """The session object is collected after the connection's event loop ended: no release
    can run there (the client belongs to that loop), so the next access of the pool drops the
    records without a server call and records the held session as residue."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    path = _thy(tmp_path, "Orphan")
    sess = _Sess()
    assert _call(lsp_app.isabelle_open(file_path=path, ctx=_Ctx(sess)))["synced"] is True
    sid = next(iter(pool._bindings.values())).session_id  # pylint: disable=protected-access
    ref = weakref.ref(sess)
    del sess
    gc.collect()
    print("M7 no loop:", sid, "collected", ref() is None)
    assert ref() is None  # no structure of the pool kept the session object alive
    pool.conn_key(None)  # the pool's next access, outside any loop
    residue = [r["session_id"] for r in pool.connections.residue]
    print("M7 no loop: residue", pool.connections.residue)
    assert pool._bindings == {} and pool.registry.all() == []  # pylint: disable=protected-access
    assert residue == [sid] and sid not in fake.released


# ---------------------------------------------------------------------------------- M8
def _fake_clock(monkeypatch, connections):
    """Replace the idle release's clock; returns the list whose first item is "now"."""
    now = [time.monotonic()]
    monkeypatch.setattr(connections, "clock", lambda: now[0])
    monkeypatch.setattr(connections, "idle_s", 1800.0)
    return now


def test_m8_lsp_an_idle_connection_is_released_and_its_next_call_is_told(
    tmp_path, lsp, monkeypatch
):
    """Connection A opens a file and starts a fill job, then makes no call for 1900 s; B called
    900 s ago. The idle release lets A's file session go (the server ends the job with the
    lease) and keeps B's. A's next call starts fresh on a new session, and its answer says why;
    the call after it says nothing more."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    now = _fake_clock(monkeypatch, pool.connections)
    a, b = _Ctx(_Sess()), _Ctx(_Sess())
    a_file, b_file = _thy(tmp_path, "IdleA"), _thy(tmp_path, "BusyB")
    _call(lsp_app.isabelle_open(file_path=a_file, ctx=a))
    assert (
        _call(fill_tools.isabelle_fill_sorries(file_path=a_file, patience_s=0.0, ctx=a))[
            "continuing"
        ]
        is True
    )
    a_sid = pool.peek_binding(a_file, ctx=a).session_id
    now[0] += 1000
    _call(lsp_app.isabelle_open(file_path=b_file, ctx=b))
    b_sid = pool.peek_binding(b_file, ctx=b).session_id
    now[0] += 900
    released = asyncio.run(pool.connections.release_idle())
    print("M8 lsp: released", fake.released, "jobs", fake.fill_state)
    assert released == [pool.conn_key(a)]
    assert a_sid in fake.released and b_sid not in fake.released
    assert pool.peek_binding(a_file, ctx=a) is None and pool.peek_binding(b_file, ctx=b)
    assert [e.session_id for e in pool.registry.all()] == [b_sid]
    assert "running" not in fake.fill_state.values()  # the server ended A's job with the lease
    acquired = len(fake.acquired)
    out = _call(lsp_app.isabelle_goal(file_path=a_file, line=2, ctx=a))
    print("M8 lsp: next call", out)
    note = out["mcp_note"]
    assert "no call for 1900 s" in note and "ISABELLE_MCP_LSP_IDLE_RELEASE_S" in note
    assert "IdleA.thy" in note and "fill job" in note and "started fresh" in note
    assert len(fake.acquired) == acquired + 1  # a new session for the file
    assert "mcp_note" not in _call(lsp_app.isabelle_goal(file_path=a_file, line=2, ctx=a))


def test_m8_stepwise_an_idle_theory_is_closed_and_its_next_call_is_told(stepwise, monkeypatch):
    """Stepwise: the connection's theory session is closed after 1801 s without a call; the
    next call (which needs a theory) fails as before, and its error says why, once."""
    sw, fake = stepwise
    now = _fake_clock(monkeypatch, sw.pool.connections)
    ctx = _Ctx(_Sess())
    assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
    now[0] += 1801
    asyncio.run(sw.pool.connections.release_idle())
    assert fake.closed == ["t1"]
    assert sw.pool.registry.all() == [] and len(sw.pool._current) == 0  # pylint: disable=protected-access
    with pytest.raises(RuntimeError) as first:
        asyncio.run(sw.source(ctx=ctx))
    print("M8 stepwise:", first.value)
    msg = str(first.value)
    assert "enter_theory" in msg and "no call for 1801 s" in msg and "theory T" in msg
    assert "ISABELLE_MCP_IDLE_RELEASE_S" in msg
    with pytest.raises(RuntimeError) as second:
        asyncio.run(sw.source(ctx=ctx))
    assert "MCP NOTE" not in str(second.value)


def test_m8_the_mcp_process_s_own_timer_releases_an_idle_connection(tmp_path, lsp, monkeypatch):
    """Nobody calls release_idle: the timer the first call started finds the idle connection
    (its period shortened for the test; the clock is the fake one)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    now = _fake_clock(monkeypatch, pool.connections)
    monkeypatch.setattr(pool.connections, "every_s", 0.01)
    ctx = _Ctx(_Sess())
    path = _thy(tmp_path, "Timer")

    async def run():
        await lsp_app.isabelle_open(file_path=path, ctx=ctx)
        sid = pool.peek_binding(path, ctx=ctx).session_id
        now[0] += 1800
        return sid, await _until(lambda: sid in fake.released)

    sid, released = asyncio.run(run())
    print("M8 timer:", sid, released, fake.released)
    assert released is True and pool._bindings == {}  # pylint: disable=protected-access


def test_m8_a_call_in_flight_is_never_idle_and_zero_disables(tmp_path, lsp, monkeypatch):
    """A call that runs long (a fill job waiting its patience, a load) keeps its connection
    from being idle; ``0`` disables the idle release."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    conns = pool.connections
    now = _fake_clock(monkeypatch, conns)
    ctx = _Ctx(_Sess())
    path = _thy(tmp_path, "Long")
    _call(lsp_app.isabelle_open(file_path=path, ctx=ctx))
    conn = pool.conn_key(ctx)
    conns.begin(conn)  # a call starts and runs on
    now[0] += 5000
    assert asyncio.run(conns.release_idle()) == [] and fake.released == []
    conns.end(conn)
    monkeypatch.setattr(conns, "idle_s", 0.0)
    now[0] += 5000
    assert asyncio.run(conns.release_idle()) == [] and fake.released == []
    monkeypatch.setattr(conns, "idle_s", 1800.0)
    assert asyncio.run(conns.release_idle()) == [conn] and len(fake.released) == 1


# ---------------------------------------------------------------------------------- M3
FACTS = {
    "memory_state": "critical",
    "memory": {
        "used_mb": 13900.0,
        "limit_mb": 14336.0,
        "available_mb": 436.0,
        "pressure_pct": 97.0,
        "source": "cgroup",
    },
    "evictable": [],
    "leased": [],
    "builds_in_flight": {"bigstep": 0, "heap": 0},
    "external_pressure": False,
}


def _oom(state: str) -> dict:
    """The server's answer to a step (``rolled_back``) or a document load (``reset``) whose
    prover ran out of memory (owner decision M3)."""
    return {
        "error": "memory_pressure",
        "state": state,
        "retry": "unknown",
        "detail": "Isabelle: Out of memory (the call was undone)",
        **FACTS,
    }


REFUSED = {
    "error": "memory_pressure",
    "state": "unchanged",
    "retry": "unknown",
    "detail": "cannot start sledgehammer: memory is critical; nothing ran",
    **FACTS,
}
ADMISSION = {
    "error": "memory_pressure",
    "state": "unchanged",
    "retry": "unknown",
    "detail": "cannot create session: memory pressure too high",
    **FACTS,
}
POOL_FULL = {
    "error": "pool_full",
    "state": "unchanged",
    "retry": "unknown",
    "detail": "every session is busy",
}
TIME_CUT = {
    "error": "bigstep_time_cut",
    "state": "unchanged",
    "retry": "unknown",
    "detail": "the build did not have its full time",
    "build_s": 3.0,
    "waited_s": 40.0,
    "timeout_s": 30.0,
}
WAIT_TIME = re.compile(r"\b(retry|repeat|again)\b[^.;]*\b\d+(\.\d+)? s\b", re.I)


def _err(status: int, body: dict, headers=None) -> httpx.HTTPStatusError:
    req = httpx.Request("PUT", "http://server/api/v1/sessions/abc/document")
    resp = httpx.Response(status, json=body, headers=headers or {}, request=req)
    return httpx.HTTPStatusError(str(status), request=req, response=resp)


def _tools():
    from mcp_servers.lsp.server import TOOLS  # pylint: disable=import-outside-toplevel

    return TOOLS


def _translate(status: int, body: dict, headers=None) -> dict:
    from mcp_servers.common import SessionRegistry  # pylint: disable=import-outside-toplevel
    from mcp_servers.common.memory_advice import (  # pylint: disable=import-outside-toplevel
        translate_http_error,
    )

    return translate_http_error(
        _err(status, body, headers), SessionRegistry(), "conn", tools=_tools()
    )


@pytest.mark.parametrize(
    "body",
    [ADMISSION, REFUSED, POOL_FULL, TIME_CUT],
    ids=["admission", "refused", "pool_full", "bigstep_time_cut"],
)
def test_m3_retry_unknown_names_no_time_and_leaves_the_choice_to_the_caller(body):
    """A 503 that says ``retry: unknown`` (no Retry-After) gets no "retry in N s" and no
    invented number: the facts and "you decide". bigstep_time_cut keeps its own word."""
    out = _translate(503, body)
    text = " ".join(out.get("advice") or [])
    print("M3 unknown:", body["error"], out)
    assert out["error"] == body["error"] and out["retry"] == "unknown"
    assert out.get("retry_after_s") is None
    assert not WAIT_TIME.search(text), text
    assert "decide" in text


@pytest.mark.parametrize("state, said", [("rolled_back", "rolled back"), ("reset", "reset")])
def test_m3_a_step_that_ran_out_of_memory_is_said_to_be_undone(state, said):
    """The step 503 says what the call left (never "nothing ran"), passes Isabelle's line and the
    memory facts through, and names no suspension (the memory round: there is none)."""
    out = _translate(503, _oom(state))
    text = " ".join(out["advice"])
    print("M3 oom:", out)
    assert out["state"] == state and out["memory_state"] == "critical"
    assert "suspension" not in out and out["detail"].startswith("Isabelle: Out of memory")
    assert out["memory"]["used_mb"] == 13900.0 and out["memory"]["limit_mb"] == 14336.0
    assert said in text and "suspend" not in text
    assert "nothing ran" not in text.lower() and "nothing was admitted" not in text.lower()
    assert out.get("retry_after_s") is None and not WAIT_TIME.search(text)


@pytest.mark.parametrize(
    "status, body, headers, said",
    [
        (
            409,
            {
                "error": "session_busy",
                "detail": "busy",
                "state": "unchanged",
                "retry": "after_seconds",
                "retry_after_s": 5,
            },
            None,
            "after 5 s",
        ),
        (
            409,
            {
                "error": "snapshot_outdated",
                "detail": "updating",
                "state": "unchanged",
                "retry": "after_seconds",
                "retry_after_s": 1,
            },
            None,
            "after 1 s",
        ),
        (
            409,
            {
                "error": "sledgehammer_slots_busy",
                "detail": "slots",
                "state": "unchanged",
                "retry": "after_seconds",
                "retry_after_s": 5,
            },
            None,
            "after 5 s",
        ),
        (
            409,
            {
                "error": "bigstep_busy",
                "detail": "a build runs",
                "state": "unchanged",
                "retry": "after_seconds",
                "retry_after_s": 7,
            },
            None,
            "after 7 s",
        ),
        (
            503,
            {
                "error": "gateway_unavailable",
                "detail": "restarting",
                "state": "unchanged",
                "retry": "after_seconds",
                "retry_after_s": 10,
            },
            {"Retry-After": "10"},
            "in 10 s",
        ),
    ],
)
def test_m3_answers_that_still_wait_keep_their_advice(status, body, headers, said):
    """Not memory: these still say after_seconds with the server's time (a guard; also true
    on cbc5d67)."""
    out = _translate(status, body, headers)
    assert said in " ".join(out["advice"]), out


class _M3Step(_StepwiseFake):
    """Stepwise fake whose text-adding calls answer a configured server error."""

    def __init__(self):
        super().__init__()
        self.errors: dict = {}

    def _raise(self, name):
        if name in self.errors:
            raise self.errors.pop(name)

    async def enter_theory(self, sid, name, imports=None, lease_id=None):
        self._raise("enter_theory")
        return await super().enter_theory(sid, name, imports=imports, lease_id=lease_id)

    async def verify_chunk(self, sid, text, timeout=None, lease_id=None):
        self._raise("verify_chunk")
        return {"success": True, "commands": [{"status": "ok"}], "execution_time": 0.1}

    async def diagnostic(self, sid, command, lease_id=None):
        self._raise("diagnostic")
        return {"success": True, "output": "ok"}


def _is_passed_through(out: dict, state: str) -> bool:
    return (
        out.get("error") == "memory_pressure"
        and out.get("state") == state
        and out.get("retry") == "unknown"
        and out.get("memory_state") == "critical"
        and out.get("retry_after_s") is None
        and bool(out.get("detail"))
    )


def test_m3_stepwise_tools_that_add_text_pass_the_memory_503_through():
    """verify_chunk (a step that ran out of memory), diagnostic and enter_theory (a refused
    call), and a verify_batch item: each answer carries the server's state, retry and facts."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    fake, saved = _M3Step(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    try:
        ctx = _Ctx(_Sess())
        assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        fake.errors["verify_chunk"] = _err(503, _oom("rolled_back"))
        chunk = json.loads(asyncio.run(sw.verify_chunk(text="by auto", ctx=ctx)))
        fake.errors["diagnostic"] = _err(503, REFUSED)
        diag = json.loads(asyncio.run(sw.diagnostic(command="thm conjI", ctx=ctx)))
        fake.errors["enter_theory"] = _err(503, REFUSED)
        enter = json.loads(asyncio.run(sw.enter_theory(name="U", ctx=_Ctx(_Sess()))))
        fake.errors["verify_chunk"] = _err(503, _oom("rolled_back"))
        (item,) = json.loads(
            asyncio.run(
                sw.verify_batch(
                    items=[{"name": "B", "chunk": "lemma b: True by simp"}], ctx=_Ctx(_Sess())
                )
            )
        )
        print("M3 stepwise:", chunk, diag, enter, item, sep="\n")
        assert _is_passed_through(chunk, "rolled_back") and "suspension" not in chunk
        assert _is_passed_through(diag, "unchanged") and "suspension" not in diag
        assert _is_passed_through(enter, "unchanged") and "suspension" not in enter
        assert _is_passed_through(item, "rolled_back") and item["name"] == "B"
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool.registry._memory_failures.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


class _M3Lsp(LspFake):
    """LspFake whose calls answer configured server errors once each: ``load`` (every
    load_document), ``fill``, ``query``, ``restore``, ``heap``."""

    def __init__(self):
        super().__init__()
        self.errors: dict = {}
        self.restores = 0

    def _raise(self, name):
        if name in self.errors:
            raise self.errors.pop(name)

    async def load_document(self, session_id, text, **kw):
        self._raise("load")
        return await super().load_document(session_id, text, **kw)

    async def fill_sorries(self, sid, text, **kw):
        self._raise("fill")
        return await super().fill_sorries(sid, text, **kw)

    async def diagnostic(self, sid, command, lease_id=None):
        self._raise("query")
        return {"success": True, "output": "ok"}

    async def restore_checkpoint(self, sid, checkpoint_id, lease_id=None):
        self.restores += 1
        self._raise("restore")
        return {"success": True}

    async def heap_build(self, task_group, project, session_name=None):
        self._raise("heap")
        return {"status": "ready"}


@pytest.fixture(name="m3lsp")
def _m3lsp():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, _M3Lsp()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def test_m3_lsp_tools_that_add_text_pass_the_memory_503_through(tmp_path, m3lsp):
    """A file load that ran out of memory (reset), a refused query and fill job start, a
    scratch load of multi_attempt and a heap build's admission: each answer carries
    the server's state, retry and facts, with no time of the MCP's own."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    _, fake = m3lsp
    path = _thy(tmp_path, "Oom")
    fake.errors["load"] = _err(503, _oom("reset"))
    sync = _call(lsp_app.isabelle_sync(file_path=path))
    fake.errors["query"] = _err(503, REFUSED)
    query = _call(lsp_app.isabelle_query(file_path=path, command="thm conjI"))
    fake.errors["fill"] = _err(503, REFUSED)
    fill = _call(fill_tools.isabelle_fill_sorries(file_path=path, patience_s=0.0))
    _call(lsp_app.isabelle_sync(file_path=path))  # the file's own load, before the scratch one
    fake.errors["load"] = _err(503, _oom("reset"))
    (cand,) = _call(
        lsp_app.isabelle_multi_attempt(file_path=path, line=2, candidates=["lemma b: True by simp"])
    )
    fake.errors["heap"] = _err(503, ADMISSION)
    heap = _call(lsp_app.isabelle_build_heap(task_group="g", project="/p"))
    print("M3 lsp:", sync, query, fill, cand, heap, sep="\n")
    assert _is_passed_through(sync, "reset") and "suspension" not in sync
    assert "reset" in " ".join(sync["advice"])
    assert _is_passed_through(query, "unchanged") and "suspension" not in query
    assert _is_passed_through(fill, "unchanged")
    assert _is_passed_through(cand, "reset")
    assert _is_passed_through(heap, "unchanged")


def test_m3_a_memory_503_a_tool_answers_itself_keeps_the_failure_streak(tmp_path, lsp):
    """run_code answers a scratch create's memory 503 itself (it does not raise): the guard
    used to end the streak after it, so failures never counted up and the advice never told
    the agent to stop. Now the second refusal in a row is the second."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    _, fake = lsp
    fake.fail_create_503 = True
    first = _call(lsp_app.isabelle_run_code(chunk="lemma c: True by simp"))
    second = _call(lsp_app.isabelle_run_code(chunk="lemma d: True by simp"))
    print("M3 streak:", first["failures_in_a_row"], second["failures_in_a_row"], second["advice"])
    assert (first["failures_in_a_row"], second["failures_in_a_row"]) == (1, 2)
    assert any("stop and tell the user" in a for a in second["advice"])


def test_m3_a_lost_scratch_session_is_not_repeated(lsp):
    """The warm scratch session is gone (a 404): run_code used to make the call once more on
    a fresh session. Now the caller gets session_gone (nothing ran), the gone session is
    dropped, and nothing was loaded."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    fake.fail_load_404_times = 1
    out = _call(lsp_app.isabelle_run_code(chunk="lemma c: True by simp"))
    creates = [c for c in fake.created if (c["label"] or "").startswith("scratch")]
    print("M3 scratch 404:", out, "creates", len(creates), "loads", len(fake.loads))
    assert out["success"] is False and out["error"] == "session_gone"
    assert len(creates) == 1 and fake.loads == [] and fake.closed == ["s1"]
    assert "not repeat" in out["advice"][0] and pool.registry.all() == []


def test_m3_a_lost_file_session_is_not_repeated(tmp_path, m3lsp):
    """The file's session is gone (a 404 on its load): the sync used to acquire a new session
    and load again within the call. Now the call answers session_gone; the caller's next call
    opens the file on a fresh session with the task group it chose."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = m3lsp
    path = _thy(tmp_path, "Lost")
    _call(lsp_app.isabelle_open(file_path=path, task_group="g1"))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("(* edited *)\n")
    fake.errors["load"] = _err(
        404,
        {
            "error": "session_gone",
            "detail": "its prover died",
            "state": "discarded",
            "retry": "new_session",
        },
    )
    out = _call(lsp_app.isabelle_sync(file_path=path))
    acquired_in_the_call = len(fake.acquired)
    again = _call(lsp_app.isabelle_sync(file_path=path))
    print("M3 file 404:", out, again, [a["task_group"] for a in fake.acquired])
    assert out["error"] == "session_gone" and out["retry"] == "new_session"
    assert acquired_in_the_call == 1
    assert again["synced"] is True and len(fake.acquired) == 2
    assert fake.acquired[-1]["task_group"] == "g1"
    assert pool.peek_binding(path).session_id == "s2"


def test_m3_a_404_in_a_session_call_is_not_repeated(tmp_path, m3lsp):
    """isabelle_restore's call answers 404: it used to rebind, reload the file and restore
    again. Now it runs once and the caller gets session_gone."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    _, fake = m3lsp
    path = _thy(tmp_path, "Restore")
    _call(lsp_app.isabelle_open(file_path=path))
    fake.errors["restore"] = _err(
        404,
        {"error": "session_gone", "detail": "reaped", "state": "discarded", "retry": "new_session"},
    )
    out = _call(lsp_app.isabelle_restore(file_path=path, checkpoint_id=1))
    print("M3 restore 404:", out, "restores", fake.restores, "acquired", len(fake.acquired))
    assert out["error"] == "session_gone" and fake.restores == 1 and len(fake.acquired) == 1


@pytest.fixture(name="doc")
def _doc():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, DocFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def test_m3_a_read_during_which_the_fill_job_ends_is_not_repeated(tmp_path, doc):
    """The file's fill job ends while isabelle_source reads the session (which then holds the
    job's text): the read used to load the file and read once more. Now nothing is shown and
    nothing repeated; the answer says why and the next call reads the file."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    path = _thy(tmp_path, "EndsM3")
    _start_job(pool, fake, path)

    def job_ends(s):
        fake.fill_state[s], fake.doc[s] = "done", SKELETON

    fake.on_read = job_ends
    loads = len(fake.loads)
    out = _call(lsp_app.isabelle_source(file_path=path))
    print("M3 read:", out, "reads", fake.reads, "loads", len(fake.loads) - loads)
    assert fake.reads == ["source"] and len(fake.loads) == loads
    assert out.get("error") == "fill_ended_during_call" and "subgoal sorry" not in json.dumps(out)


STOPPED = (
    "a memory error stopped the job (Run out of store - interrupting threads); the "
    "results so far are kept"
)


@pytest.mark.parametrize("filled", [1, 0])
def test_m3_a_fill_job_a_memory_error_stopped_is_not_resubmitted_at_once(filled):
    """A memory error stops the file's fill job (status ``error``; its untried rows say "not
    tried: the job stopped (...)"). The advice used to call them "prove by hand" or say "call
    isabelle_fill_sorries again"; now it says they were not tried and that whether a new job
    helps is unknown: the caller decides from the memory facts."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    not_tried = f"not tried: the job stopped ({STOPPED})"

    def untried(index, line):  # the fifth fix round's C3 fields: never tried, cut by the stop
        return {
            "index": index,
            "line": line,
            "outcome": "skipped",
            "method": None,
            "reason": not_tried,
            "tried": False,
            "cut_by": "memory_error",
        }

    first = (
        {
            "index": 3,
            "line": 2,
            "outcome": "proved",
            "method": "by simp",
            "tried": True,
            "cut_by": None,
        }
        if filled
        else untried(3, 2)
    )
    body = {
        "status": "error",
        "n": 3,
        "done": filled,
        "filled": filled,
        "error": STOPPED,
        "stopped_by": "memory_error",  # the server's field, read since C1 of the fourth round
        "patched_text": "theory T ...",
        "results": [first, untried(5, 4), untried(7, 6)],
    }
    out = fill_tools.shape(body, continuing=False)
    text = " ".join(out["advice"])
    print("M3 fill stopped:", out["advice"])
    assert ("[4, 6]" if filled else "[2, 4, 6]") in text
    assert "unknown" in text and "isabelle_memory_status()" in text
    assert "prove" not in text
    assert not re.search(r"(?<!whether and when to )call isabelle_fill_sorries again", text)
