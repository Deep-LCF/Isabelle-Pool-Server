"""A found proof's verdict, design A (``sorry_check/fill_checks.py``): Isabelle accepts it at its place
and its own closed theorem holds no ``skip_proof`` (proved), else it rests on sorry and names what
the walk names, or the answer could not be read; another oracle is a proof that names it."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from server.app.sorry_check import fill_checks, fill_lemmas  # noqa: E402

from tests.fill.test_fill_row_model import clean, sorried
from tests.fill.test_fill_row_model import NONE, Sess, clean, run_job, sorried  # noqa: E402


# The seventh round (round 2): the replacement round's re-audit findings, fixed test first
# (`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
# build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`).

ROOT = Path(__file__).resolve().parents[2]


def test_the_skip_proof_commands_are_ips_stricts_one_list() -> None:
    """One source: the Python set equals IPS_Strict.ML's `cheat_commands` (the strict mode's list
    of Isabelle's skip-proof commands), read from the ML file."""
    src = (ROOT / "server/repl/src/ml/IPS_Strict.ML").read_text(encoding="utf-8")
    m = re.search(r"val cheat_commands = \[(.*?)\];", src)
    assert m is not None
    ml = re.findall(r'"([^"]*)"', m.group(1))
    assert set(ml) == set(fill_lemmas.SKIP_PROOF_COMMANDS)


def test_a_step_resting_on_eval_is_proved_and_names_the_oracle() -> None:
    """`by eval` (permissive mode): Isabelle accepts it and records the oracle; the row is proved,
    the oracle named (owner D3). skip_proof still refuses."""
    v = fill_checks.step_verdict(clean(oracles=["Code_Evaluation.holds_by_evaluation"]))
    assert v.proved and v.outcome == "proved"
    assert v.oracles == ["Code_Evaluation.holds_by_evaluation"]
    both = fill_checks.step_verdict(
        clean(skip_proof=True, oracles=["skip_proof", "eval"], rests_on=["bad"])
    )
    assert not both.proved and both.outcome == "rests_on_sorry"


# ---- item 10, ROW8-4: the two row reasons read once ----------------------------------------------


def test_a_row_that_could_not_be_read_says_could_not_be_read_once() -> None:
    v = fill_checks.step_verdict(
        {
            "checked": False,
            "skip_proof": False,
            "oracles": [],
            "rests_on": [],
            "error": "could not be read: Failed to finish proof",
        }
    )
    assert v.why == "could not be read: Failed to finish proof"
    other = fill_checks.step_verdict({"checked": False, "error": "the check timed out"})
    assert other.why == "could not be checked for sorry (the check timed out)"


def test_one_sorry_oracle_name() -> None:
    from server.app.strict import strict_steps  # pylint: disable=import-outside-toplevel

    assert fill_checks.SORRY_ORACLE is strict_steps.SORRY_ORACLE


def test_l9_a_reply_that_is_not_complete_is_read_as_not_complete() -> None:
    class _S:
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

        def fact_records(self, _budget: float) -> Any:
            return {"ok": True, "complete": False, "facts": [], "statements": []}

    assert fill_lemmas.lemma_records(_S()).complete is False


def test_c2_an_answer_that_says_not_checked_is_no_verdict() -> None:
    v = fill_checks.step_verdict(
        {"checked": False, "skip_proof": False, "oracles": [], "rests_on": []}
    )
    assert not v.proved and v.outcome == "error"


# The row model under design A (round 2 fixes6 A3; owner, 2026-11-24, "Adapte A"; CONTRACT §1, §3).
#
# A row's verdict is its step's: the found proof is proved when Isabelle accepts it at its place and
# its own closed theorem holds no oracle (the check's JSON, CONTRACT §1, parsed once in
# ``fill_checks.step_verdict``). No row waits on another row: a proof that uses another target of the
# job reads ``rests_on_sorry`` (that target still has ``sorry`` in the job's document). The final load
# of ``patched_text`` re-reads no row; it says whether Isabelle accepts each kept proof where it now
# stands (``confirmed``), and drops one it rejects, with Isabelle's error. Removed from every row:
# ``depends_on``, ``may_rest_on``, ``lemma_rests_on``, ``final_check_refused``, the ``awaiting_check``
# outcome and candidates.

# --- the step verdict: one parse of the check's answer (CONTRACT §1) -------------------------------


def test_a_proof_isabelle_accepts_with_no_oracle_is_proved() -> None:
    v = fill_checks.step_verdict(clean())
    assert v.proved and v.outcome == "proved" and v.rests_on == []


def test_skip_proof_is_rests_on_sorry_and_names_the_sorried_theorems() -> None:
    v = fill_checks.step_verdict(sorried("bad", "Foo.lem"))
    assert not v.proved and v.outcome == "rests_on_sorry" and v.rests_on == ["Foo.lem", "bad"]
    assert "bad" in v.why and "Foo.lem" in v.why


def test_skip_proof_with_no_name_says_the_walk_cannot_name_it() -> None:
    v = fill_checks.step_verdict(sorried())
    assert v.outcome == "rests_on_sorry" and v.rests_on == []
    assert (
        "a sorry that Isabelle's record cannot name" in v.why
        and "which still contains" not in v.why
    )  # ROW8-4


def test_another_oracle_is_a_proof_that_names_it() -> None:
    """Owner D3 (seventh round): Isabelle accepts it; the verdict names the oracle."""
    v = fill_checks.step_verdict(clean(oracles=["Code_Evaluation.eval"]))
    assert v.proved and v.outcome == "proved" and v.oracles == ["Code_Evaluation.eval"]


def test_an_error_is_not_proved_and_keeps_isabelles_line() -> None:
    v = fill_checks.step_verdict(
        {
            "checked": False,
            "skip_proof": False,
            "oracles": [],
            "rests_on": [],
            "error": "could not be read: Failed to finish proof",
        }
    )
    assert (
        not v.proved
        and v.outcome == "error"
        and "could not be read: Failed to finish proof" in v.why
    )


def test_an_answer_without_the_q1_fields_is_no_proof() -> None:
    """Fail closed: an answer that does not say ``skip_proof`` (an older backend) is not a verdict."""
    for answer in ({"checked": True, "sorry": [], "proves": []}, None, "x", {"checked": True}):
        v = fill_checks.step_verdict(answer)
        assert not v.proved and v.outcome == "error"
