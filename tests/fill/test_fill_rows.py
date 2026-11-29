"""A fill job's rows (``fill/fill_results.py``, design A): each target's outcome, method, reason and
fields, as the step's own check and the final load leave them."""

from __future__ import annotations

from types import SimpleNamespace  # noqa: E402

from server.app.fill import fill_final  # noqa: E402
from server.app.fill import fill_sorries as fs
from server.app.fill import fill_stages as st
from tests.fill import test_fill_isolation as tir  # noqa: E402
from tests.fill.test_fill_row_model import NONE, Sess, clean, run_job, sorried
from tests.fill.test_fill_row_model import cmd as rcmd
from tests.sorry_check.test_fill_lemmas import _ended_job

# The seventh round (round 2): the replacement round's re-audit findings, fixed test first
# (`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
# build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`).


def test_a_fill_row_resting_on_eval_is_proved_with_its_oracle_in_the_body() -> None:
    sess = Sess(
        {(0, "by eval"): clean(oracles=["Code_Evaluation.holds_by_evaluation"])},
        [{"success": True, "commands": [rcmd(0, "lemma", 1), rcmd(1, "by", 1, 14)]}],
        probes={0: dict(tir.ATOM, try0="by eval")},
        hammer=lambda *a: NONE,
    )
    job = run_job(
        sess,
        'lemma e: "(2::nat) + 2 = 4" sorry\n',
        [rcmd(0, "lemma", 1), rcmd(1, "sorry", 1, 29)],
        try0_s=1,
    )
    (row,) = job.to_dict()["results"]
    assert row["outcome"] == "proved", row
    assert row["oracles"] == ["Code_Evaluation.holds_by_evaluation"], row


def test_a_late_result_that_is_no_proof_changes_nothing() -> None:
    job = _ended_job()
    fill_final.after_end(
        job, SimpleNamespace(outcome="skipped", replacement=None, target=SimpleNamespace(line=2))
    )
    assert job.lemmas is not None and job.final_check["document_holds_patched_text"] is True
    assert job.final_check["cause"] is None


# The caller-reporting audit's round C3 (AUDIT.md): a fill job outlives its discarded session
# (G18); a lost session ends the job as an error, not as a cancellation, and says whose session
# it was (G19); every fill row has a reason (G30); a document load whose reset fails discards the
# session and says so (G21).


def test_g30_a_backend_step_error_is_the_row_s_reason() -> None:
    step = fs._classify_step({"found": False, "error": "no command with index 9"})  # pylint: disable=protected-access
    assert step.outcome == "error" and step.reason == "no command with index 9"


def test_g30_a_probe_that_did_not_run_says_so() -> None:
    result = SimpleNamespace(nitpick="", nitpick_text="")
    assert st._probe_not_run(result, "timeout") == {}  # pylint: disable=protected-access
    assert result.nitpick == "not_run" and "did not run (timeout)" in result.nitpick_text
