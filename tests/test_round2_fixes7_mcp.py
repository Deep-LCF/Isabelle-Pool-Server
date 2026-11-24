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
