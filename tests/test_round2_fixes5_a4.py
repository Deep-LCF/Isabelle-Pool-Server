"""The fill job's Lows of the fifth fix round (A4): FILL6-2, FILL6-3, FILL6-4, RV6-2, and the test
gaps A1-m4, A2-m3, A2-m5, A5-m3, A6-m1 the reviewer's mutants showed
(``claude-work/2026-11-24-review-round2-fixes4/FILL.md``; scratch tests
``r6audit_FILL/test_fill_r6.py``, inverted here).
"""
from __future__ import annotations

from server.app.services import fill_sorries as fs
from tests import test_isolation_round as tir

C = tir._cmd  # pylint: disable=protected-access


# --- FILL6-2: per_subgoal masks only the rows that are not proved after a proof was found ---------


def _two_subgoal_job(status: str, outcome: str) -> fs.FillJob:
    job = fs.FillJob(session_id="s", text='lemma a: "A & B" sorry\n', timeout_s=5, max_total_s=60.0,
                     provers="", targets=fs.extract_targets([C(0, "lemma", 1), C(1, "sorry", 1, 18)]))
    row = job.results[0]
    row.subgoals, row.outcome = 2, outcome
    row.per_subgoal = [fs.StepResult(1, "proved", "by simp", ms=10)]
    job.status = status
    return job


def test_fill6_2_a_running_targets_proved_subgoal_keeps_its_method() -> None:
    row = _two_subgoal_job("running", fs.OUTCOME_SKIPPED).to_dict()["results"][0]
    assert row["outcome"] == "pending"
    assert row["per_subgoal"] == [{"i": 1, "outcome": "proved", "method": "by simp", "ms": 10}]


def test_fill6_2b_a_cancelled_targets_proved_subgoal_keeps_its_method() -> None:
    job = _two_subgoal_job("cancelled", fs.OUTCOME_SKIPPED)
    job.results[0].reason = "cancelled before this sorry was tried"
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "skipped"
    assert row["per_subgoal"] == [{"i": 1, "outcome": "proved", "method": "by simp", "ms": 10}]


def test_fill6_2_control_a_row_not_proved_after_a_proof_was_found_still_masks_it() -> None:
    for outcome in ("rests_on_sorry", "error"):
        row = _two_subgoal_job("done", outcome).to_dict()["results"][0]
        assert row["per_subgoal"] == [{"i": 1, "outcome": outcome, "method": None, "ms": 10}], outcome
