"""Second fix round, A2 and A6 on the LSP MCP's side: the fill result passes the server's
``final_check`` through and says when the final check of ``patched_text`` did not confirm the
job's dependent proofs; the tool's docs say what the check holds (SORRY3-8), not more."""
from __future__ import annotations

from typing import Any, Dict


def _body(final_check: Dict[str, Any]) -> Dict[str, Any]:
    return {"status": "done", "n": 2, "done": 2, "filled": 1, "pass": 2, "stopping": False,
            "patched_text": "theory T imports Main begin lemma a: True by simp lemma b: True sorry end",
            "final_check": final_check, "eta_s": {"typical": 0.0, "worst": 0.0},
            "results": [
                {"index": 1, "line": 1, "outcome": "proved", "method": "by simp", "rests_on": [],
                 "depends_on": [], "confirmed": False, "reason": None},
                {"index": 3, "line": 2, "outcome": "rests_on_sorry", "method": None, "rests_on": [],
                 "depends_on": [1], "confirmed": False,
                 "reason": "the final check could not confirm it (the load timed out)"}]}


def test_the_result_carries_final_check_and_says_when_it_did_not_confirm():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    fc = {"status": "not_confirmed", "loads": 1, "reason": "the load timed out",
          "document_holds_patched_text": False, "note": None}
    out = fill_tools.shape(_body(fc), continuing=False)
    text = " ".join(out["advice"])
    assert out["final_check"] == fc
    assert out["results"][1]["confirmed"] is False
    assert "final check" in text and "the load timed out" in text and "[2]" in text, out["advice"]


def test_a_confirmed_final_check_adds_no_line():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    fc = {"status": "confirmed", "loads": 1, "reason": None, "document_holds_patched_text": True,
          "note": "the session's document holds patched_text"}
    out = fill_tools.shape(_body(fc), continuing=False)
    assert "final check" not in " ".join(out["advice"])


def test_the_docs_claim_no_more_than_the_check_holds():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    doc = fill_tools.isabelle_fill_sorries.__doc__ or ""
    assert "No sorry is proved from a lemma that still contains" not in doc  # SORRY3-8
    assert "final check" in doc and "confirmed" in doc
