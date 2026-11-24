"""C4 of the third fix round (``BUILDER_BRIEF_ROUND2_FIXES3.md`` Part C; re-audit MCP4-5,
MCP4-6): the LSP's fill and scratch wording, and the mutants the builder's tests missed.

- After a memory error's stop (the final check did not run) the advice gives no "call
  isabelle_fill_sorries again": whether a new job helps is unknown, the caller decides from the
  memory facts.
- A row the final check did not confirm gets no "prove or fix those lemmas" advice: the lemmas it
  rests on are the job's own proofs.
- A read refused during the final check says so (not "its split pass").
- A scratch call's ``discarded`` (or ``session_gone``) line names the scratch session, not "the
  next file-scoped call reopens it".
- Mutants: E1-m5b (a dropped scratch session recorded only when its close fails), A2-m3
  (``not_run`` not counted as unconfirmed), A2-m4 (unconfirmed lines also "prove by hand").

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
from test_isolation_round2_mcp import DocFake
from test_isolation_round_mcp import _clear, _thy

pytest.importorskip("mcp")
pytestmark = pytest.mark.usefixtures("c3_row_fields")  # the server's C3 row fields (tests/fixes5_row_fields.py)
WHY = "every session is suspended after a memory error (a step ran out of memory)"
# The fifth fix round's C3 row fields of a row that was tried, nothing cut, not refused
TRIED = {"tried": True, "cut_by": None, "final_check_refused": False}
CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_stdio_child_lsp_slow.py")
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _memory_stop_body() -> Dict[str, Any]:
    """A job a memory error stopped; its final check did not run (fill_final.skip)."""
    return {"status": "error", "stopping": False, "n": 3, "done": 3, "filled": 1, "pass": 1,
            "error": "stopped by a memory error (a step ran out of memory)",
            "stopped_by": "memory_error",  # the server's fields (fourth round C1): no phrase read
            "final_check": {"status": "not_run", "cause": "memory_error", "loads": 0, "reason": WHY,
                            "document_holds_patched_text": False, "note": None},
            "patched_text": "...", "eta_s": {"typical": 0, "worst": 0},
            "results": [dict(r, **c3) for r, c3 in zip([
                {"index": 1, "line": 3, "outcome": "proved", "method": "by simp",
                 "confirmed": False, "rests_on": [], "depends_on": []},
                {"index": 2, "line": 5, "outcome": "rests_on_sorry", "method": "by (metis a)",
                 "confirmed": False, "rests_on": ["T.a"], "depends_on": [1],
                 "reason": "its proof (by (metis a)) rests on this job's own proofs, which the "
                           "final check could not confirm (it did not run: " + WHY + "); it is not used"},
                {"index": 3, "line": 7, "outcome": "skipped", "method": None,
                 "reason": "not tried: the job stopped (a memory error)"}], [TRIED, TRIED, {  # C3
                     "tried": False, "cut_by": "memory_error", "final_check_refused": False}])]}


def _rows_body(status: str, reason: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"status": "done", "stopping": False, "n": len(rows), "done": len(rows),
            "filled": sum(1 for r in rows if r["outcome"] == "proved"), "pass": 2,
            "final_check": {"status": status, "loads": 1, "reason": reason,
                            "document_holds_patched_text": False, "note": None},
            "patched_text": "...", "eta_s": {"typical": 0, "worst": 0}, "results": rows}


# Row 5 has the server's shape of a row the check could not confirm: ``rests_on`` empty (cleared
# when its proof was used, ``fill_checks.mark_proved``), ``depends_on`` naming the job's proof. A
# row with both (``rests_on`` ["T.a"] and ``depends_on``) is one a check REFUSED
# (``fill_final.drop``), which keeps its lemma advice (fourth round C3, re-audit MCP5-3).
UNCONF_ROWS = [
    {"index": 1, "line": 3, "outcome": "proved", "method": "by simp", "confirmed": True,
     "rests_on": [], "depends_on": [], **TRIED},
    {"index": 2, "line": 5, "outcome": "rests_on_sorry", "method": None, "confirmed": False,
     "rests_on": [], "depends_on": [1], **TRIED,
     "reason": "its proof rests on this job's own proofs, which the final check could not confirm"},
    {"index": 3, "line": 7, "outcome": "none", "method": None, "rests_on": [], "depends_on": [],
     **TRIED}]


# ------------------------------------------------------------------- MCP4-5: the fill advice
def test_c4_a_memory_stop_s_unconfirmed_rows_get_no_call_again():
    """Reviewer's test, inverted: one line, no "call isabelle_fill_sorries again"; it says that
    whether a new job helps is unknown and names the memory status tool."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_memory_stop_body(), continuing=False)
    text = " ".join(out["advice"])
    print("C4 memory stop:", out["advice"])
    assert "call isabelle_fill_sorries again: the proofs they rested on" not in text
    assert "[5]" in text and "final check" in text and "isabelle_memory_status()" in text
    assert "unknown" in text
    assert not any("prove by hand" in a and "5" in a for a in out["advice"])


@pytest.mark.parametrize("status", ["not_run", "not_confirmed"])
def test_c4_no_lemma_advice_for_lemmas_the_job_proved(status):
    """A row the final check did not confirm rests on the job's own proofs (its ``rests_on``
    names the job's targets): no "prove or fix those lemmas first"."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_rows_body(status, "the load timed out", UNCONF_ROWS), continuing=False)
    text = " ".join(out["advice"])
    print("C4 lemma advice:", out["advice"])
    assert "still contain(s) sorry" not in text and "T.a" not in text
    assert "[5]" in text and "final check" in text


def test_c4_a_row_the_check_dropped_keeps_its_lemma_advice():
    """``dropped``: the check found a sorry the row rests on; the lemma advice stays."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    rows = [dict(UNCONF_ROWS[0]), {**UNCONF_ROWS[1], "rests_on": ["T.b"],
                                   "reason": "the final check of patched_text refused its proof",
                                   "final_check_refused": True}]
    out = fill_tools.shape(_rows_body("dropped", None, rows), continuing=False)
    assert "T.b" in " ".join(out["advice"])


def test_c4_not_run_rows_are_not_prove_by_hand():
    """Kills A2-m3 (``not_run`` not counted as unconfirmed): a job whose final check did not
    run (a release, an end without the check) lists its unconfirmed rows on the final-check line,
    never as "prove by hand"."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    body = _rows_body("not_run", "the session's lease ended with the job", UNCONF_ROWS)
    out = fill_tools.shape(body, continuing=False)
    print("C4 not_run:", out["advice"])
    by_hand = [a for a in out["advice"] if "prove by hand" in a]
    assert by_hand == ["Still `sorry` (prove by hand): line(s) [7]."]
    assert any("final check" in a and "[5]" in a for a in out["advice"])


def test_c4_unconfirmed_lines_are_not_also_prove_by_hand():
    """Kills A2-m4 (unconfirmed lines also listed "prove by hand")."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_rows_body("not_confirmed", "the load timed out", UNCONF_ROWS),
                           continuing=False)
    by_hand = [a for a in out["advice"] if "prove by hand" in a]
    assert by_hand == ["Still `sorry` (prove by hand): line(s) [7]."], out["advice"]


# ------------------------------------------------------- MCP4-5: the read during the final check
def test_c4_a_read_refused_during_the_final_check_names_it():
    """Reviewer's test, inverted: the status says ``pass`` 2 and ``final_check.status:
    running``: the refusal names the final check, not the split pass."""
    from mcp_servers.lsp.pool import _not_pass_one, fill_owns_document  # pylint: disable=import-outside-toplevel
    body = {"status": "running", "pass": 2, "stopping": False, "done": 3, "n": 3,
            "final_check": {"status": "running", "loads": 0}}
    out = fill_owns_document(body, _not_pass_one(body))
    print("C4 refusal:", out["detail"])
    assert "final check" in out["detail"] and "split pass" not in out["detail"]
    split = {"status": "running", "pass": 2, "stopping": False, "done": 1, "n": 3,
             "final_check": None}
    assert "split pass" in fill_owns_document(split, _not_pass_one(split))["detail"]


def test_c4_the_fill_docstring_names_the_final_check_for_pass_2():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    doc = " ".join((fill_tools.isabelle_fill_sorries.__doc__ or "").split())
    assert "in the split pass or the final check (`pass` 2)" in doc


# -------------------------------------------------------------- MCP4-5: the scratch wording
def _http(status: int, body: Dict[str, Any]) -> httpx.HTTPStatusError:
    req = httpx.Request("PUT", "http://t/api/v1/sessions/x/document")
    return httpx.HTTPStatusError(str(status), request=req,
                                 response=httpx.Response(status, json=body, request=req))


DIED_503 = {"error": "memory_pressure", "detail": "Run out of store", "state": "discarded",
            "retry": "unknown", "memory_state": "critical", "memory_scope": "prover_cap",
            "evictable": [], "leased": []}
GONE_404 = {"error": "session_gone", "detail": "evicted", "state": "discarded",
            "retry": "new_session"}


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


@pytest.mark.parametrize("answer", [_http(503, DIED_503), _http(404, GONE_404)],
                         ids=["memory_discarded", "session_gone"])
def test_c4_a_scratch_call_s_lost_session_names_the_scratch_session(tmp_path, lsp_with, answer):
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    lsp_with(_ScratchFails(answer))
    f = _thy(tmp_path, "S", "lemma a: True\n")
    asyncio.run(lsp_app.isabelle_open(file_path=f))
    code = json.loads(asyncio.run(lsp_app.isabelle_run_code(chunk="lemma x: True by simp")))
    (cand,) = json.loads(asyncio.run(lsp_app.isabelle_multi_attempt(
        file_path=f, line=3, candidates=["  by simp"])))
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
    env = {k: v for k, v in os.environ.items()
           if k not in ("ISABELLE_MCP_TRANSPORT", "ISABELLE_MCP_LSP_TRANSPORT")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    params = StdioServerParameters(command=sys.executable, env=env,
                                   args=[CHILD, str(log), str(load_s), "0"])
    with open(err, "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                call = asyncio.ensure_future(session.call_tool(
                    "isabelle_run_code", {"chunk": "lemma x: True by simp"}))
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
