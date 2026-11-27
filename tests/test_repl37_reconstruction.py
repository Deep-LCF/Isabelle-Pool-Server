"""REPL-37 (round 3, U6; IR-7, IR-13e): a Sledgehammer proof whose one-line reconstruction
failed is not `proved`. Sledgehammer returns `SH_Some` whatever the preplay result (I26
HOL/Tools/Sledgehammer/sledgehammer.ML:277), and a failed preplay prints "One-line proof
reconstruction failed:" with no sendback (sledgehammer_proof_methods.ML:255-264), so
IPS_Text.outcome_lines reports `outcome=some` with no `method=` line. Before the fix
`/sledgehammer` answered success with nothing to paste, and the fill job's Isar retry never ran."""

from __future__ import annotations

from pathlib import Path

from server.app.fill.fill_stages import needs_isar_retry
from server.app.automation.sledgehammer_results import SH_NONE, SH_PROVED, classify_sledgehammer

TEXT_ML = Path(__file__).resolve().parents[1] / "server/repl/src/ml/IPS_Text.ML"

FAILED = ["Proof found...", "cvc5: One-line proof reconstruction failed: by (metis foo bar)",
          "outcome=some"]


def test_reconstruction_failed_is_none_with_no_method() -> None:
    assert classify_sledgehammer(FAILED) == (SH_NONE, None)


def test_the_fill_jobs_isar_retry_runs_on_it() -> None:
    assert needs_isar_retry(FAILED[:2])


def test_a_found_proof_with_a_method_stays_proved() -> None:
    lines = ["Try this: by (metis foo) (12 ms)", "outcome=some", "method=by (metis foo)"]
    assert classify_sledgehammer(lines) == (SH_PROVED, "by (metis foo)")


def test_one_prover_failed_another_found() -> None:
    lines = ["cvc5: One-line proof reconstruction failed: by (metis a)",
             "zipperposition: Try this: by (metis b) (4 ms)", "outcome=some", "method=by (metis b)"]
    assert classify_sledgehammer(lines) == (SH_PROVED, "by (metis b)")


def test_the_preplay_flag_reads_the_reported_methods_own_line() -> None:
    """IR-13e rests on the code (no live input reproduces it): IPS_Text.outcome_lines sets
    `preplay=timed_out` from the first "Try this:" line that carries the reported method,
    not from any timed-out line."""
    ml = TEXT_ML.read_text(encoding="utf-8")
    body = ml[ml.index("fun outcome_lines"):ml.index("\nend;", ml.index("fun outcome_lines"))]
    assert "find_first" in body and "String.isSubstring m l" in body, body
