"""Second fix round, A6 on the LSP MCP's side: the tool's docs say what the check holds
(SORRY3-8), not more. (Its A2 tests, the line for the job's dependent proofs the final check did
not confirm, went with that rule in the replacement round: no row waits on another row.)"""
from __future__ import annotations


def test_the_docs_claim_no_more_than_the_check_holds():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    doc = fill_tools.isabelle_fill_sorries.__doc__ or ""
    assert "No sorry is proved from a lemma that still contains" not in doc  # SORRY3-8
    assert "final check" in doc and "confirmed" in doc
