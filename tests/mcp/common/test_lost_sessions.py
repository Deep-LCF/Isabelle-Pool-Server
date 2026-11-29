"""C1 of the third fix round (``BUILDER_BRIEF_ROUND2_FIXES3.md`` Part C; re-audit MCP4-1): a
step, chunk, load or sledgehammer whose prover is found dead WITHOUT Poly/ML's out-of-store line
(a kernel OOM kill, any SIGKILL) answers **200** with ``state: discarded``, ``retry:
new_session``, ``error_kind: prover_died`` (``api/v1/outcomes.py``, ``routes/automation.py``).
Any answer whose ``state`` is ``discarded``, a 200 body as well as an HTTP error, is a lost
session: the LSP binding, the scratch pool and stepwise drop it, so the caller's next call
starts on a new session. A 404 ``session_gone`` from the fill status or the fill cancel drops
the binding too.

The reviewer's scratch test ``r4audit_MCP/tests/test_r4_discarded_200.py``, inverted, with the
sibling paths (a read that answers 200 discarded, stepwise's sledgehammer, the fill cancel).
Fakes only: no server."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from tests.mcp.common.test_connections import DocFake, _start_job, _StepwiseFake
from tests.mcp.common.test_stdio_end import _Ctx, _Sess
from tests.mcp.lsp.test_lsp_connections import _clear, _thy

pytest.importorskip("mcp")

PROVER_DIED_TEXT = (
    "prover process died (the session's ML process is gone — out of memory "
    "or killed); the session has been discarded, open a new one"
)
DIED_200 = {
    "success": False,
    "error": PROVER_DIED_TEXT,
    "error_kind": "prover_died",
    "state": "discarded",
    "retry": "new_session",
    "note": None,
    "report": {"success": False, "commands": []},
}
GONE = {
    "error": "session_gone",
    "detail": "its prover died",
    "state": "discarded",
    "retry": "new_session",
}


def _call(coro):
    return json.loads(asyncio.run(coro))


def _err(status, body, method="PUT"):
    req = httpx.Request(method, "http://t/api/v1/sessions/x/document")
    return httpx.HTTPStatusError(
        str(status), request=req, response=httpx.Response(status, json=body, request=req)
    )


class _Died200(DocFake):
    """The load of ``bad`` finds its prover dead: 200 discarded; later calls on it: 404."""

    def __init__(self):
        super().__init__()
        self.bad = None
        self.gone: set = set()

    async def load_document(self, session_id, text, **kw):
        if session_id in self.gone:
            raise _err(404, GONE)
        if self.bad is not None and text == self.bad:
            self.gone.add(session_id)
            return dict(DIED_200)
        return await super().load_document(session_id, text, **kw)

    async def get_source(self, sid, lease_id=None):
        if sid in self.gone:
            raise _err(404, GONE, "GET")
        return await super().get_source(sid, lease_id)

    async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
        """The prover is found dead during the sledgehammer: 200, outcome error, discarded."""
        self.gone.add(sid)
        return {
            "success": False,
            "outcome": "error",
            "suggestions": [],
            "error": PROVER_DIED_TEXT,
            "error_kind": "prover_died",
            "state": "discarded",
            "retry": "new_session",
        }


@pytest.fixture(name="doc")
def _doc():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, _Died200()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def test_c1_lsp_a_load_that_answers_200_discarded_drops_the_binding(tmp_path, doc):
    """Reviewer's test, inverted: the load answers 200 discarded; the binding drops the dead
    session at once, so the agent's isabelle_open (as the server's text says) opens the file on
    a new session, and the next read works there."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    f = _thy(tmp_path, "D200")
    _call(lsp_app.isabelle_open(file_path=f))
    first = pool.peek_binding(f).session_id
    with open(f, encoding="utf-8") as fh:
        t2 = fh.read().replace("sorry", "by auto")
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(t2)
    fake.bad = t2
    a1 = _call(lsp_app.isabelle_sync(file_path=f))
    fake.bad = None
    lost_after_1 = pool.peek_binding(f).lost
    a2 = _call(lsp_app.isabelle_open(file_path=f))
    a3 = _call(lsp_app.isabelle_source(file_path=f))
    print("C1 LSP:", a1, "| lost:", lost_after_1, "|", a2, "|", a3)
    assert a1.get("state") == "discarded" and a1.get("retry") == "new_session"
    assert "new session" in " ".join(a1.get("advice") or [])
    assert lost_after_1 is True  # dropped by the 200 answer itself
    assert first not in [e.session_id for e in pool.registry.all()]
    assert a2.get("error") is None and a2.get("opened")
    assert pool.peek_binding(f).session_id != first
    assert a3.get("error") is None and a3.get("document") == t2


def test_c1_lsp_a_read_that_answers_200_discarded_drops_the_binding(tmp_path, doc):
    """A read through ``pool.call`` (the sledgehammer) answers 200 discarded: the binding drops
    the session, and the next file call opens a new one (no ``session_gone`` first)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, _fake = doc
    f = _thy(tmp_path, "D200r")
    _call(lsp_app.isabelle_open(file_path=f))
    first = pool.peek_binding(f).session_id
    out = _call(lsp_app.isabelle_sledgehammer(file_path=f))
    lost = pool.peek_binding(f).lost
    nxt = _call(lsp_app.isabelle_source(file_path=f))
    print("C1 LSP read:", out, "| lost:", lost, "|", nxt)
    assert out.get("state") == "discarded" and lost is True
    assert nxt.get("error") is None and pool.peek_binding(f).session_id != first


def test_c1_a_scratch_session_whose_load_answered_200_discarded_is_not_handed_out_again(doc):
    """Reviewer's test, inverted: run_code's scratch load answers 200 discarded; the pool drops
    the dead session, the answer carries the contract's words and the scratch advice, and the
    next run_code takes a fresh session."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    chunk = "lemma x: True by simp"
    fake.bad = chunk
    first = _call(lsp_app.isabelle_run_code(chunk=chunk))
    fake.bad = None
    second = _call(lsp_app.isabelle_run_code(chunk=chunk))
    third = _call(lsp_app.isabelle_run_code(chunk=chunk))
    print("C1 scratch:", first, "|", second, "|", third, "| created", len(fake.created))
    assert first["success"] is False and first.get("state") == "discarded"
    assert first.get("retry") == "new_session" and first.get("error_kind") == "prover_died"
    advice = " ".join(first.get("advice") or [])
    assert "scratch" in advice and "file-scoped" not in advice
    assert second.get("error") is None and second.get("success") is True
    assert third.get("success") is True
    assert len(fake.created) == 2  # the dead one was never used again


def test_c1_a_multi_attempt_candidate_answered_200_discarded_is_dropped(tmp_path, doc):
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    f = _thy(tmp_path, "MA", "lemma a: True\n")
    _call(lsp_app.isabelle_open(file_path=f))
    with open(f, encoding="utf-8") as fh:
        text = fh.read()
    prefix = "\n".join(text.split("\n")[:2]) + "\n"  # the text before line 3
    fake.bad = prefix + "  by simp"
    (cand,) = _call(lsp_app.isabelle_multi_attempt(file_path=f, line=3, candidates=["  by simp"]))
    fake.bad = None
    (again,) = _call(lsp_app.isabelle_multi_attempt(file_path=f, line=3, candidates=["  by simp"]))
    print("C1 multi_attempt:", cand, "|", again)
    assert cand.get("state") == "discarded" and "scratch" in " ".join(cand.get("advice") or [])
    assert again.get("state") != "discarded" and again.get("error") is None


def test_c1_stepwise_drops_a_theory_whose_chunk_answered_200_discarded():
    """Reviewer's test, inverted: verify_chunk answers 200 discarded; the connection's theory is
    dropped at once, so the next call asks for enter_theory instead of answering
    session_gone."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    class _Fake(_StepwiseFake):
        def __init__(self):
            super().__init__()
            self.gone: set = set()
            self.chunks = 0

        async def verify_chunk(self, sid, text, timeout=None, lease_id=None):
            self.chunks += 1
            if sid in self.gone:
                raise _err(404, GONE, "POST")
            self.gone.add(sid)
            return {
                "success": False,
                "error": PROVER_DIED_TEXT,
                "error_kind": "prover_died",
                "state": "discarded",
                "retry": "new_session",
                "commands": [],
                "proof_open": False,
            }

    fake, saved = _Fake(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    try:
        assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        key = sw.pool.conn_key(ctx)
        out1 = asyncio.run(sw.verify_chunk(text="lemma x: True by auto", ctx=ctx))
        kept = key in sw.pool._current  # pylint: disable=protected-access
        with pytest.raises(RuntimeError, match="enter_theory"):
            asyncio.run(sw.verify_chunk(text="lemma y: True by auto", ctx=ctx))
        print("C1 stepwise:", out1.splitlines()[:3], "| kept:", kept)
        assert "state=discarded" in out1 and kept is False
        assert "enter_theory" in out1  # the MCP's own line: the next theory starts anew
        assert fake.chunks == 1 and sw.pool.registry.all() == []
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool.registry._memory_failures.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def test_c1_stepwise_drops_a_theory_whose_sledgehammer_answered_200_discarded():
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    class _Fake(_StepwiseFake):
        async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
            return {
                "success": False,
                "outcome": "error",
                "suggestions": [],
                "error": PROVER_DIED_TEXT,
                "error_kind": "prover_died",
                "state": "discarded",
                "retry": "new_session",
            }

    fake, saved = _Fake(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    try:
        asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        out = json.loads(asyncio.run(sw.sledgehammer(ctx=ctx)))
        print("C1 stepwise sledgehammer:", out)
        assert out.get("state") == "discarded"
        assert sw.pool.conn_key(ctx) not in sw.pool._current  # pylint: disable=protected-access
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def _gone_status(fake, sid):
    async def gone(s, lease_id=None):
        raise _err(
            404,
            {
                **GONE,
                "fill_job": {
                    "status": "error",
                    "n": 1,
                    "done": 0,
                    "filled": 0,
                    "results": [],
                    "patched_text": "",
                },
            },
            "GET",
        )

    fake.fill_status = gone
    fake.fill_cancel = gone
    fake.gone.add(sid)


@pytest.mark.parametrize("tool", ["isabelle_fill_status", "isabelle_fill_cancel"])
def test_c1_a_fill_answer_404_session_gone_drops_the_binding(tmp_path, doc, tool):
    """Reviewer's test, inverted: the fill status (or cancel) answers 404 session_gone; the
    binding drops the session, so the advised isabelle_fill_sorries starts on a new one."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    pool, fake = doc
    f = _thy(tmp_path, "FG")
    sid = _start_job(pool, fake, f)
    _gone_status(fake, sid)
    out = _call(getattr(fill_tools, tool)(file_path=f))
    lost = pool.peek_binding(f).lost
    del fake.fill_status, fake.fill_cancel  # the class's own again (a new session's job)
    again = _call(fill_tools.isabelle_fill_sorries(file_path=f, patience_s=0.0))
    print(
        "C1 fill gone:",
        tool,
        out.get("error"),
        "| lost:",
        lost,
        "|",
        again.get("error"),
        again.get("status"),
    )
    assert out.get("error") == "session_gone" and lost is True
    assert again.get("error") is None and again.get("status") == "running"
    assert pool.peek_binding(f).session_id != sid


def test_c1_a_fill_404_no_fill_job_keeps_the_binding(tmp_path, doc):
    """Only a lost session drops the binding: ``no_fill_job`` is no lost session."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    pool, _fake = doc
    f = _thy(tmp_path, "NJ")
    _call(lsp_app.isabelle_open(file_path=f))
    out = _call(fill_tools.isabelle_fill_status(file_path=f))
    assert out.get("error") == "no_fill_job" and pool.peek_binding(f).lost is False
