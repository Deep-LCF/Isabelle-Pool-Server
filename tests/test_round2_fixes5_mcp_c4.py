"""C4 of the fifth fix round, the MCP Lows (``BUILDER_BRIEF_ROUND2_FIXES5.md`` Part C; re-audit
MCP6-2, MCP6-4).

- MCP6-2: since the fourth round's A4 an ``assumptions`` entry of a ``rests_on_sorry`` row is
  also a case premise of a rule resting on sorry (a ``cases``/``induct`` rule, ``proof (rule
  r)``, ``f.induct`` after ``termination sorry``, ``subgoal premises``), as the server's error
  says ("an obtain or consider … sorry, or a rule that does"). The MCP's advice and both
  sledgehammer docstrings named only ``obtain``/``consider`` and told the agent to fix those
  steps; they now name every rule and its sorry lemma, from one text (``RULE_KINDS``).
- MCP6-4: docs and tests (below, each with its own test).

Fakes only: no server."""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import httpx
import pytest

pytest.importorskip("mcp")

from mcp_servers.common import proof_search  # noqa: E402  (after the mcp check)
from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SHAPES = ("`cases`/`induct` rule", "`proof (rule r)`", "`termination sorry`", "`subgoal premises`")


def _doc(module: str) -> str:
    app = importlib.import_module(module)
    fn = app.isabelle_sledgehammer if module.endswith("lsp.app") else app.sledgehammer
    return " ".join((fn.__doc__ or "").split())


# ---------------------------------------------------------------------------------- MCP6-2


def test_mcp6_2_the_resting_advice_names_every_rule():
    body = {"success": False, "outcome": "rests_on_sorry", "suggestions": [],
            "rests_on_sorry": [{"method": "by blast", "lemmas": [], "assumptions": ["hk"],
                                "reason": None}]}
    advice = " ".join(proof_search.sledgehammer_answer(body)["advice"])
    print("MCP6-2:", advice)
    for shape in SHAPES:
        assert shape in advice, shape
    assert "or rule" in advice and "lemma used as the rule" in advice
    assert proof_search.RULE_KINDS in advice


@pytest.mark.parametrize("module", ["mcp_servers.lsp.app", "mcp_servers.stepwise.app"])
def test_mcp6_2_the_sledgehammer_docstrings_name_every_rule(module):
    doc = _doc(module)
    assert proof_search.RULE_KINDS in doc
    assert "or rule still rests on `sorry`" in doc and "lemma used as the rule" in doc
