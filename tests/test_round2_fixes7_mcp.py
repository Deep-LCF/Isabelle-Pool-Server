"""The seventh round, MCP side (owner D2, 2026-11-24): a row whose proof rests on a lemma this job
proved (its hole filled, its verdict `proved` after the final load) is told so: the next job can use
it. A lemma still resting on sorry keeps "prove those first"."""
from __future__ import annotations

import pytest

pytest.importorskip("mcp")

from tests.test_round2_fixes6_mcp_a5 import _advice, _body, _lemma, _row  # noqa: E402


def test_a_row_resting_on_a_lemma_this_job_proved_is_told_to_call_again():
    body = _body([_row(2, "proved", method="by simp"),
                  _row(5, "rests_on_sorry", rests_on=["x"], reason="it rests on x, which still contains sorry")],
                 lemmas=[_lemma("x", 1, "proved"), _lemma("s", 4, "rests_on_sorry", sorry_lines=[5])])
    advice = _advice(body)
    (line,) = [a for a in advice if a.startswith("A proof was found for line(s) [5]")]
    assert "this job proved x" in line and "call isabelle_fill_sorries again" in line
    assert "Prove those first" not in line


def test_a_row_resting_on_a_lemma_still_sorry_keeps_prove_those_first():
    body = _body([_row(5, "rests_on_sorry", rests_on=["bad"], reason="it rests on bad")],
                 lemmas=[_lemma("bad", 1, "rests_on_sorry", sorry_lines=[1]),
                         _lemma("s", 4, "rests_on_sorry", sorry_lines=[5])])
    (line,) = [a for a in _advice(body) if a.startswith("A proof was found for line(s) [5]")]
    assert "Prove those first" in line and "this job proved" not in line


def test_both_kinds_in_one_job_get_both_lines():
    body = _body([_row(5, "rests_on_sorry", rests_on=["x", "bad"], reason="it rests on x, bad")],
                 lemmas=[_lemma("x", 1, "proved"), _lemma("bad", 2, "rests_on_sorry", sorry_lines=[2]),
                         _lemma("s", 4, "rests_on_sorry", sorry_lines=[5])])
    text = " ".join(_advice(body))
    assert "this job proved x" in text and "bad, which still contain(s) sorry" in text


# ---- item 10, MCPREC8-10: two key lines with no test that failed -------------------------------------


def test_a_memory_ended_job_with_lemmas_null_has_one_memory_line() -> None:
    """A5-l12: the lemma line already words the memory end, so the job's memory-stop line is not
    added a second time."""
    from tests.test_round2_fixes6_mcp_a5 import _advice, _body, _row  # pylint: disable=import-outside-toplevel
    body = _body([_row(3, "proved")], lemmas=None, final_status="not_run", cause="memory_error",
                 stopped_by="memory_error")
    advice = _advice(body)
    assert sum("memory" in a and "isabelle_memory_status" in a for a in advice) == 1, advice


def test_a_clean_suggestion_that_begins_as_a_resting_one_stays_offered() -> None:
    """P-5: `by simp_all` is clean; `by simp` rests on sorry and is a prefix of it. Only the resting
    one leaves the printed lists: the match is exact, never a prefix."""
    from mcp_servers.common import proof_search  # pylint: disable=import-outside-toplevel
    body = {"suggestions": ["by simp", "by simp_all"],
            "results": ["Try this: by simp (3 ms)", "Try this: by simp_all (4 ms)"],
            "rests_on_sorry": [{"method": "by simp", "lemmas": ["bad"], "reason": "rests on bad"}]}
    out = proof_search.sledgehammer_answer(body)
    assert out["suggestions"] == ["by simp_all"]
    assert out["results"] == ["Try this: by simp_all (4 ms)"]


# ---- item 10, MCPREC8-4 / MCPREC8-5: `lemmas: null` worded by the status; no "call again" after a memory end


def test_lemmas_null_after_a_load_that_ran_does_not_say_it_did_not_run() -> None:
    from tests.test_round2_fixes6_mcp_a5 import _advice, _body, _row  # pylint: disable=import-outside-toplevel
    ran = _advice(_body([_row(3, "proved")], lemmas=None, final_status="confirmed", cause="late_proof"))
    (line,) = [a for a in ran if a.startswith("The lemmas of patched_text were not checked")]
    assert "did not run" not in line and "gave no lemma verdict" in line
    not_run = _advice(_body([_row(3, "proved")], lemmas=None, final_status="not_run", cause="max_total_s"))
    (line,) = [a for a in not_run if a.startswith("The lemmas of patched_text were not checked")]
    assert "did not run" in line


def test_no_lemma_or_blocked_row_line_says_call_again_after_a_memory_end() -> None:
    from tests.test_round2_fixes6_mcp_a5 import _advice, _body, _lemma, _row  # pylint: disable=import-outside-toplevel
    rows = [_row(3, "proved"), _row(7, "rests_on_sorry", rests_on=["h"], cut_by="memory_error")]
    lemmas = [_lemma("a", 2, "rests_on_sorry", sorry_lines=[9]),
              _lemma("b", 5, "cannot_be_read", cause="failed_proof", error="Failed to finish proof"),
              _lemma(None, 8, "cannot_be_read", cause="unnamed", error="no fact")]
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
    from server.app.services.fill_ends import CheckCause  # pylint: disable=import-outside-toplevel
    from server.app.automation.sledgehammer_results import SH_PROVED  # pylint: disable=import-outside-toplevel
    assert (fa.PROVED, fa.RESTS_ON_SORRY, fa.CANNOT_BE_READ) == (
        fill_lemmas.PROVED, fill_lemmas.RESTS, fill_lemmas.UNREADABLE)
    assert (fa.FAILED_PROOF, fa.UNNAMED, fa.READ_FAILED) == (
        fill_lemmas.FAILED_PROOF, fill_lemmas.UNNAMED, fill_lemmas.READ_FAILED)
    assert (fa.PROVED, fa.RESTS_ON_SORRY) == (SH_PROVED, fill_checks.OUTCOME_RESTS_ON_SORRY)
    assert (fa.MEMORY_ERROR, fa.MEMORY_CRITICAL, fa.BUDGET) == (
        CheckCause.MEMORY_ERROR.value, CheckCause.MEMORY_CRITICAL.value, CheckCause.MAX_TOTAL_S.value)


def test_a_lemma_verdict_the_mcp_does_not_know_gets_a_plain_line() -> None:
    from tests.test_round2_fixes6_mcp_a5 import _advice, _body, _lemma, _row  # pylint: disable=import-outside-toplevel
    advice = _advice(_body([_row(3, "proved")], lemmas=[_lemma("q", 4, "some_new_word")]))
    assert [a for a in advice if "`q` (line 4)" in a and "some_new_word" in a], advice
