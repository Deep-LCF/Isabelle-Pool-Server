"""C2 of the fifth fix round, the LSP side (``BUILDER_BRIEF_ROUND2_FIXES5.md`` Part C; owner Q5,
re-audit FILLEND6-1).

The server side (another helper's): the job's own memory error sets ``final_check.cause:
memory_error`` whatever ``stopped_by`` says (``stopped_by`` stays ``cancel`` after a DELETE), and
a DELETE whose session was discarded during it answers 404 ``session_gone`` whose body carries
``fill_job``, the job's record.

The LSP's cancel tool (and its status tool) read that record: the result is the job's last state,
and after ``memory_error`` the advice suggests no new job: whether one helps is unknown (owner
M3). Before, the 404's own line said "isabelle_fill_sorries(file_path) opens the file on a new
session, if you call it again for the rest" whatever the record said.

The reviewer's scratch tests ``r6audit_FILLEND/test_r6_fillend.py::test_t1_…`` and
``::test_t1b_…`` printed this advice on the record (the server half is the FILL helper's); here
the record is built as the contract says (the replacement round's §2, §3), with the fields of a
DELETE followed by the memory death. Fakes only: no server."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

import httpx
import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402  (after the mcp check)

AGAIN = "if you call it again for the rest"
CALL_AGAIN = "call isabelle_fill_sorries again"
RECORD_ERROR = ("the job stopped: its prover process died (error_kind prover_died), so the server "
                "discarded it; the job's prover ran out of memory and died (Run out of store - "
                "interrupting threads)")


def _record(stopped_by: str, cause: str, error: str = RECORD_ERROR) -> Dict[str, Any]:
    """The 404 ``fill_job`` record of a job whose session was discarded, as the replacement
    round's contract states it (§2, §3): a proved row no final load confirmed (``confirmed:
    null``), a row never tried, ``lemmas: null``, and the end's fields. (It was built from a
    running body with an ``awaiting_check`` row, an outcome the contract removed; the real
    DELETE route's record is read in ``tests/test_round2_fixes5_join_mcp.py``.)"""
    rows = [{"index": 3, "line": 2, "outcome": "proved", "method": "by simp", "reason": None,
             "rests_on": [], "tried": True, "cut_by": None, "confirmed": None},
            {"index": 5, "line": 4, "outcome": "skipped", "method": None,
             "reason": f"not tried: {error}", "rests_on": [], "tried": False,
             "cut_by": stopped_by, "confirmed": None}]
    return {"status": "error", "n": 2, "done": 2, "filled": 1, "results": rows, "lemmas": None,
            "patched_text": "theory T imports Main begin end", "error": error,
            "stopped_by": stopped_by, "stopping": False,
            "final_check": {"status": "not_run", "loads": 0, "reason": error, "cause": cause,
                            "document_holds_patched_text": False, "note": None}}


def _gone(record: Dict[str, Any], method: str) -> httpx.HTTPStatusError:
    req = httpx.Request(method, "http://t/api/v1/sessions/s1/fill_sorries")
    resp = httpx.Response(404, json={"error": "session_gone", "state": "discarded",
                                     "retry": "new_session", "fill_job": record,
                                     "detail": "session s1 ended 0 s ago: its prover died"},
                          request=req)
    return httpx.HTTPStatusError("404", request=req, response=resp)


@pytest.fixture(name="lsp")
def _lsp():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    from tests.test_isolation_round_mcp import LspFake, _clear  # pylint: disable=import-outside-toplevel
    pool, fake = lsp_server.pool, LspFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def _through(lsp, tmp_path, tool: str, record: Dict[str, Any]) -> Dict[str, Any]:
    """Open the file, start a job, then let ``tool`` meet the 404 with ``record``."""
    from tests.test_isolation_round_mcp import _thy  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, fake = lsp
    f = _thy(tmp_path, "CG")
    json.loads(asyncio.run(lsp_app.isabelle_open(file_path=f)))
    json.loads(asyncio.run(fill_tools.isabelle_fill_sorries(file_path=f, patience_s=0.0)))

    async def gone(sid, lease_id=None):
        raise _gone(record, "DELETE" if tool == "isabelle_fill_cancel" else "GET")

    fake.fill_cancel = gone
    fake.fill_status = gone
    out = json.loads(asyncio.run(getattr(fill_tools, tool)(file_path=f)))
    out["_lost"] = pool.peek_binding(f).lost
    return out


@pytest.mark.parametrize("tool", ["isabelle_fill_cancel", "isabelle_fill_status"])
def test_c2_a_delete_then_a_memory_death_advises_no_new_job(lsp, tmp_path, tool):
    """FILLEND6-1: the record says ``stopped_by: cancel`` and ``final_check.cause:
    memory_error``. The tool shows the record, drops the session, and its advice suggests no new
    job (no "call again", no "if you call it again"): whether one helps is unknown."""
    out = _through(lsp, tmp_path, tool, _record("cancel", "memory_error"))
    text = " ".join(out["advice"]).replace("whether and when to call", "")  # a choice left open
    print("C2", tool, out["advice"])
    assert out["error"] == "session_gone" and out["_lost"] is True
    assert out["stopped_by"] == "cancel" and out["final_check"]["cause"] == "memory_error"
    assert AGAIN not in text and CALL_AGAIN not in text
    assert "unknown" in text and "isabelle_memory_status()" in text
    assert fill_advice.memory_stop(out)


def test_c2_a_memory_cut_row_alone_also_says_unknown(lsp, tmp_path):
    """A record whose only memory word is a row's ``cut_by`` (C3): no new job advised either."""
    record = _record("cancel", "session_lost", "the job stopped: its session was lost")
    record["results"][-1].update(outcome="skipped", method=None, confirmed=None,
                                 reason="not tried", tried=False, cut_by="memory_error")
    text = " ".join(_through(lsp, tmp_path, "isabelle_fill_cancel", record)["advice"])
    assert AGAIN not in text and "unknown" in text
    assert CALL_AGAIN not in text.replace("whether and when to call", "")


def test_c2_control_a_lost_session_without_a_memory_error_offers_a_new_session(lsp, tmp_path):
    """No memory word in the record: the lost-session line still says that a new
    isabelle_fill_sorries opens the file on a new session."""
    out = _through(lsp, tmp_path, "isabelle_fill_cancel",
                   _record("session_lost", "session_lost", "the job stopped: its prover died"))
    text = " ".join(out["advice"])
    assert out["error"] == "session_gone" and out["_lost"] is True
    assert AGAIN in text and "memory" not in text
