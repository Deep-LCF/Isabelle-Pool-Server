"""C2 of the third fix round (``BUILDER_BRIEF_ROUND2_FIXES3.md`` Part C; re-audit MCP4-2): a
session that a stepwise ``verify_batch`` item or ``enter_theory`` holds stays in a record of the
connection until its close is seen, so the end-of-session release closes it.

mcp's lowlevel ``Server.run`` cancels the handlers in flight when the stdio transport closes, and
anyio keeps cancelling every await of a cancelled handler: the item's own cleanup ``await
close_session`` is cut. It used to unregister the session first, and ``_begin_theory``'s new
session was never registered, so the run's end release saw neither and the session stayed leased
until the server's lease reaper (7200 s).

The reviewer's scratch test ``r4audit_MCP/tests/test_r4_stdio_batch.py`` (child ``r4_child.py``,
here ``mcp_stdio_child_stepwise.py``), inverted, plus unit tests of the records. Real stdio child
processes under mcp's own stdio client; fakes only, no server."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import httpx
import pytest

from tests.mcp.common.test_connections import _StepwiseFake
from tests.mcp.common.test_stdio_end import _Ctx, _Sess

pytest.importorskip("mcp")
CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_stdio_child_stepwise.py")
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _env() -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("ISABELLE_MCP_TRANSPORT", "ISABELLE_MCP_LSP_TRANSPORT")
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _rows(path) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line)["what"] for line in fh if line.strip()]


async def _call_then_end(tmp_path, tool: str, args: dict, argv: list, end_after_s):
    """One tool call; the client ends the session ``end_after_s`` after the call started (stdin
    closed, SIGTERM 2 s later, SIGKILL 2 s after that), or waits for the answer when None."""
    from mcp import ClientSession  # pylint: disable=import-outside-toplevel
    from mcp.client.stdio import (  # pylint: disable=import-outside-toplevel
        StdioServerParameters,
        stdio_client,
    )

    log, err = tmp_path / "child.log", tmp_path / "child.err"
    params = StdioServerParameters(
        command=sys.executable, env=_env(), args=[CHILD, str(log), *[str(a) for a in argv]]
    )
    with open(err, "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                call = asyncio.ensure_future(session.call_tool(tool, args))
                if end_after_s is None:
                    await call
                else:
                    await asyncio.sleep(end_after_s)
                    call.cancel()
                    try:
                        await call
                    except BaseException:  # pylint: disable=broad-exception-caught
                        pass
    await asyncio.sleep(0.5)
    return _rows(log), err.read_text(encoding="utf-8")


BATCH = ("verify_batch", {"items": [{"name": "B", "chunk": "lemma x: True by simp"}]})


@needs_posix
def test_c2_control_a_finished_batch_closes_its_session(tmp_path):
    rows, _ = asyncio.run(_call_then_end(tmp_path, *BATCH, [0.2], None))
    print("C2 batch control:", rows)
    assert "acquire t1" in rows and rows.count("close t1") == 1


@needs_posix
def test_c2_a_batch_in_flight_at_the_stdio_end_is_closed(tmp_path):
    """Reviewer's test, inverted: the chunk would end 0.5 s after stdin closes. The item's own
    close is cut by the cancellation, and the end release closes the session before the process
    ends (it used to stay leased until the server's lease reaper)."""
    rows, err = asyncio.run(_call_then_end(tmp_path, *BATCH, [1.5], 1.0))
    print("C2 batch at end:", rows)
    assert "acquire t1" in rows
    assert "close t1" in rows, err[-1500:]
    assert rows.index("close t1") < rows.index("child exit")


@needs_posix
def test_c2_an_enter_theory_in_flight_at_the_stdio_end_is_closed(tmp_path):
    """Reviewer's test, inverted: ``_begin_theory``'s own cleanup (close on BaseException) is
    cut by the same cancellation; the session it acquired is in the connection's record, so the
    end release closes it."""
    rows, err = asyncio.run(_call_then_end(tmp_path, "enter_theory", {"name": "T"}, [0, 1.5], 1.0))
    print("C2 enter at end:", rows)
    assert "acquire t1" in rows
    assert "close t1" in rows, err[-1500:]
    assert rows.index("close t1") < rows.index("child exit")


# ------------------------------------------------------------------- the records, in process
class _Fake(_StepwiseFake):
    """verify_chunk and enter_theory as given; close_session refused ``refuse`` times (409)."""

    def __init__(self, refuse: int = 0):
        super().__init__()
        self.refuse = refuse
        self.enter_fails = False

    async def enter_theory(self, sid, name, imports=None, lease_id=None):
        if self.enter_fails:
            raise RuntimeError("enter failed")
        return {"success": True}

    async def verify_chunk(self, sid, chunk, timeout=None, lease_id=None):
        return {"success": True, "commands": [], "proof_open": False}

    async def close_session(self, sid, lease_id=None):
        if self.refuse:
            self.refuse -= 1
            req = httpx.Request("DELETE", "http://t")
            raise httpx.HTTPStatusError(
                "409",
                request=req,
                response=httpx.Response(
                    409,
                    json={"error": "session_busy", "state": "unchanged", "retry": "after_seconds"},
                    request=req,
                ),
            )
        return await super().close_session(sid, lease_id)


def _with_fake(fake, body):
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    saved = sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    try:
        return body(sw)
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def test_c2_a_batch_item_whose_close_was_refused_stays_recorded_and_the_end_closes_it():
    """The item's close is refused (409): the session stays in the connection's record (it used
    to be forgotten first), and the end release closes it."""
    fake = _Fake(refuse=1)

    def body(sw):
        ctx = _Ctx(_Sess())
        key = sw.pool.conn_key(ctx)
        out = json.loads(asyncio.run(sw.verify_batch(items=[{"name": "B", "chunk": "x"}], ctx=ctx)))
        held = [e.session_id for e in sw.pool.registry.all() if e.owner is key]
        asyncio.run(sw.pool.release_connection(key))
        return out, held, list(fake.closed), sw.pool.registry.all()

    out, held, closed, left = _with_fake(fake, body)
    print("C2 refused close:", out, held, closed)
    assert out[0]["success"] is True
    assert held == ["t1"] and closed == ["t1"] and left == []


def test_c2_an_enter_theory_that_failed_and_whose_close_was_refused_stays_recorded():
    fake = _Fake(refuse=1)
    fake.enter_fails = True

    def body(sw):
        ctx = _Ctx(_Sess())
        key = sw.pool.conn_key(ctx)
        with pytest.raises(RuntimeError, match="enter failed"):
            asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        held = [e.session_id for e in sw.pool.registry.all() if e.owner is key]
        asyncio.run(sw.pool.release_connection(key))
        return held, list(fake.closed), sw.pool.registry.all()

    held, closed, left = _with_fake(fake, body)
    assert held == ["t1"] and closed == ["t1"] and left == []


def test_c2_a_finished_batch_and_enter_leave_no_extra_record():
    """The normal paths: a closed batch item leaves no record; an entered theory is the one
    current theory record."""
    fake = _Fake()

    def body(sw):
        ctx = _Ctx(_Sess())
        key = sw.pool.conn_key(ctx)
        asyncio.run(sw.verify_batch(items=[{"name": "B", "chunk": "x"}], ctx=ctx))
        after_batch = [e.session_id for e in sw.pool.registry.all()]
        asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        after_enter = [(e.session_id, e.kind) for e in sw.pool.registry.all()]
        names = asyncio.run(sw.pool.release_connection(key))
        return after_batch, after_enter, names, list(fake.closed)

    after_batch, after_enter, names, closed = _with_fake(fake, body)
    assert after_batch == [] and after_enter == [("t2", "theory")]
    assert closed == ["t1", "t2"] and names == ["theory T (its proof state is gone)"]
