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
"""

from __future__ import annotations

import asyncio
import gc
import json
import time
import weakref

import pytest
from test_isolation_round2_mcp import _StepwiseFake, _until
from test_isolation_round_mcp import LspFake, _clear, _thy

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
    print("M7 lsp:", sid, "collected", collected, "released", fake.released,
          "bindings", len(pool._bindings), "registry", pool.registry.all())  # pylint: disable=protected-access
    assert opened["synced"] is True
    assert collected is True     # no structure of the pool kept the session object alive
    assert released is True      # released as on_end would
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
    assert ref() is None         # no structure of the pool kept the session object alive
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


def test_m8_lsp_an_idle_connection_is_released_and_its_next_call_is_told(tmp_path, lsp,
                                                                         monkeypatch):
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
    assert _call(fill_tools.isabelle_fill_sorries(file_path=a_file, patience_s=0.0,
                                                  ctx=a))["continuing"] is True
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
