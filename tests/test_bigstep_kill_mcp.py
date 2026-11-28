"""Both MCP servers word the server's 503 ``build_killed`` (a theory build killed by signal 9 whose
sender the server cannot tell, ``docs/MEMORY.md`` §7): the fields pass through, and the advice says
it of the build (no session, no session's prover), claims no memory, and leaves the retry to the
caller (``retry: unknown``)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from mcp_servers.common.memory_advice import ToolNames, translate_http_error
from mcp_servers.common.memory_facts import BUILD_KILLED_TEXT
from mcp_servers.common.registry import SessionRegistry
from mcp_servers.lsp.server import TOOLS as LSP_TOOLS
from mcp_servers.stepwise.config import TOOLS as STEPWISE_TOOLS
from tests.test_isolation_round2_bigstep import _BigStepManager, _post, api, fake_build  # noqa: F401

CLAIMS = ("ran out of memory", "OOM killer does", "The session's prover", "the session is as it was",
          "Nothing ran", "This call's prover")


def _killed_body(api: Any, fake_build: Any, tmp_path: Any) -> Any:  # noqa: F811
    """The server's own answer for a build killed while the OOM-kill count stayed."""
    fake_build["rc"] = 137
    mgr = _BigStepManager(tmp_path)
    mgr.verifier.oom_kills = iter([4, 4]).__next__
    r = _post(api(mgr))
    assert r.status_code == 503 and r.json()["error"] == "build_killed", r.json()
    return r


def _as_error(r: Any) -> httpx.HTTPStatusError:
    resp = httpx.Response(r.status_code, json=r.json(), headers=dict(r.headers),
                          request=httpx.Request("POST", "http://ips/api/v1/sessions/bigstep"))
    return httpx.HTTPStatusError("503", request=resp.request, response=resp)


@pytest.mark.parametrize("tools", [STEPWISE_TOOLS, LSP_TOOLS], ids=["stepwise", "lsp"])
def test_both_mcp_servers_advise_a_killed_build(api: Any, fake_build: Any, tmp_path: Any,  # noqa: F811
                                                tools: ToolNames) -> None:
    r = _killed_body(api, fake_build, tmp_path)
    out = translate_http_error(_as_error(r), SessionRegistry(), "owner", tools=tools)
    assert out["error"] == "build_killed", out
    assert (out["state"], out["retry"]) == ("unchanged", "unknown"), out
    assert (out["killed_by"], out["memory_cause"]) == ("signal_9", "unknown"), out
    assert out["detail"] == r.json()["detail"] and "retry_after_s" not in out, out
    advice = out["advice"]
    assert advice[0].startswith("The build was stopped and nothing was kept."), advice
    assert "cannot tell whether a retry helps" in advice[0], advice
    assert tools.memory_status in advice[0], advice  # its own tool, never a server path
    assert BUILD_KILLED_TEXT in advice, advice
    said = " ".join(advice)
    assert "who sent the signal" in said and "no verdict on the text" in said, said
    assert not [c for c in CLAIMS if c in said], said
    assert "/api/v1" not in said, said


def test_a_build_killed_while_the_count_rose_keeps_the_memory_advice(api: Any,  # noqa: F811
                                                                     fake_build: Any,
                                                                     tmp_path: Any) -> None:
    """The memory 503 of a build killed while the count rose is worded as before: the container's
    memory, no build_killed words."""
    fake_build["rc"] = 137
    mgr = _BigStepManager(tmp_path)
    mgr.verifier.oom_kills = iter([4, 5]).__next__
    r = _post(api(mgr))
    out = translate_http_error(_as_error(r), SessionRegistry(), "owner", tools=STEPWISE_TOOLS)
    assert out["error"] == "memory_pressure" and out["memory_scope"] == "container", out
    assert BUILD_KILLED_TEXT not in out["advice"], out
