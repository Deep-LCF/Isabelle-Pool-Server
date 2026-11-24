"""A2 of the fifth fix round, the MCP side (``BUILDER_BRIEF_ROUND2_FIXES5.md`` Part A; owner Q8-3
and Q2 = "accept and say unknown", with the first priority: "stick to the behaviour match the
Isabelle").

When a sorry assumption (an ``obtain``/``consider`` fact, a case premise of a rule resting on
sorry) reaches a found proof only through the full assumption list of a theorem Isabelle proved
in parallel (``Goal.future_result``, Isabelle2026 ``goal.ML:112-135``), Isabelle's record cannot
tell whether the proof uses it. The server then accepts the proof, as Isabelle does, and names
the sorry as unknown:

- a fill row stays ``proved`` and carries ``may_rest_on: [str]`` (its ``reason`` says
  "unknown: …");
- an interactive ``/sledgehammer`` or ``/sledgehammer_at`` answer carries ``may_rest_on: [{method,
  names, reason}]``; those methods stay in ``suggestions`` and ``results``, ``success`` stays true.

The LSP and the stepwise MCP offer the proof and name the sorry as unknown: they never drop such
a method from a printed list, never call it a refusal, and never say it is proved clean. The
server side is another helper's: these tests build the server's answers as its contract says
(fakes only: no server)."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

import pytest

pytest.importorskip("mcp")

from mcp_servers.common import proof_search  # noqa: E402  (after the mcp check)
from mcp_servers.lsp import fill_tools  # noqa: E402

UNKNOWN = "unknown"
CLEAN_WORDS = ("sorry-free", "rests on no sorry", "clean")  # what the advice must never claim
REFUSAL_WORDS = ("NOT proofs", "Never paste", "not used")


def _sh_body(**extra: Any) -> Dict[str, Any]:
    """A ``/sledgehammer`` answer as the A2 contract says: the method found is offered
    (``suggestions``, ``results``, ``raw_output``), ``success`` true, and ``may_rest_on`` names the
    sorry fact its dependency cannot be read for."""
    body = {"success": True, "outcome": "proved", "method": "by blast",
            "suggestions": ["by blast"], "results": ["e: Try this: by blast (3 ms)"],
            "raw_output": "e: Try this: by blast (3 ms)",
            "rests_on_sorry": [],
            "may_rest_on": [{"method": "by blast", "names": ["hk"],
                             "reason": "unknown: Isabelle proved h5 in parallel, so its theorem "
                                       "lists every assumption of its block, including hk"}]}
    body.update(extra)
    return body


def _advice_of(out: Dict[str, Any]) -> str:
    return " ".join(out.get("advice") or [])


# ------------------------------------------------------------------- interactive sledgehammer
def test_a2_a_may_rest_on_method_is_offered_and_its_sorry_named_unknown():
    out = proof_search.sledgehammer_answer(_sh_body())
    advice = _advice_of(out)
    print("A2 sledgehammer:", out)
    assert out["suggestions"] == ["by blast"] and out["results"] == ["e: Try this: by blast (3 ms)"]
    assert "by blast" in out["raw_output"] and out["success"] is True
    assert "may_rest_on" in advice and "hk" in advice and "by blast" in advice
    assert UNKNOWN in advice and "parallel" in advice
    for word in CLEAN_WORDS + REFUSAL_WORDS:
        assert word not in advice, word


def test_a2_a_resting_method_is_still_dropped_next_to_a_may_rest_on_one():
    """A body with both lists: the ``rests_on_sorry`` method is dropped as before, the
    ``may_rest_on`` one stays offered; each list gets its own line."""
    body = _sh_body(suggestions=["by blast", "by auto"],
                    results=["e: Try this: by blast (3 ms)", "z3: Try this: by auto (5 ms)"],
                    raw_output="e: Try this: by blast (3 ms)\nz3: Try this: by auto (5 ms)",
                    rests_on_sorry=[{"method": "by auto", "lemmas": ["x"], "assumptions": [],
                                     "reason": None}])
    out = proof_search.sledgehammer_answer(body)
    print("A2 both:", out)
    assert out["suggestions"] == ["by blast"] and out["results"] == ["e: Try this: by blast (3 ms)"]
    assert "by auto" not in out["raw_output"] and "by blast" in out["raw_output"]
    assert out["advice"][0] == proof_search.RESTING_ADVICE
    assert "hk" in out["advice"][1] and UNKNOWN in out["advice"][1]


def test_a2_a_method_in_both_lists_is_not_offered():
    """The refusal wins: a method the server also lists in ``rests_on_sorry`` is dropped and not
    named as offered."""
    body = _sh_body(rests_on_sorry=[{"method": "by blast", "lemmas": ["x"], "assumptions": [],
                                     "reason": None}])
    out = proof_search.sledgehammer_answer(body)
    assert out["suggestions"] == [] and out["advice"] == [proof_search.RESTING_ADVICE]


def test_a2_an_answer_without_either_list_passes_as_it_is():
    body = {"success": True, "suggestions": ["by simp"], "rests_on_sorry": [], "may_rest_on": []}
    assert proof_search.sledgehammer_answer(body) is body


class _Ctx:
    def __init__(self) -> None:
        self.session = object()


def test_a2_stepwise_sledgehammer_offers_the_method_and_names_the_sorry():
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    from test_isolation_round2_mcp import _StepwiseFake  # pylint: disable=import-outside-toplevel

    class _Fake(_StepwiseFake):
        async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
            return _sh_body()

    saved = sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = _Fake()  # pylint: disable=protected-access
    ctx = _Ctx()
    try:
        asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        out = json.loads(asyncio.run(sw.sledgehammer(ctx=ctx)))
        print("A2 stepwise:", out)
        assert out["suggestions"] == ["by blast"] and out["success"] is True
        assert "hk" in _advice_of(out) and UNKNOWN in _advice_of(out)
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


@pytest.mark.parametrize("line", [None, 3])
def test_a2_lsp_sledgehammer_offers_the_method_and_names_the_sorry(tmp_path, line):
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    from test_isolation_round_mcp import LspFake, _clear, _thy  # pylint: disable=import-outside-toplevel

    class _Fake(LspFake):
        async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
            return _sh_body()

        async def sledgehammer_at(self, sid, line, subgoal=1, timeout_s=30, lease_id=None):
            body = _sh_body(found=True)
            body.pop("suggestions")
            return body

    pool = lsp_server.pool
    saved = pool._client  # pylint: disable=protected-access
    pool._client = _Fake()  # pylint: disable=protected-access
    _clear(pool)
    try:
        f = _thy(tmp_path, "MR", 'lemma a: "True"\nproof -\n  show ?thesis sorry\nqed\n')
        out = json.loads(asyncio.run(lsp_app.isabelle_sledgehammer(file_path=f, line=line)))
        print("A2 lsp:", line, out)
        assert out["results"] == ["e: Try this: by blast (3 ms)"]
        assert "hk" in _advice_of(out) and UNKNOWN in _advice_of(out)
    finally:
        _clear(pool)
        pool._client = saved  # pylint: disable=protected-access


@pytest.mark.parametrize("module", ["mcp_servers.lsp.app", "mcp_servers.stepwise.app"])
def test_a2_the_sledgehammer_docstrings_name_may_rest_on(module):
    import importlib  # pylint: disable=import-outside-toplevel
    app = importlib.import_module(module)
    fn = app.isabelle_sledgehammer if module.endswith("lsp.app") else app.sledgehammer
    doc = " ".join((fn.__doc__ or "").split())
    assert "`may_rest_on` ({method, names, reason})" in doc and "unknown" in doc
    assert "parallel" in doc


# ------------------------------------------------------------------------------ the fill job
def _row(line: int, outcome: str, **extra: Any) -> Dict[str, Any]:
    row = {"index": line, "line": line, "outcome": outcome, "method": None, "reason": None,
           "rests_on": [], "depends_on": [], "confirmed": None, "stage": "hammer"}
    if outcome == "proved":
        row["method"] = "by blast"
    row.update(extra)
    return row


def _fill_body(rows: List[Dict[str, Any]], status: str = "done") -> Dict[str, Any]:
    return {"status": status, "n": len(rows), "done": len(rows),
            "filled": sum(1 for r in rows if r["outcome"] == "proved"), "results": rows,
            "patched_text": "", "error": None, "stopped_by": None,
            "final_check": {"status": "not_needed", "loads": 0, "reason": None, "cause": None,
                            "document_holds_patched_text": None, "note": None}}


MAY_REASON = ("unknown: Isabelle proved h5 in parallel, so its theorem lists every assumption of "
              "its block, including hk")


def test_a2_a_proved_fill_row_with_may_rest_on_names_the_sorry_as_unknown():
    body = _fill_body([_row(2, "proved", may_rest_on=["hk"], reason=MAY_REASON),
                       _row(4, "proved")])
    out = fill_tools.shape(body, continuing=False)
    advice = _advice_of(out)
    print("A2 fill:", out["advice"])
    assert out["results"][0]["may_rest_on"] == ["hk"] and out["results"][0]["outcome"] == "proved"
    (line,) = [a for a in out["advice"] if "may_rest_on" in a]
    assert "[2]" in line and "4" not in line.split("Line(s)")[1].split("are")[0]
    assert "hk" in line and UNKNOWN in line and "parallel" in line
    for word in CLEAN_WORDS + REFUSAL_WORDS:
        assert word not in line, word
    assert any("Write patched_text to the file" in a for a in out["advice"])  # still offered
    assert "Still `sorry`" not in advice


def test_a2_a_proved_split_leaf_with_may_rest_on_is_named_too():
    leaf = {"leaf": 1, "outcome": "proved", "method": "by blast", "reason": MAY_REASON,
            "may_rest_on": ["hk2"]}
    body = _fill_body([_row(6, "split", split={"k": 1, "proved": 1}, leaves=[leaf])])
    advice = fill_tools.shape(body, continuing=False)["advice"]
    (line,) = [a for a in advice if "may_rest_on" in a]
    assert "[6]" in line and "hk2" in line and UNKNOWN in line


def test_a2_a_row_not_proved_gets_no_may_rest_on_line():
    """Only a proved row is offered; an ``awaiting_check`` or refused row says its own state."""
    body = _fill_body([_row(2, "awaiting_check", may_rest_on=["hk"], depends_on=[4]),
                       _row(4, "proved")], status="running")
    advice = fill_tools.shape(body, continuing=True)["advice"]
    assert not [a for a in advice if "may_rest_on" in a]


def test_a2_the_fill_docstring_names_may_rest_on():
    doc = " ".join((fill_tools.isabelle_fill_sorries.__doc__ or "").split())
    head = doc.split("Known limits", 1)[0]
    assert "may_rest_on" in head and "unknown" in head and "parallel" in head
