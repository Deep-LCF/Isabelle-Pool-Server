"""C5 of the fourth fix round (``BUILDER_BRIEF_ROUND2_FIXES4.md`` Part C): the Lows of the MCP
group.

- SORRY5-6: the third round added ``assumptions`` to each ``rests_on_sorry`` row of an
  interactive sledgehammer answer (an ``obtain … sorry`` or ``consider … sorry`` fact the proof
  uses); the MCP's advice still said each row rests on a lemma (``lemmas``) or could not be
  checked (``reason``), and to prove "those lemmas". For an obtain/consider row both are empty.
  Now the advice and the tools' docstrings name ``assumptions`` and what to prove.

The reviewer's scratch test ``r5audit_SORRY``'s ``test_sorry5_6_the_mcp_advice_names_lemmas_and_
reasons_only``, inverted. Fakes only: no server."""
from __future__ import annotations

import pytest

pytest.importorskip("mcp")


def test_c5_sorry5_6_the_advice_names_the_assumptions():
    from mcp_servers.common import proof_search  # pylint: disable=import-outside-toplevel
    body = {"success": False, "outcome": "rests_on_sorry", "suggestions": [],
            "rests_on_sorry": [{"method": "by blast", "lemmas": [], "assumptions": ["hk"],
                                "reason": None}]}
    advice = " ".join(proof_search.sledgehammer_answer(body)["advice"])
    print("C5 SORRY5-6:", advice)
    assert "`assumptions`" in advice and "obtain" in advice and "consider" in advice
    assert "its `lemmas`" in advice and "its `reason`" in advice
    assert "Prove or fix those lemmas first" not in advice  # not lemmas only


@pytest.mark.parametrize("module", ["mcp_servers.lsp.app", "mcp_servers.stepwise.app"])
def test_c5_sorry5_6_the_sledgehammer_docstrings_name_the_assumptions(module):
    import importlib  # pylint: disable=import-outside-toplevel
    app = importlib.import_module(module)
    doc = " ".join(((app.isabelle_sledgehammer if module.endswith("lsp.app") else app.sledgehammer)
                    .__doc__ or "").split())
    assert "{method, lemmas, assumptions, reason}" in doc
    assert "obtain" in doc and "consider" in doc
