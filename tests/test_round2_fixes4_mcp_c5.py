"""C5 of the fourth fix round (``BUILDER_BRIEF_ROUND2_FIXES4.md`` Part C): the Lows of the MCP
group.

- SORRY5-6: the third round added ``assumptions`` to each ``rests_on_sorry`` row of an
  interactive sledgehammer answer (an ``obtain … sorry`` or ``consider … sorry`` fact the proof
  uses); the MCP's advice still said each row rests on a lemma (``lemmas``) or could not be
  checked (``reason``), and to prove "those lemmas". For an obtain/consider row both are empty.
  Now the advice and the tools' docstrings name ``assumptions`` and what to prove.
- MCP5-6 and the agent-facing SORRY5-5 statement (A7): the ``isabelle_fill_sorries`` docstring
  said "a ``consider … sorry`` rule entered at ``proof cases`` is the lemma's, not the proof's",
  false since the third round's A3 (such a case fact that the proof uses rests on it). It now
  states the current known limits the re-audit names: an assumption at an ``obtain … sorry``'s
  level or equal to a sorry rule's case premise counts as resting on it, a later sibling's sorry
  is not read, the climb stops at 16 levels, and the rule shapes the walk cannot see (the list
  the ML helper writes in ``REPL.ML``; the line is marked for the main builder).

The reviewer's scratch tests ``r5audit_SORRY``'s ``test_sorry5_6_the_mcp_advice_names_lemmas_and_
reasons_only`` and ``test_sorry5_5…`` (the LSP statement), inverted. Fakes only: no server."""
from __future__ import annotations

import inspect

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


def _fill_doc() -> str:
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    return " ".join((fill_tools.isabelle_fill_sorries.__doc__ or "").split())


def test_c5_mcp5_6_the_fill_docstring_drops_the_old_consider_limit():
    doc = _fill_doc()
    assert "is the lemma's, not the proof's" not in doc
    assert "`consider … sorry`" in doc and "rests on it" in doc  # the case fact a proof uses


def test_c5_mcp5_6_the_fill_docstring_states_the_current_limits():
    doc = _fill_doc()
    limits = doc.split("Known limits", 1)[1]
    print("C5 limits:", limits)
    assert "equal to a case premise" in limits and "`obtain … sorry`" in limits
    assert "later sibling" in limits and "16 levels" in limits
    assert "cannot see" in limits and "REPL.ML" in limits
    assert "a proof that failed" in limits and "in parallel" in limits  # fifth fix round A1, A2


def test_eval6_4_the_docstring_numbers_every_item_of_repl_ml_s_one_list():
    """EVAL6-4: REPL.ML holds the one known-limits list; the agent-facing docstring (its reader
    cannot open REPL.ML) copies it in short, numbered as there: every item, no other."""
    import pathlib  # pylint: disable=import-outside-toplevel
    import re  # pylint: disable=import-outside-toplevel
    ml = (pathlib.Path(__file__).resolve().parents[1] / "server/repl/src/ml/REPL.ML").read_text()
    head = ml.index("Known limits: the ONE list")
    block = ml[head:ml.index("The proof's commands run as Isar transitions", head)]
    items = sorted({int(n) for n in re.findall(r"^\s+\((\d+)\)", block, re.M)})
    assert items == list(range(1, len(items) + 1)) and len(items) >= 11
    limits = _fill_doc().split("Known limits", 1)[1]
    assert sorted({int(n) for n in re.findall(r"\((\d+)\) ", limits)}) == items


def test_c5_the_limits_line_carries_the_ml_list():
    """The main builder copied REPL.ML's known limits (the ML helper's A4) into the agent-facing
    docstring: the marker is gone, the four shapes the walk cannot see are named."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    src = inspect.getsource(fill_tools)
    assert "MAIN BUILDER" not in src
    limits = _fill_doc().split("Known limits", 1)[1]
    for shape in ("later sibling", "16th enclosing", "subgoal premises", "shape of the case premise",
                  "`using` before `proof`"):
        assert shape in limits, shape
