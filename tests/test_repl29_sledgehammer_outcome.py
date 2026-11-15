"""REPL-29 (I-4 part b, decision D14; owner O4): sledgehammer answers carry Sledgehammer's own
outcome and method (structured lines from REPL.ML); the text is only a fallback. A proof whose
preplay timed out is found, flagged, and its method is clean, so the fill job patches it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.services.fill_sorries import _split_method
from server.app.services.success_checker import (
    SH_NONE,
    SH_PROVED,
    SH_TIMEOUT,
    classify_sledgehammer,
    sledgehammer_fields,
)

D14 = (Path(__file__).resolve().parents[1] / "claude-work/2026-11-15-research-decision-evaluations"
       / "d14_sledgehammer_text_check.json")


@pytest.mark.skipif(not D14.exists(), reason="the D14 evaluation's sample lives in claude-work (local)")
def test_the_text_fallback_on_the_d14_sample_is_unchanged() -> None:
    for row in json.loads(D14.read_text())["rows"]:
        outcome, method = classify_sledgehammer(row["lines"])
        assert outcome == row["ips_outcome"], row["case"]
        assert method == row["ips_method"], row["case"]


def test_the_structured_lines_win_over_the_text() -> None:
    lines = ["Try this: by (metis foo) (> 1.0 s, timed out)", "Done",
             "outcome=some", "method=by (metis foo)", "preplay=timed_out"]
    outcome, method = classify_sledgehammer(lines)
    assert outcome == SH_PROVED and method == "by (metis foo)"
    shown, fields = sledgehammer_fields(lines)
    assert shown == lines[:2] and fields["preplay"] == "timed_out"
    assert _split_method(method) is not None  # the fill job can patch it


def test_sledgehammers_own_none_and_timeout() -> None:
    assert classify_sledgehammer(["No proof found", "Timed out", "outcome=none"]) == (SH_NONE, None)
    assert classify_sledgehammer(["outcome=timeout"]) == (SH_TIMEOUT, None)
    assert classify_sledgehammer(["outcome=unknown"])[0] == SH_NONE


def test_a_found_proof_without_a_method_line_falls_back_to_the_text() -> None:
    lines = ["Try this: by simp (0.4 ms)", "outcome=some"]
    assert classify_sledgehammer(lines) == (SH_PROVED, "by simp")
