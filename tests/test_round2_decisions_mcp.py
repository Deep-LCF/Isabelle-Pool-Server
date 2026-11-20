"""The owner's round-2 decisions on the MCP servers (2026-11-20), with fakes only (no server, no
live call):

- M7 (weak references as a second safety): no structure of either MCP server keeps a caller's
  MCP session object (``ctx.session``) alive. When that object is collected without ``on_end``
  having run, its records go: released on its own event loop while it runs, else dropped and
  each held session recorded as a residue for the server's lease reaper.
"""

from __future__ import annotations

import asyncio
import gc
import json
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
