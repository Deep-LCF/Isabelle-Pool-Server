"""C2 of the fourth fix round (``BUILDER_BRIEF_ROUND2_FIXES4.md`` Part C; re-audit MCP5-1): a late
answer that says a session is gone drops only the session it was about, never a theory entered
after it.

Before, stepwise's ``_seen`` (a 200 ``state: discarded``), the guard's ``on_lost`` (an error
answer that says the session is gone) and ``rollback``'s handler dropped the connection's
CURRENT theory: an ``enter_theory`` that ran while a ``verify_chunk`` of the previous theory was
in flight made that chunk's late answer drop the NEW theory. Its session then left every record
without a close (leased until the server's reaper), and the next call said "No active theory".
Now each compares the session id: the answering session is forgotten (the server discarded it),
the current theory stays unless it is that session.

The LSP's drops were already per session: ``pool.lose(binding)`` acts on the binding object the
call used, and the scratch bracket on its own session id; one test pins the LSP's.

The reviewer's scratch test ``r5audit_MCP/tests/test_r5_stepwise.py::
test_r5_c1_a_late_discarded_answer_drops_the_theory_entered_after_it``, inverted. Fakes only."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

import httpx
import pytest
from tests.test_isolation_round2_mcp import _StepwiseFake
from tests.test_round2_fixes_mcp import _Ctx, _Sess

pytest.importorskip("mcp")

DIED_200 = {"success": False, "error": "prover process died", "error_kind": "prover_died",
            "state": "discarded", "retry": "new_session", "commands": [], "proof_open": False}
GONE_404 = {"error": "session_gone", "detail": "its prover died", "state": "discarded",
            "retry": "new_session"}


def _busy(sid: str) -> httpx.HTTPStatusError:
    req = httpx.Request("DELETE", f"http://t/api/v1/sessions/{sid}")
    return httpx.HTTPStatusError("409", request=req, response=httpx.Response(
        409, json={"error": "session_busy", "state": "unchanged", "retry": "after_seconds"},
        request=req))


def _gone(sid: str, route: str) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", f"http://t/api/v1/sessions/{sid}/{route}")
    return httpx.HTTPStatusError("404", request=req,
                                 response=httpx.Response(404, json=GONE_404, request=req))


class _Racy(_StepwiseFake):
    """t1's call runs until ``release`` is set, then answers ``answer(sid)`` (a 200 discarded, or
    raises a 404 session_gone); a close of t1 while it runs is refused (409), as the server
    refuses a busy session."""

    def __init__(self, late: str = "200") -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.running = asyncio.Event()
        self.busy = False
        self.late = late

    async def _late(self, sid: str, route: str) -> Dict[str, Any]:
        self.busy = True
        self.running.set()
        await self.release.wait()
        self.busy = False
        if self.late == "404":
            raise _gone(sid, route)
        return dict(DIED_200)

    async def verify_chunk(self, sid, text, timeout=None, lease_id=None):
        if sid == "t1":
            return await self._late(sid, "verify_chunk")
        return {"success": True, "commands": [], "proof_open": False}

    async def rollback(self, sid, lease_id=None):
        if sid == "t1":
            return await self._late(sid, "rollback")
        return {"success": True}

    async def close_session(self, sid, lease_id=None):
        if sid == "t1" and self.busy:
            raise _busy(sid)
        return await super().close_session(sid, lease_id)


def _with(fake: Any, body: Any) -> Any:
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    saved = sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    try:
        return body(sw)
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def _race(late: str, tool: str):
    """Enter T (t1); ``tool`` on t1 in flight; enter U (t2; t1's close refused, 409); then t1's
    late answer: a 200 discarded or a 404 session_gone."""
    fake = _Racy(late)

    def body(sw):
        ctx = _Ctx(_Sess())

        async def go():
            await sw.enter_theory(name="T", ctx=ctx)
            call = (sw.verify_chunk(text="lemma x: True by auto", ctx=ctx) if tool == "verify_chunk"
                    else sw.rollback(ctx=ctx))
            pending = asyncio.ensure_future(call)
            await fake.running.wait()
            entered = await sw.enter_theory(name="U", ctx=ctx)
            fake.release.set()
            out = await pending
            key = sw.pool.conn_key(ctx)
            cur = sw.pool._current.get(key)  # pylint: disable=protected-access
            recs = sorted(e.session_id for e in sw.pool.registry.all())
            nxt = await sw.verify_chunk(text="lemma y: True by auto", ctx=ctx)
            await sw.pool.release_connection(key)
            return entered, out, cur, recs, nxt, list(fake.closed)

        return asyncio.run(go())

    return _with(fake, body)


@pytest.mark.parametrize("late,tool", [("200", "verify_chunk"), ("404", "verify_chunk"),
                                       ("200", "rollback"), ("404", "rollback")],
                         ids=["seen_200", "guard_404", "rollback_200", "rollback_404"])
def test_c2_a_late_lost_answer_keeps_the_theory_entered_after_it(late, tool):
    """Reviewer's test, inverted: U stays current, its session stays recorded and is the one the
    next call uses; the connection's end closes it. t1, which the server discarded, leaves the
    records (the server has nothing left to close)."""
    entered, out, cur, recs, nxt, closed = _race(late, tool)
    print("C2:", late, tool, "| current:", cur, "| records:", recs, "| next:", str(nxt)[:80],
          "| closed:", closed)
    assert "entered theory 'U'" in entered and "discarded" in str(out)
    assert cur is not None and cur.session_id == "t2" and cur.theory == "U"
    assert recs == ["t2"]
    assert "enter_theory" not in str(nxt) and "success=True" in str(nxt)
    assert "t2" in closed and "t1" not in closed


def test_c2_a_lost_answer_about_the_current_theory_still_drops_it():
    """The control: no second theory; the 200 discarded of the current theory drops it, and the
    next call asks for enter_theory (MCP4-1, unchanged)."""
    fake = _Racy("200")

    def body(sw):
        ctx = _Ctx(_Sess())

        async def go():
            await sw.enter_theory(name="T", ctx=ctx)
            fake.release.set()
            out = await sw.verify_chunk(text="lemma x: True by auto", ctx=ctx)
            cur = sw.pool._current.get(sw.pool.conn_key(ctx))  # pylint: disable=protected-access
            try:
                nxt = await sw.verify_chunk(text="lemma y: True by auto", ctx=ctx)
            except RuntimeError as exc:
                nxt = str(exc)
            return out, cur, sorted(e.session_id for e in sw.pool.registry.all()), nxt

        return asyncio.run(go())

    out, cur, recs, nxt = _with(fake, body)
    assert "state=discarded" in out and cur is None and recs == [] and "enter_theory" in nxt


def test_c2_session_of_reads_the_answering_session_from_the_request():
    from mcp_servers.common.client import session_of  # pylint: disable=import-outside-toplevel
    assert session_of(_gone("abc-1", "verify_chunk")) == "abc-1"
    req = httpx.Request("DELETE", "http://t/prefix/api/v1/sessions/xyz")
    assert session_of(httpx.HTTPStatusError("404", request=req,
                                            response=httpx.Response(404, request=req))) == "xyz"
    req = httpx.Request("GET", "http://t/api/v1/sessions")  # the list: no session named
    assert session_of(httpx.HTTPStatusError("404", request=req,
                                            response=httpx.Response(404, request=req))) is None
    # the client's own big-step URL (fifth round, MCP6-4): its route name reads as an id, harmless
    req = httpx.Request("POST", "http://t/api/v1/sessions/bigstep")
    assert session_of(httpx.HTTPStatusError("404", request=req,
                                            response=httpx.Response(404, request=req))) == "bigstep"
    assert session_of(RuntimeError("no request")) is None


def test_c2_the_lsp_drops_only_the_binding_whose_call_answered(tmp_path):
    """The LSP's drop is per binding object (``pool.lose(binding)``): a late answer for an old
    binding of a file never marks the file's new binding lost."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    from tests.test_isolation_round2_mcp import DocFake  # pylint: disable=import-outside-toplevel
    from tests.test_isolation_round_mcp import _clear, _thy  # pylint: disable=import-outside-toplevel
    pool, saved = lsp_server.pool, lsp_server.pool._client  # pylint: disable=protected-access
    pool._client = DocFake()  # pylint: disable=protected-access
    _clear(pool)
    try:
        f = _thy(tmp_path, "L")
        json.loads(asyncio.run(lsp_app.isabelle_open(file_path=f)))
        old = pool.peek_binding(f)
        pool.lose(old)  # the old session is gone: the next call opens a new binding
        json.loads(asyncio.run(lsp_app.isabelle_open(file_path=f)))
        new = pool.peek_binding(f)
        assert new is not old and new.session_id != old.session_id and not new.lost
        pool.lose(old)  # a late answer of the old session's call
        assert pool.peek_binding(f) is new and not new.lost
        assert new.session_id in {e.session_id for e in pool.registry.all()}
    finally:
        _clear(pool)
        pool._client = saved  # pylint: disable=protected-access
