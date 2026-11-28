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
from tests.fill.test_fill_delete_memory_death import _delete_route  # noqa: E402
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
