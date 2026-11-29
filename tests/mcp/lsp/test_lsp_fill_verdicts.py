"""A5 of the replacement round (``BUILDER_BRIEF_ROUND2_FIXES6.md`` §2, owner decision 2 = design
(A), "Adapte A"): the MCP reads the new row and lemma fields only.

The contract (``claude-work/2026-11-24-impl-round2-fixes6/CONTRACT.md`` §2–§4):

- a fill row is proved or not by its own step check (Q1): ``outcome``, ``rests_on`` (the sorried
  theorems it used), ``tried``, ``cut_by``, ``confirmed`` (true: the final load of patched_text
  accepted it; false: the final load rejected it and it was dropped from patched_text; null: no
  final load ran). No row waits on another row: no ``awaiting_check``, ``depends_on``,
  ``may_rest_on``, ``lemma_rests_on``, ``prior`` or ``final_check_refused``;
- the job body carries ``lemmas``: one verdict per lemma of patched_text after the final load
  (``proved``, ``rests_on_sorry`` with ``rests_on`` and ``sorry_lines``, ``cannot_be_read`` with
  Isabelle's ``error``), or null when no final load ran (``final_check.cause`` says why);
- an interactive sledgehammer answer lists a proof whose own theorem rests on sorry, or whose
  record could not be read, in ``rests_on_sorry: [{method, lemmas, reason}]`` (no
  ``assumptions``); ``may_rest_on`` is gone.

The server side is another helper's: the bodies here are built as the contract says (and through
the server's own ``sledgehammer_resting`` where it exists). Fakes only: no server."""

from __future__ import annotations

import asyncio
import copy
import json
import pathlib
import re
from typing import Any, Dict, List, Optional

import pytest

pytest.importorskip("mcp")

from mcp_servers.common import proof_search  # noqa: E402  (after the mcp check)
from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402
from server.app.automation import sledgehammer_results  # noqa: E402

from tests.fill.test_fill_row_model import REMOVED_ROW_FIELDS  # noqa: E402  (the one list, RMV8-6)
from tests.sorry_check.test_fill_lemmas import (  # noqa: E402
    FINAL,
    TWO,
    TWO_CMDS,
    Sess,
    clean,
    hammer,
    run_job,
)


ROOT = pathlib.Path(__file__).resolve().parents[3]


REMOVED_WORDS = REMOVED_ROW_FIELDS + ("awaiting_check", "assumptions")


CALL_AGAIN = "call isabelle_fill_sorries again"


def _row(line: int, outcome: str, **extra: Any) -> Dict[str, Any]:
    """A fill row as the contract §3 states it."""
    row: Dict[str, Any] = {
        "index": line + 10,
        "line": line,
        "outcome": outcome,
        "method": None,
        "reason": None,
        "rests_on": [],
        "tried": outcome not in ("skipped", "pending"),
        "cut_by": None,
        "confirmed": None,
        "stage": "hammer",
        "goal": None,
        "shape": None,
        "split": None,
        "nitpick": None,
        "leaves": None,
        "per_subgoal": [],
    }
    if outcome == "proved":
        row.update(method="by simp", confirmed=True)
    row.update(extra)
    return row


def _lemma(name: Optional[str], line: int, verdict: str, **extra: Any) -> Dict[str, Any]:
    """A lemma verdict as the contract §2 states it."""
    lemma: Dict[str, Any] = {
        "name": name,
        "line": line,
        "verdict": verdict,
        "cause": None,
        "rests_on": [],
        "sorry_lines": [],
        "oracles": [],
        "error": None,
    }
    lemma.update(extra)
    return lemma


def _body(
    rows: List[Dict[str, Any]],
    lemmas: Any = None,
    status: str = "done",
    cause: Optional[str] = None,
    final_status: str = "confirmed",
    **extra: Any,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "status": status,
        "n": len(rows),
        "done": len(rows),
        "filled": sum(1 for r in rows if r["outcome"] == "proved" and r["confirmed"] is not False),
        "results": rows,
        "lemmas": lemmas,
        "patched_text": "theory T imports Main begin end",
        "error": None,
        "stopped_by": None,
        "stopping": False,
        "final_check": {
            "status": final_status,
            "loads": 1,
            "reason": None,
            "cause": cause,
            "document_holds_patched_text": True,
            "note": None,
        },
    }
    body.update(extra)
    return body


def _advice(body: Dict[str, Any], continuing: bool = False) -> List[str]:
    return fill_tools.shape(body, continuing=continuing)["advice"]


def _with_removed_fields(body: Dict[str, Any]) -> Dict[str, Any]:
    """The same body with every removed row field set as an older server set it."""
    out = copy.deepcopy(body)
    for r in out["results"]:
        r.update(
            depends_on=[99],
            may_rest_on=["hk"],
            lemma_rests_on=["old_lemma"],
            prior=["an unnamed sorry"],
            final_check_refused=True,
        )
    return out


# --------------------------------------------------------------------------------- the rows
def test_a5_a_proved_row_is_proved_with_no_waiting_or_dependency_line():
    body = _body([_row(3, "proved")], lemmas=[_lemma("a", 2, "proved")])
    out = fill_tools.shape(body, continuing=False)
    text = " ".join(out["advice"])
    print("A5 proved:", out["advice"])
    assert "Write patched_text to the file" in text
    assert "final check" not in text.lower() and "own proofs" not in text and "wait" not in text


def test_a5_a_row_resting_on_a_sorried_theorem_names_it():
    body = _body(
        [
            _row(
                3,
                "rests_on_sorry",
                rests_on=["bad", "worse"],
                reason="it rests on bad, worse, which still contain sorry",
            )
        ],
        lemmas=[_lemma("a", 2, "rests_on_sorry", sorry_lines=[3])],
    )
    advice = _advice(body)
    print("A5 rests_on:", advice)
    (line,) = [a for a in advice if a.startswith("A proof was found for line(s) [3]")]
    # no lemma verdict names bad or worse, so the MCP cannot tell whether this job proved them: it
    # says what the row shows and both ways on (the seventh round's closing pass, FILL9-3)
    assert "bad, worse" in line and "submitted text" in line and "prove or fix them first" in line
    assert not [a for a in advice if "by hand" in a]
    known = _advice(
        _body(
            [_row(3, "rests_on_sorry", rests_on=["bad"], reason="it rests on bad")],
            lemmas=[_lemma("bad", 1, "rests_on_sorry", sorry_lines=[1])],
        )
    )
    (line,) = [a for a in known if a.startswith("A proof was found for line(s) [3]")]
    assert "bad" in line and "Prove those first" in line  # a verdict says bad still rests on sorry


def test_a5_a_row_resting_on_a_sorry_its_walk_cannot_name_says_so():
    body = _body(
        [_row(3, "rests_on_sorry", rests_on=[], reason="it rests on a sorry its walk cannot name")]
    )
    (line,) = [a for a in _advice(body) if a.startswith("A proof was found for line(s) [3]")]
    assert "cannot name" in line and "rests on ," not in line


@pytest.mark.parametrize("outcome", ["proved", "error"])
def test_a5_a_row_the_final_load_rejected_is_dropped_and_not_proved(outcome):
    """``confirmed: false``: the final load rejected the row's proof (Isabelle's error in its
    reason) and dropped it from patched_text, whatever the row's outcome word."""
    rejected = _row(
        5,
        outcome,
        method="by blast" if outcome == "proved" else None,
        confirmed=False,
        reason="the final load of patched_text failed here: Failed to finish proof",
    )
    body = _body(
        [_row(3, "proved"), rejected],
        final_status="dropped",
        lemmas=[_lemma("a", 2, "proved"), _lemma("b", 4, "rests_on_sorry", sorry_lines=[5])],
    )
    advice = _advice(body)
    print("A5 rejected:", advice)
    (line,) = [
        a for a in advice if a.startswith("The server's final load of patched_text rejected")
    ]
    assert "line(s) [5]" in line and "dropped from patched_text" in line and "by hand" in line
    assert CALL_AGAIN not in line
    assert not [a for a in advice if a.startswith("Still `sorry`") and "5" in a]


def test_a5_the_removed_row_fields_change_no_advice():
    """A row carrying the removed fields (an older server's) gets the same advice as without
    them: the MCP reads none of them."""
    rows = [
        _row(2, "proved"),
        _row(3, "rests_on_sorry", rests_on=["bad"]),
        _row(4, "none"),
        _row(5, "proved", confirmed=False, reason="rejected"),
    ]
    body = _body(rows, lemmas=[_lemma("a", 1, "rests_on_sorry", rests_on=["bad"])])
    assert _advice(_with_removed_fields(body)) == _advice(body)
    running = _body(
        [_row(2, "proved", confirmed=None), _row(4, "pending")],
        status="running",
        final_status="running",
    )
    assert _advice(_with_removed_fields(running), True) == _advice(running, True)


def test_a5_an_awaiting_check_row_gets_no_waiting_line():
    """``awaiting_check`` is no outcome any more: no line says a row waits for the final check."""
    body = _body(
        [_row(2, "awaiting_check", method="by simp", confirmed=None)],
        status="running",
        final_status="running",
    )
    text = " ".join(_advice(body, continuing=True))
    assert "waits for the server's final check" not in text and "awaiting" not in text


def test_a5_the_rows_pass_through_without_their_index():
    body = _body([_row(3, "proved")], lemmas=[_lemma("a", 2, "proved")])
    out = fill_tools.shape(body, continuing=False)
    assert out["results"] == [{k: v for k, v in body["results"][0].items() if k != "index"}]
    assert out["lemmas"] == body["lemmas"]


# ------------------------------------------------------------------------------- the lemmas
def test_a5_a_lemma_resting_on_sorried_theorems_and_sorry_lines_is_named():
    body = _body(
        [_row(3, "proved")],
        lemmas=[
            _lemma("a", 2, "rests_on_sorry", rests_on=["bad"], sorry_lines=[7, 9]),
            _lemma(None, 12, "rests_on_sorry", sorry_lines=[14]),
            _lemma("c", 20, "rests_on_sorry"),
        ],
    )
    advice = _advice(body)
    print("A5 lemma rests:", advice)
    (line,) = [a for a in advice if a.startswith("Lemma(s) still resting on sorry")]
    assert "`a` (line 2)" in line and "bad" in line and "[7, 9]" in line
    assert "the unnamed statement at line 12" in line and "[14]" in line
    assert "`c` (line 20)" in line and "cannot name" in line
    assert "not proved" in line


def test_a5_a_lemma_whose_record_cannot_be_read_gives_isabelle_s_error():
    """A failed proof (``cause: failed_proof``, owner D4, seventh round) is worded as one; a body
    with no ``cause`` (an older server) gets the neutral line, never "a proof failed"."""
    error = 'Failed to finish proof (line 6 of "T.thy")'
    body = _body(
        [_row(3, "proved")],
        lemmas=[_lemma("a", 2, "cannot_be_read", error=error, cause="failed_proof")],
    )
    advice = _advice(body)
    print("A5 lemma unread:", advice)
    (line,) = [a for a in advice if a.startswith("Lemma(s) whose record cannot be read")]
    assert "`a` (line 2)" in line and error in line and "failed" in line
    older = _advice(
        _body([_row(3, "proved")], lemmas=[_lemma("a", 2, "cannot_be_read", error=error)])
    )
    (line,) = [a for a in older if a.startswith("Lemma(s) whose record cannot be read")]
    assert "does not say why" in line and "a proof in each failed" not in line


def test_a5_proved_lemmas_are_named_as_proved():
    body = _body([_row(3, "proved")], lemmas=[_lemma("a", 2, "proved"), _lemma("b", 5, "proved")])
    (line,) = [a for a in _advice(body) if a.startswith("Proved in patched_text")]
    assert "`a` (line 2)" in line and "`b` (line 5)" in line
    assert not [a for a in _advice(body) if "Lemma(s)" in a]


@pytest.mark.parametrize(
    "cause,words,absent",
    [
        ("memory_error", ["unknown", "isabelle_memory_status()"], [CALL_AGAIN]),
        ("max_total_s", ["max_total_s"], []),
        ("release", ["isabelle_diagnostic_messages(file_path)"], ["unknown", "critical"]),
    ],
)
def test_a5_lemmas_null_says_they_were_not_checked_and_why(cause, words, absent):
    body = _body(
        [_row(3, "proved", confirmed=None)],
        lemmas=None,
        status="error",
        cause=cause,
        final_status="not_run",
        stopped_by="release" if cause == "release" else None,
    )
    body["final_check"]["reason"] = f"the final load did not run ({cause})"
    advice = _advice(body)
    print("A5 not checked:", cause, advice)
    (line,) = [a for a in advice if a.startswith("The lemmas of patched_text were not checked")]
    assert cause in line
    for w in words:
        assert w in line, w
    text = " ".join(advice).replace("whether and when to", "")
    for w in absent:
        assert w not in text, w


def test_a5_no_lemma_line_while_the_job_runs_or_when_nothing_needed_a_check():
    running = _body([_row(3, "proved", confirmed=None)], status="running", final_status="running")
    assert not [a for a in _advice(running, True) if "lemma" in a.lower()]
    nothing = _body([_row(3, "none")], lemmas=None, final_status="not_needed")
    assert not [a for a in _advice(nothing) if "lemma" in a.lower()]


def test_a5_a_body_without_the_lemmas_field_gets_no_lemma_line():
    body = _body([_row(3, "proved")])
    body.pop("lemmas")
    assert not [a for a in _advice(body) if "lemma" in a.lower()]


def test_a5_the_404_record_gives_the_lemma_line():
    """The 404 ``session_gone`` record (``fill_job``) carries ``lemmas: null`` and its cause: the
    LSP's result says the lemmas were not checked."""
    import httpx  # pylint: disable=import-outside-toplevel

    record = _body(
        [_row(3, "proved", confirmed=None)],
        lemmas=None,
        status="error",
        cause="session_lost",
        final_status="not_run",
        stopped_by="session_lost",
    )
    req = httpx.Request("GET", "http://t/api/v1/sessions/s1/fill_sorries")
    resp = httpx.Response(
        404,
        json={
            "error": "session_gone",
            "state": "discarded",
            "retry": "new_session",
            "fill_job": record,
            "detail": "session s1 ended: its prover died",
        },
        request=req,
    )
    out = fill_tools._fill_error(httpx.HTTPStatusError("404", request=req, response=resp))  # pylint: disable=protected-access
    assert out is not None and out["lemmas"] is None
    assert [a for a in out["advice"] if a.startswith("The lemmas of patched_text were not checked")]
    text = " ".join(out["advice"])  # a lost session, no memory error: a new session is offered
    assert out["stopped_by"] == "session_lost" and "memory" not in text
    assert "opens the file on a new session" in text


# ---------------------------------------------------------------- interactive sledgehammer
RESTING = [
    {"method": "by (metis bad)", "lemmas": ["bad"], "reason": None},
    {
        "method": "by (smt (verit) h)",
        "lemmas": [],
        "reason": "it could not be checked for sorry (could not be read: Failed to finish proof)",
    },
]


def _sh(**extra: Any) -> Dict[str, Any]:
    body = {
        "success": True,
        "outcome": "proved",
        "method": "by simp",
        "suggestions": ["by simp"],
        "results": ["e: Try this: by simp (1 ms)"],
        "raw_output": "e: Try this: by simp (1 ms)",
        "rests_on_sorry": [],
    }
    body.update(extra)
    return body


def test_a5_the_resting_advice_names_lemmas_and_reason_only():
    out = proof_search.sledgehammer_answer(_sh(rests_on_sorry=RESTING))
    text = " ".join(out["advice"])
    print("A5 resting advice:", text)
    assert out["advice"] == [proof_search.RESTING_ADVICE]
    assert "`lemmas`" in text and "`reason`" in text and "Never paste" in text
    for word in ("assumptions", "obtain", "consider", "case premise", "may_rest_on"):
        assert word not in text, word


def test_a5_may_rest_on_is_not_read():
    """An answer that still carries ``may_rest_on`` (an older server's) passes as it is: no line
    names it, nothing is dropped."""
    body = _sh(may_rest_on=[{"method": "by simp", "names": ["hk"], "reason": "unknown: …"}])
    assert proof_search.sledgehammer_answer(body) is body


def test_a5_the_server_s_own_resting_rows_are_dropped_from_the_printed_lists():
    """The rows the server's own parser builds from the ML side's ``rests_on_sorry=`` and
    ``unchecked=`` lines: their methods leave every printed list."""
    from server.app.automation import sledgehammer_results  # pylint: disable=import-outside-toplevel

    resting = sledgehammer_results.sledgehammer_resting(
        ["rests_on_sorry=bad\tby (metis bad)", "unchecked=could not be read: x\tby blast"]
    )
    body = _sh(
        suggestions=["by simp", "by (metis bad)", "by blast"],
        results=[
            "e: Try this: by simp (1 ms)",
            "z3: Try this: by (metis bad) (2 ms)",
            "e: Try this: by blast (1 ms)",
        ],
        raw_output="e: Try this: by simp (1 ms)\nz3: Try this: by (metis bad) (2 ms)",
        rests_on_sorry=resting,
    )
    out = proof_search.sledgehammer_answer(body)
    assert out["suggestions"] == ["by simp"] and out["results"] == ["e: Try this: by simp (1 ms)"]
    assert "metis bad" not in out["raw_output"]


@pytest.mark.parametrize("module", ["mcp_servers.lsp.app", "mcp_servers.stepwise.app"])
def test_a5_the_sledgehammer_docstrings_state_the_new_fields(module):
    import importlib  # pylint: disable=import-outside-toplevel

    app = importlib.import_module(module)
    fn = app.isabelle_sledgehammer if module.endswith("lsp.app") else app.sledgehammer
    doc = " ".join((fn.__doc__ or "").split())
    assert "`rests_on_sorry` ({method, lemmas, reason})" in doc
    assert not _names_a_removed_field(doc)


def test_a5_the_stepwise_prompt_names_no_removed_field():
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    prompt = sw.prove_theorem("lemma x: True")
    assert "rests_on_sorry" in prompt and "may_rest_on" not in prompt


# ---------------------------------------------------------------------------- the docstrings
def _head(fn: Any) -> str:
    """The docstring before its known-limits list (A7 generates that list)."""
    return " ".join((fn.__doc__ or "").split()).split("Known limits", 1)[0]


def test_a5_the_fill_docstrings_state_the_new_fields():
    head = _head(fill_tools.isabelle_fill_sorries)
    for field in (
        "rests_on",
        "confirmed",
        "lemmas",
        "proved",
        "rests_on_sorry",
        "cannot_be_read",
        "sorry_lines",
        "tried",
        "cut_by",
    ):
        assert field in head, field
    for fn in (
        fill_tools.isabelle_fill_sorries,
        fill_tools.isabelle_fill_status,
        fill_tools.isabelle_fill_cancel,
    ):
        assert not _names_a_removed_field(_head(fn)), fn.__name__


def _names_a_removed_field(text: str) -> List[str]:
    """The removed fields ``text`` names: the field names as words, and ``prior`` /
    ``assumptions`` (also plain English words) only quoted as a field."""
    named = [
        w
        for w in REMOVED_WORDS
        if w not in ("prior", "assumptions") and re.search(rf"\b{w}\b", text)
    ]
    return named + [w for w in ("prior", "assumptions") if re.search(rf"[`'\"]{w}[`'\"]", text)]


def test_a5_no_mcp_source_or_readme_names_a_removed_field():
    """The removal gate for the MCP's files: no code, docstring or README names a removed
    field."""
    found = []
    for path in sorted((ROOT / "mcp_servers").rglob("*")):
        if path.suffix not in (".py", ".md") or "__pycache__" in path.parts:
            continue
        found += [
            f"{path.relative_to(ROOT)}: {w}"
            for w in _names_a_removed_field(path.read_text(encoding="utf-8"))
        ]
    assert not found, found


def test_a5_the_tool_result_keys_include_the_lemmas():
    out = fill_tools.shape(_body([], lemmas=[]), continuing=False)
    assert "lemmas" in out and out["lemmas"] == []
    assert json.dumps(out)  # the tool result stays JSON


def test_a5_the_lsp_tool_returns_the_lemma_verdicts(tmp_path):
    """Through the tool: isabelle_fill_sorries returns the server's ``lemmas`` with the advice."""
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    from tests.mcp.lsp.test_lsp_connections import LspFake, _clear, _thy  # pylint: disable=import-outside-toplevel

    done = _body([_row(2, "proved")], lemmas=[_lemma("a", 2, "rests_on_sorry", sorry_lines=[3])])

    class _Fake(LspFake):
        async def fill_sorries(self, sid, text, **kw):
            return copy.deepcopy(done)

    pool = lsp_server.pool
    saved = pool._client  # pylint: disable=protected-access
    pool._client = _Fake()  # pylint: disable=protected-access
    _clear(pool)
    try:
        f = _thy(tmp_path, "LV", 'lemma a: "True"\nproof -\n  show ?thesis sorry\nqed\n')
        out = json.loads(asyncio.run(fill_tools.isabelle_fill_sorries(file_path=f)))
        assert out["lemmas"] == done["lemmas"] and out["continuing"] is False
        assert [a for a in out["advice"] if a.startswith("Lemma(s) still resting on sorry")]
    finally:
        _clear(pool)
        pool._client = saved  # pylint: disable=protected-access


# The seventh round, MCP side (owner D2, 2026-11-24): a row whose proof rests on a lemma this job
# proved (its hole filled, its verdict `proved` after the final load) is told so: the next job can use
# it. A lemma still resting on sorry keeps "prove those first".


def test_a_row_resting_on_a_lemma_this_job_proved_is_told_to_call_again():
    body = _body(
        [
            _row(2, "proved", method="by simp"),
            _row(
                5,
                "rests_on_sorry",
                rests_on=["x"],
                reason="it rests on x, which still contains sorry",
            ),
        ],
        lemmas=[_lemma("x", 1, "proved"), _lemma("s", 4, "rests_on_sorry", sorry_lines=[5])],
    )
    advice = _advice(body)
    (line,) = [a for a in advice if a.startswith("A proof was found for line(s) [5]")]
    assert "this job proved x" in line and "call isabelle_fill_sorries again" in line
    assert "Prove those first" not in line


def test_a_row_resting_on_a_lemma_still_sorry_keeps_prove_those_first():
    body = _body(
        [_row(5, "rests_on_sorry", rests_on=["bad"], reason="it rests on bad")],
        lemmas=[
            _lemma("bad", 1, "rests_on_sorry", sorry_lines=[1]),
            _lemma("s", 4, "rests_on_sorry", sorry_lines=[5]),
        ],
    )
    (line,) = [a for a in _advice(body) if a.startswith("A proof was found for line(s) [5]")]
    assert "Prove those first" in line and "this job proved" not in line


def test_both_kinds_in_one_job_get_both_lines():
    body = _body(
        [_row(5, "rests_on_sorry", rests_on=["x", "bad"], reason="it rests on x, bad")],
        lemmas=[
            _lemma("x", 1, "proved"),
            _lemma("bad", 2, "rests_on_sorry", sorry_lines=[2]),
            _lemma("s", 4, "rests_on_sorry", sorry_lines=[5]),
        ],
    )
    text = " ".join(_advice(body))
    assert "this job proved x" in text and "bad, which still contain(s) sorry" in text


# ---- item 10, MCPREC8-10: two key lines with no test that failed -------------------------------------


def test_a_memory_ended_job_with_lemmas_null_has_one_memory_line() -> None:
    """A5-l12: the lemma line already words the memory end, so the job's memory-stop line is not
    added a second time."""
    body = _body(
        [_row(3, "proved")],
        lemmas=None,
        final_status="not_run",
        cause="memory_error",
        stopped_by="memory_error",
    )
    advice = _advice(body)
    assert sum("memory" in a and "isabelle_memory_status" in a for a in advice) == 1, advice


def test_a_clean_suggestion_that_begins_as_a_resting_one_stays_offered() -> None:
    """P-5: `by simp_all` is clean; `by simp` rests on sorry and is a prefix of it. Only the resting
    one leaves the printed lists: the match is exact, never a prefix."""
    from mcp_servers.common import proof_search  # pylint: disable=import-outside-toplevel

    body = {
        "suggestions": ["by simp", "by simp_all"],
        "results": ["Try this: by simp (3 ms)", "Try this: by simp_all (4 ms)"],
        "rests_on_sorry": [{"method": "by simp", "lemmas": ["bad"], "reason": "rests on bad"}],
    }
    out = proof_search.sledgehammer_answer(body)
    assert out["suggestions"] == ["by simp_all"]
    assert out["results"] == ["Try this: by simp_all (4 ms)"]


# ---- item 10, MCPREC8-4 / MCPREC8-5: `lemmas: null` worded by the status; no "call again" after a memory end


def test_lemmas_null_after_a_load_that_ran_does_not_say_it_did_not_run() -> None:
    ran = _advice(
        _body([_row(3, "proved")], lemmas=None, final_status="confirmed", cause="late_proof")
    )
    (line,) = [a for a in ran if a.startswith("The lemmas of patched_text were not checked")]
    assert "did not run" not in line and "gave no lemma verdict" in line
    not_run = _advice(
        _body([_row(3, "proved")], lemmas=None, final_status="not_run", cause="max_total_s")
    )
    (line,) = [a for a in not_run if a.startswith("The lemmas of patched_text were not checked")]
    assert "did not run" in line


def test_no_lemma_or_blocked_row_line_says_call_again_after_a_memory_end() -> None:
    rows = [_row(3, "proved"), _row(7, "rests_on_sorry", rests_on=["h"], cut_by="memory_error")]
    lemmas = [
        _lemma("a", 2, "rests_on_sorry", sorry_lines=[9]),
        _lemma("b", 5, "cannot_be_read", cause="failed_proof", error="Failed to finish proof"),
        _lemma(None, 8, "cannot_be_read", cause="unnamed", error="no fact"),
    ]
    advice = _advice(_body(rows, lemmas=lemmas))
    said = [a for a in advice if a.startswith(("Lemma(s)", "Unnamed", "A proof was found"))]
    assert len(said) == 4, advice
    assert not [a for a in said if "call isabelle_fill_sorries again" in a], said
    assert all("isabelle_memory_status()" in a for a in said), said
    calm = _advice(_body([_row(3, "proved")], lemmas=lemmas))
    assert [a for a in calm if "call isabelle_fill_sorries again" in a]  # no memory end: call again


# ---- item 10, MCPREC8-7: the MCP's copies of the server's words are the server's -------------------


def test_the_mcps_words_are_the_servers_words() -> None:
    """The LSP MCP imports no server code (tests/test_dependency_rules.py), so it keeps copies of
    the server's words; this test holds each copy equal to the server's own."""
    from mcp_servers.lsp import fill_advice as fa  # pylint: disable=import-outside-toplevel
    from server.app.sorry_check import fill_checks, fill_lemmas  # pylint: disable=import-outside-toplevel
    from server.app.fill.fill_ends import CheckCause  # pylint: disable=import-outside-toplevel
    from server.app.automation.sledgehammer_results import SH_PROVED  # pylint: disable=import-outside-toplevel

    assert (fa.PROVED, fa.RESTS_ON_SORRY, fa.CANNOT_BE_READ) == (
        fill_lemmas.PROVED,
        fill_lemmas.RESTS,
        fill_lemmas.UNREADABLE,
    )
    assert (fa.FAILED_PROOF, fa.UNNAMED, fa.READ_FAILED) == (
        fill_lemmas.FAILED_PROOF,
        fill_lemmas.UNNAMED,
        fill_lemmas.READ_FAILED,
    )
    assert (fa.PROVED, fa.RESTS_ON_SORRY) == (SH_PROVED, fill_checks.OUTCOME_RESTS_ON_SORRY)
    assert (fa.MEMORY_ERROR, fa.BUDGET) == (
        CheckCause.MEMORY_ERROR.value,
        CheckCause.MAX_TOTAL_S.value,
    )


def test_a_lemma_verdict_the_mcp_does_not_know_gets_a_plain_line() -> None:
    advice = _advice(_body([_row(3, "proved")], lemmas=[_lemma("q", 4, "some_new_word")]))
    assert [a for a in advice if "`q` (line 4)" in a and "some_new_word" in a], advice


# The replacement round's joins of the MCP side (A5) with the server's own answers (A2, A3, A4),
# on real bodies: the LSP's lemma advice on a body the server's fill job built (its final load's
# records from ``fact_records``), and the interactive ``rests_on_sorry`` as the server parses
# the ML side's line (IPS_Sorry_Check.checked_outcome_lines), read by the MCP's Sledgehammer answer.


def test_join_the_lsp_words_the_lemma_verdicts_of_a_body_the_server_built() -> None:
    class _Sess(Sess):  # type: ignore[misc,valid-type]
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

        def fact_records(self, budget_s: float) -> Any:
            return {
                "ok": True,
                "complete": True,
                "facts": [
                    {
                        "fact": "T.a",
                        "name": "a",
                        "index": 0,
                        "oracles": [],
                        "rests_on": [],
                        "error": None,
                    },
                    {
                        "fact": "T.b",
                        "name": "b",
                        "index": 2,
                        "oracles": ["skip_proof"],
                        "rests_on": ["b"],
                        "error": None,
                    },
                ],
            }

    body = run_job(
        _Sess({(0, "by simp"): clean()}, [FINAL], hammer=hammer({0: "by simp"})), TWO, TWO_CMDS
    ).to_dict()
    advice = fill_tools.shape(body, continuing=False)["advice"]
    resting = [a for a in advice if a.startswith(fill_advice.LEMMAS_RESTING.split("{")[0])]
    proved = [a for a in advice if a.startswith(fill_advice.LEMMAS_PROVED.split("{")[0])]
    assert resting and "`b`" in resting[0] and "line(s) [2]" in resting[0], advice
    assert proved and "a" in proved[0], advice


def test_join_an_interactive_proof_resting_on_sorry_is_not_offered_by_the_mcp() -> None:
    lines = [
        "Try this: by (simp add: bad) (1 ms)",
        "Try this: by auto (2 ms)",
        "rests_on_sorry=bad\tby (simp add: bad)",
    ]
    resting = sledgehammer_results.sledgehammer_resting(lines)
    assert resting == [{"method": "by (simp add: bad)", "lemmas": ["bad"], "reason": None}]
    out = proof_search.sledgehammer_answer(
        {
            "success": True,
            "suggestions": ["by (simp add: bad)", "by auto"],
            "rests_on_sorry": resting,
        }
    )
    assert out["suggestions"] == ["by auto"]
    assert proof_search.RESTING_ADVICE in out["advice"] and out["rests_on_sorry"][0]["lemmas"] == [
        "bad"
    ]
    assert "may_rest_on" not in str(out)
