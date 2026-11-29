"""Third fix round A2 (SORRY4-2; owner, 2026-11-23, Q3 = (a)), live: on a goal with two subgoals
Sledgehammer suggests ``apply …`` (Isabelle2026 sledgehammer_proof_methods.ML:230-232); the
interactive check now checks it on its subgoal as a ``by``: a clean one is a success and
pasteable, one that rests on a ``[simp]`` sorry lemma is not offered and names the lemma, with
``retry: change_input``.

Light: the main server, one HOL session, no build, and no solver: ``sledgehammer_params
[provers = "simp"]`` leaves try0's ``simp`` as Sledgehammer's only prover (Isabelle2026 schedules
try0's methods as provers, sledgehammer.ML:409-418; the offline record holds the same query's
answer in every mode, ``tests/fixtures/sorry_check_record.txt`` "hammer simp only, two subgoals,
…"). Design A (CONTRACT §4): a suggestion is offered unless its own closed theorem holds
`skip_proof`; a resting one is listed as {method, lemmas, reason}. Mode-neutral; run in both
passes.
"""

from __future__ import annotations

import pytest

from .support import Api


@pytest.mark.both_modes
def test_a2_an_apply_suggestion_on_two_subgoals_is_checked(api: Api) -> None:
    with api.session(label="live-a2-apply") as s:
        s.enter("Sh_Apply")
        assert s.command('sledgehammer_params [provers = "simp"]').get("success") is True
        assert s.command('lemma ap: "rev [] = ([]::nat list) & True"').get("success") is True
        assert s.command("apply (rule conjI)").get("success") is True
        clean = s.sledgehammer(timeout_s=10).json()
        print(
            f"\nclean: outcome={clean.get('outcome')} method={clean.get('method')!r} "
            f"retry={clean.get('retry')}"
        )
        assert clean["success"] is True and clean["outcome"] == "proved", clean
        assert str(clean["method"]).startswith("apply"), clean
        assert clean["rests_on_sorry"] == [] and clean["retry"] is None, clean
        assert s.command(clean["method"]).get("success") is True  # pasteable: one subgoal is left
        s.command("oops")

        assert s.command('consts f :: "nat => nat"').get("success") is True
        assert s.command('lemma bad [simp]: "f x = 0" sorry').get("success") is True
        assert s.command('lemma ap2: "f 3 = 0 & True"').get("success") is True
        assert s.command("apply (rule conjI)").get("success") is True
        resting = s.sledgehammer(timeout_s=10).json()
        print(
            f"resting: outcome={resting.get('outcome')} "
            f"rests_on_sorry={resting.get('rests_on_sorry')} "
            f"retry={resting.get('retry')}"
        )
        assert resting["success"] is False and resting["outcome"] == "rests_on_sorry", resting
        # A5's contract: the resting proof's own "Try this:" line leaves the printed lists;
        # Sledgehammer's other lines ("Done") stay and carry no proof; the status line of simp, a
        # proof method run as a prover ("simp found a proof..."), names the method: not shown (R-1)
        shown = "\n".join([*resting["suggestions"], resting.get("raw_output") or ""])
        assert "Try this" not in shown and "apply simp" not in shown, resting
        assert "simp found" not in shown, resting
        assert resting["method"] is None, resting
        row = resting["rests_on_sorry"][0]
        assert str(row["method"]).startswith("apply") and row["lemmas"] == ["bad"], resting
        assert set(row) == {"method", "lemmas", "reason"} and "may_rest_on" not in resting, resting
        assert (resting["state"], resting["retry"]) == ("unchanged", "change_input"), resting
        s.command("oops")
