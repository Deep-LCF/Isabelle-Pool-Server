"""Fixes after the re-audit of round 2 and the decisions round, MCP side (reviewer brief
2026-11-21, BUILDER_BRIEF_ROUND2_FIXES; evidence in the review's MCP.md), with fakes only (no
server, no live call). The reviewer's scratch tests asserted the wrong behaviour; these assert
the right one.

- A8 (MCP2-2): a load that failed without leaving the document as it was (a memory error
  resets it: 503 ``memory_pressure``, ``state: reset``) makes the LSP forget its cached text for
  the file, so the next sync loads the file again.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from test_isolation_round2_mcp import DocFake
from test_isolation_round_mcp import _clear, _thy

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
OOM_RESET = {"error": "memory_pressure", "state": "reset", "retry": "unknown",
             "detail": "a document load ran out of memory: Out of memory; the document was "
                       "reset: it is empty now",
             "memory_state": "warning", "memory": {}}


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
            state = (exc.response.json().get("state")
                     if isinstance(exc, httpx.HTTPStatusError) else None)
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
    print("A8 reset: first", first.get("error"), first.get("state"), "| loads after the revert",
          loads, "| shown", repr(shown), "| server", repr(server_doc))
    assert first["error"] == "memory_pressure" and first["state"] == "reset"
    assert loads == 1 and shown == t1 and server_doc == t1


@pytest.mark.parametrize("failure", [
    lambda: _err(503, {**OOM_RESET, "state": "rolled_back"}),
    lambda: _err(504, {"error": "backend_timeout", "detail": "the wait expired",
                       "state": "unknown", "retry": "check_state"}),
    lambda: _err(502, {"detail": "a proxy page, no contract fields"}),
    lambda: httpx.ReadTimeout("the client's read timed out"),
], ids=["rolled_back", "unknown", "no_state", "transport_error"])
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
    fake = _FailingLoadFake(lambda: _err(503, {**OOM_RESET, "state": "unchanged",
                                                "detail": "admitted nothing"}))
    pool._client = fake  # pylint: disable=protected-access
    first, loads, shown, server_doc, t1 = _revert_after_failed_load(tmp_path, pool, fake)
    assert first["state"] == "unchanged"
    assert loads == 0 and shown == t1 and server_doc == t1
