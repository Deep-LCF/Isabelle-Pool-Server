"""Fifth fix round, the C2 join (FILLEND6-1): the LSP reads the 404 record the server's own DELETE
route answers when the job's session dies of memory under the DELETE (the FILL helper's route
scenario), not a record set by hand. The record says ``stopped_by: cancel`` and
``final_check.cause: memory_error``; the LSP's cancel and status tools show it, drop the session and
advise no new job (whether one helps is unknown)."""
from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice  # noqa: E402
from tests.test_round2_fixes5_c2 import _delete_route  # noqa: E402
from tests.test_round2_fixes5_mcp_c2 import AGAIN, CALL_AGAIN, _lsp, _through  # noqa: E402,F401  (fixture lsp)


@pytest.mark.parametrize("tool", ["isabelle_fill_cancel", "isabelle_fill_status"])
def test_join_the_lsp_reads_the_real_delete_404_after_a_memory_death(monkeypatch: Any, lsp: Any,
                                                                     tmp_path: Any, tool: str) -> None:
    _sess, deleted, _other = _delete_route(monkeypatch)
    assert deleted.status_code == 404, deleted.text
    record = deleted.json()["fill_job"]
    out = _through(lsp, tmp_path, tool, record)
    text = " ".join(out["advice"]).replace("whether and when to call", "")
    assert out["error"] == "session_gone" and out["_lost"] is True
    assert out["stopped_by"] == "cancel" and out["final_check"]["cause"] == "memory_error"
    assert AGAIN not in text and CALL_AGAIN not in text
    assert "unknown" in text and "isabelle_memory_status()" in text
    assert fill_advice.memory_stop(out)


def test_join_an_interactive_may_rest_on_as_the_server_parses_it_stays_offered_and_is_named() -> None:
    """A2: REPL.ML's ``may_rest_on=`` line, parsed by the server (``success_checker``), read by the
    MCP's sledgehammer answer: the method stays offered and the fact is named as unknown."""
    from mcp_servers.common import proof_search  # pylint: disable=import-outside-toplevel
    from server.app.services import success_checker  # pylint: disable=import-outside-toplevel
    may = success_checker.sledgehammer_may_rest_on(
        ["Try this: by simp (1 ms)", "may_rest_on=hk\tthe obtain of hk\tby simp"])
    assert may and may[0]["method"] == "by simp" and may[0]["names"] == ["hk"]
    out = proof_search.sledgehammer_answer({"success": True, "suggestions": ["by simp"],
                                            "rests_on_sorry": [], "may_rest_on": may})
    assert out["suggestions"] == ["by simp"]
    assert any("hk" in a and "may_rest_on" in a for a in out["advice"])


def test_join_a_fill_row_s_may_rest_on_from_the_final_check_is_named_by_the_lsp() -> None:
    """A2: the fill row's ``may_rest_on`` the final check re-read (the server's own body) gets the
    LSP's unknown-dependency line, and the row counts as proved."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    from tests import test_isolation_round as tir  # pylint: disable=import-outside-toplevel
    from tests.test_fill_sorry_fix2 import _ans, _chain, _run_job  # pylint: disable=import-outside-toplevel
    hk = {"name": "hk", "key": "hk", "via": "the obtain of hk"}
    sess = _chain({(2, "using a by simp"): dict(_ans(), may_rest_on=[hk]), (5, "using b by simp"): _ans()})
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    advice = " ".join(fill_tools.shape(body, continuing=False)["advice"])
    assert "hk" in advice and "may_rest_on" in advice
