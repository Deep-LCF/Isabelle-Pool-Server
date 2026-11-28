"""The replacement round's joins of the MCP side (A5) with the server's own answers (A2, A3, A4),
on real bodies: the LSP's lemma advice on a body the server's fill job built (its final load's
records from ``fact_records``), and the interactive ``rests_on_sorry`` as the server parses
the ML side's line (IPS_Sorry_Check.checked_outcome_lines), read by the MCP's Sledgehammer answer."""
from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("mcp")

from mcp_servers.common import proof_search  # noqa: E402
from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402
from server.app.automation import sledgehammer_results  # noqa: E402
from tests.sorry_check.test_fill_lemmas import FINAL, TWO, TWO_CMDS, Sess, clean, hammer, run_job  # noqa: E402


def test_join_the_lsp_words_the_lemma_verdicts_of_a_body_the_server_built() -> None:
    class _Sess(Sess):  # type: ignore[misc,valid-type]
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def fact_records(self, budget_s: float) -> Any:
            return {"ok": True, "complete": True, "facts": [
                {"fact": "T.a", "name": "a", "index": 0, "oracles": [], "rests_on": [], "error": None},
                {"fact": "T.b", "name": "b", "index": 2, "oracles": ["skip_proof"], "rests_on": ["b"],
                 "error": None}]}

    body = run_job(_Sess({(0, "by simp"): clean()}, [FINAL], hammer=hammer({0: "by simp"})),
                   TWO, TWO_CMDS).to_dict()
    advice = fill_tools.shape(body, continuing=False)["advice"]
    resting = [a for a in advice if a.startswith(fill_advice.LEMMAS_RESTING.split("{")[0])]
    proved = [a for a in advice if a.startswith(fill_advice.LEMMAS_PROVED.split("{")[0])]
    assert resting and "`b`" in resting[0] and "line(s) [2]" in resting[0], advice
    assert proved and "a" in proved[0], advice


def test_join_an_interactive_proof_resting_on_sorry_is_not_offered_by_the_mcp() -> None:
    lines = ["Try this: by (simp add: bad) (1 ms)", "Try this: by auto (2 ms)",
             "rests_on_sorry=bad\tby (simp add: bad)"]
    resting = sledgehammer_results.sledgehammer_resting(lines)
    assert resting == [{"method": "by (simp add: bad)", "lemmas": ["bad"], "reason": None}]
    out = proof_search.sledgehammer_answer({"success": True, "suggestions": ["by (simp add: bad)", "by auto"],
                                            "rests_on_sorry": resting})
    assert out["suggestions"] == ["by auto"]
    assert proof_search.RESTING_ADVICE in out["advice"] and out["rests_on_sorry"][0]["lemmas"] == ["bad"]
    assert "may_rest_on" not in str(out)
