"""R-1 (fourth fix round A6; the reviewer's Low on the third round's A5): for a suggestion that
rests on sorry, Sledgehammer's status line of that prover is not shown either when the prover is a
proof method.

Isabelle2026 schedules try0's methods as provers (sledgehammer.ML:409-418: a name that
``Try0.get_proof_method`` knows is a tactic prover). Such a prover prints "<prover> found a
proof..." (sledgehammer.ML:563-565) and "<prover>: Try this: <its method>" (:374-377,
sledgehammer_proof_methods.ML:248-253), or "<prover>: Duplicate proof" when another prover printed
the same line first (:587-592). A5 removed the "Try this:" line of a proof that rests on sorry,
but "simp found a proof..." still told the agent which method works. The rule: a status line of
a prover whose name is the method of a suggestion that rests on sorry (or could not be checked)
is left out: such a line names the method. An ATP's line names only the prover and stays.
"""
from __future__ import annotations

from typing import List

from server.app.automation import sledgehammer_results as sc
from tests.test_round2_fixes3_a2 import _both_routes

RESTING_SIMP = ["simp found a proof...", "simp: Try this: apply simp (0.4 ms)", "Done",
                "outcome=some", "rests_on_sorry=bad\tapply simp"]


def _shown(lines: List[str]) -> List[str]:
    return [str(s) for s in sc.sledgehammer_fields(lines)[0]]


def test_r1_a_tactic_prover_s_status_line_is_not_shown_for_its_resting_proof() -> None:
    assert _shown(RESTING_SIMP) == ["Done"]
    tip, at = _both_routes(RESTING_SIMP)
    for body, shown in ((tip, tip["suggestions"]), (at, at["results"])):
        assert all("simp" not in s for s in shown), body
    assert "simp" not in tip["raw_output"], tip
    assert tip["rests_on_sorry"][0]["method"] == "apply simp"  # still named where it belongs


def test_r1_a_duplicate_line_of_a_method_prover_is_not_shown_either() -> None:
    """An ATP printed the resting line first; simp, a method, found the same proof."""
    lines = ["cvc5 found a proof...", "cvc5: Try this: by simp (1 ms)", "simp found a proof...",
             "simp: Duplicate proof", "Done", "outcome=some", "rests_on_sorry=bad\tby simp"]
    assert _shown(lines) == ["cvc5 found a proof...", "Done"]


def test_r1_an_atp_s_status_line_stays_and_a_clean_proof_keeps_its_lines() -> None:
    atp = ["cvc5 found a proof...", "cvc5: Try this: by (metis bad) (12 ms)", "outcome=some",
           "rests_on_sorry=bad\tby (metis bad)"]
    assert _shown(atp) == ["cvc5 found a proof..."]
    clean = ["simp found a proof...", "simp: Try this: by simp (0.4 ms)", "Done", "outcome=some",
             "method=by simp"]
    assert _shown(clean) == ["simp found a proof...", "simp: Try this: by simp (0.4 ms)", "Done"]
    # a clean simp proof and a resting one with the same method: the clean line stays
    both = ["simp found a proof...", "simp: Try this: by simp (0.4 ms)",
            "simp: Try this: by (simp add: bad) (0.5 ms)", "outcome=some", "method=by simp",
            "rests_on_sorry=bad\tby (simp add: bad)"]
    assert "simp: Try this: by simp (0.4 ms)" in _shown(both)
    assert all("add: bad" not in s for s in _shown(both))


def test_r1_a_method_with_arguments_names_its_prover_too() -> None:
    """try0 prints a method with its facts in parentheses: the method is the word after them."""
    lines = ["simp found a proof...", "simp: Try this: by (simp add: bad) (1 ms)", "outcome=some",
             "rests_on_sorry=bad\tby (simp add: bad)"]
    assert _shown(lines) == []
    prefer = ["force found a proof...", "force: Try this: using bad prefer 2 apply (force simp: x) (3 ms)",
              "outcome=some", "rests_on_sorry=bad\tusing bad prefer 2 apply (force simp: x)"]
    assert _shown(prefer) == []


def test_r1_an_unchecked_method_prover_s_status_line_is_not_shown() -> None:
    lines = ["auto found a proof...", "auto: Try this: by auto (2 ms)", "outcome=some",
             "unchecked=no time was left to check it\tby auto"]
    assert _shown(lines) == []
