"""The caller-reporting audit's round C4 (AUDIT.md G42-G47): what agents (the MCP servers) and
harnesses (the Python client) see of a server failure. The server's word, why, state and
retry pass through with advice (G42); only a lost session rebinds (M9); the file-sync MCP keeps
the load's own verdict and caches only text the document holds (G43); the client raises a typed
error with the fields (G47)."""

from __future__ import annotations

from typing import Any, Dict

import httpx
import pytest

from client._base import ServerError, raise_for_answer
from mcp_servers.common.client import is_not_found
from mcp_servers.common.memory_advice import ToolNames, translate_http_error
from mcp_servers.common.registry import SessionRegistry

TOOLS = ToolNames(
    release_idle="release_idle()",
    close="close()",
    list_sessions="list()",
    memory_status="memory()",
    reopen="call any file tool to reopen it",
)


def _error(
    status: int, body: Dict[str, Any], headers: Dict[str, str] | None = None
) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://server/api/v1/sessions/abc/commands")
    resp = httpx.Response(status, json=body, headers=headers or {}, request=req)
    return httpx.HTTPStatusError("boom", request=req, response=resp)


@pytest.mark.parametrize(
    "body, advice",
    [
        (
            {
                "error": "imports_not_covered",
                "detail": "not covered",
                "state": "unchanged",
                "retry": "new_session",
                "uncovered": ["HOL-Library.Multiset"],
            },
            "session is gone",
        ),
        (
            {
                "error": "sledgehammer_slots_busy",
                "detail": "slots",
                "state": "unchanged",
                "retry": "after_seconds",
                "retry_after_s": 5,
            },
            "after 5 s",
        ),
        (
            {
                "error": "strict_refused",
                "detail": "IPS strict check",
                "state": "rolled_back",
                "retry": "change_input",
                "findings": ["line 1: `eval`"],
            },
            "change it",
        ),
    ],
)
def test_g42_the_server_s_contract_reaches_the_agent(body: Dict[str, Any], advice: str) -> None:
    status = 422 if body["error"] == "strict_refused" else 409
    out = translate_http_error(_error(status, body), SessionRegistry(), None, tools=TOOLS)
    for k in ("error", "state", "retry"):
        assert out[k] == body[k], out
    assert advice in out["advice"][0] and "http://" not in str(out), out  # no URL leaks (M3)
    if "findings" in body:
        assert out["findings"] == body["findings"]


def test_m9_only_a_lost_session_counts_as_not_found() -> None:
    assert is_not_found(_error(404, {"error": "session_gone"}))
    assert is_not_found(_error(404, {"detail": "an older server"}))  # no word: as before
    for word in ("no_report", "no_fill_job", "heap_not_found", "not_found"):
        assert not is_not_found(_error(404, {"error": word})), word


def test_g47_the_client_raises_a_typed_error_with_the_fields() -> None:
    req = httpx.Request("POST", "http://server/x")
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
    with pytest.raises(ServerError) as exc:
        raise_for_answer(resp)
    e = exc.value
    assert isinstance(e, httpx.HTTPStatusError)  # old handlers still catch it
    assert (e.error, e.state, e.retry, e.retry_after_s) == (
        "session_busy",
        "unchanged",
        "after_seconds",
        5.0,
    )
    raise_for_answer(httpx.Response(200, json={}, request=req))  # success: nothing raised


def test_g43_the_lsp_caches_only_text_the_document_holds() -> None:
    from mcp_servers.lsp import pool as lp  # pylint: disable=import-outside-toplevel

    src = open(lp.__file__, encoding="utf-8").read()  # the rule, as written
    assert 'binding.cached_text = text if result.get("state") in (None, "kept") else None' in src
    assert "binding.last_load = dict(result)" in src  # every field of the load's answer
