"""C4 of the third fix round (``BUILDER_BRIEF_ROUND2_FIXES3.md`` Part C; re-audit MCP4-5,
MCP4-6): the LSP's fill and scratch wording, and the mutants the builder's tests missed.

- A read refused during the final check says so (not "its split pass").
- A scratch call's ``discarded`` (or ``session_gone``) line names the scratch session, not "the
  next file-scoped call reopens it".
- Mutant E1-m5b (a dropped scratch session recorded only when its close fails).

Its tests of the rows the final check did not confirm (their advice after a memory stop, no lemma
advice for the job's own proofs, mutants A2-m3 and A2-m4) went with that rule in the replacement
round: no row waits on another row; ``tests/test_round2_fixes6_mcp_a5.py`` states the lemma
verdicts and the not-checked line that replace them.

The reviewer's scratch test ``r4audit_MCP/tests/test_r4_final_advice.py``, inverted, and
``test_r4_stdio_scratch_inflight.py``'s first test (child ``mcp_stdio_child_lsp_slow.py``).
Fakes only: no server."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any, Dict, List

import httpx
import pytest

from tests.mcp.common.test_connections import DocFake
from tests.mcp.lsp.test_lsp_connections import _clear, _thy

pytest.importorskip("mcp")
CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_stdio_child_lsp_slow.py")
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


# ------------------------------------------------------- MCP4-5: the read during the final check
def test_c4_a_read_refused_during_the_final_check_names_it():
    """Reviewer's test, inverted: the status says ``pass`` 2 and ``final_check.status:
    running``: the refusal names the final check, not the split pass."""
    from mcp_servers.lsp.pool import _not_pass_one, fill_owns_document  # pylint: disable=import-outside-toplevel

    body = {
        "status": "running",
        "pass": 2,
        "stopping": False,
        "done": 3,
        "n": 3,
        "final_check": {"status": "running", "loads": 0},
    }
    out = fill_owns_document(body, _not_pass_one(body))
    print("C4 refusal:", out["detail"])
    assert "final check" in out["detail"] and "split pass" not in out["detail"]
    split = {
        "status": "running",
        "pass": 2,
        "stopping": False,
        "done": 1,
        "n": 3,
        "final_check": None,
    }
    assert "split pass" in fill_owns_document(split, _not_pass_one(split))["detail"]


def test_c4_the_fill_docstring_names_the_final_check_for_pass_2():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    doc = " ".join((fill_tools.isabelle_fill_sorries.__doc__ or "").split())
    assert "in the split pass or the final check (`pass` 2)" in doc


# -------------------------------------------------------------- MCP4-5: the scratch wording
def _http(status: int, body: Dict[str, Any]) -> httpx.HTTPStatusError:
    req = httpx.Request("PUT", "http://t/api/v1/sessions/x/document")
    return httpx.HTTPStatusError(
        str(status), request=req, response=httpx.Response(status, json=body, request=req)
    )


DIED_503 = {
    "error": "memory_pressure",
    "detail": "Run out of store",
    "state": "discarded",
    "retry": "unknown",
    "memory_state": "critical",
    "memory_scope": "prover_cap",
    "evictable": [],
    "leased": [],
}
GONE_404 = {
    "error": "session_gone",
    "detail": "evicted",
    "state": "discarded",
    "retry": "new_session",
}


class _ScratchFails(DocFake):
    def __init__(self, answer: httpx.HTTPStatusError):
        super().__init__()
        self.answer = answer

    async def load_document(self, session_id, text, **kw):
        if session_id != "s1":  # the file's own session (s1) loads; scratch ones fail
            raise self.answer
        return await super().load_document(session_id, text, **kw)


@pytest.fixture(name="lsp_with")
def _lsp_with():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, saved = lsp_server.pool, lsp_server.pool._client  # pylint: disable=protected-access

    def use(fake):
        pool._client = fake  # pylint: disable=protected-access
        _clear(pool)
        return pool

    yield use
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def _scratch_words(advice: List[str]) -> None:
    text = " ".join(advice)
    assert "file-scoped" not in text, advice
    assert "scratch session" in text, advice


@pytest.mark.parametrize(
    "answer", [_http(503, DIED_503), _http(404, GONE_404)], ids=["memory_discarded", "session_gone"]
)
def test_c4_a_scratch_call_s_lost_session_names_the_scratch_session(tmp_path, lsp_with, answer):
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    lsp_with(_ScratchFails(answer))
    f = _thy(tmp_path, "S", "lemma a: True\n")
    asyncio.run(lsp_app.isabelle_open(file_path=f))
    code = json.loads(asyncio.run(lsp_app.isabelle_run_code(chunk="lemma x: True by simp")))
    (cand,) = json.loads(
        asyncio.run(lsp_app.isabelle_multi_attempt(file_path=f, line=3, candidates=["  by simp"]))
    )
    print("C4 scratch:", code.get("advice"), "|", cand.get("advice"))
    assert code.get("state") == "discarded" and cand.get("state") == "discarded"
    _scratch_words(code["advice"])
    _scratch_words(cand["advice"])


# ------------------------------------------------------------- MCP4-6: mutant E1-m5b (stdio)
def _rows(path) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line)["what"] for line in fh if line.strip()]


async def _run_code_then_end(tmp_path, load_s: float, end_after_s: float):
    from mcp import ClientSession  # pylint: disable=import-outside-toplevel
    from mcp.client.stdio import (  # pylint: disable=import-outside-toplevel
        StdioServerParameters,
        stdio_client,
    )

    log, err = tmp_path / "child.log", tmp_path / "child.err"
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("ISABELLE_MCP_TRANSPORT", "ISABELLE_MCP_LSP_TRANSPORT")
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    params = StdioServerParameters(
        command=sys.executable, env=env, args=[CHILD, str(log), str(load_s), "0"]
    )
    with open(err, "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                call = asyncio.ensure_future(
                    session.call_tool("isabelle_run_code", {"chunk": "lemma x: True by simp"})
                )
                await asyncio.sleep(end_after_s)
                call.cancel()
                try:
                    await call
                except BaseException:  # pylint: disable=broad-exception-caught
                    pass
    await asyncio.sleep(0.5)
    return _rows(log), err.read_text(encoding="utf-8")


@needs_posix
def test_c4_a_scratch_load_in_flight_at_the_stdio_end_is_closed(tmp_path):
    """Kills E1-m5b: the scratch load still runs when stdin closes; the run_code call is cut,
    its drop is cut before its close, and the process's end closes the session (the drop is
    recorded before its first await)."""
    rows, err = asyncio.run(_run_code_then_end(tmp_path, load_s=3.0, end_after_s=1.0))
    print("C4 scratch load at end:", rows)
    assert "create s1" in rows and "load s1 start" in rows
    assert "close s1" in rows, err[-1500:]
    assert rows.index("close s1") < rows.index("child exit")
