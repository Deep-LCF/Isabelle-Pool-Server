"""Each interactive Sledgehammer suggestion is checked as a fill row is (design A): only a proof whose
own theorem holds no ``skip_proof`` is a success; the others are listed apart with the lemmas they
rest on; an ``apply`` suggestion is checked on its subgoal; a check that could not run is said
apart."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from server.app.automation import sledgehammer_results as sc

from tests.sorry_check.test_sorry_check_record import WORKER, answers


# Interactive ``apply`` suggestions are checked like ``by`` (third fix round A2; SORRY4-2; owner,
# 2026-11-23, Q3 = (a)).
#
# The reviewer's scratch tests (``r4audit_SORRY/snap/tests/test_r4audit_sorry.py``
# ``test_sorry4_2…``), copied here and inverted. What the ML side answers is in the offline record
# (``tests/fixtures/sorry_check_record.txt``, design A): a last ``apply`` and ``prefer i apply`` are
# checked on their subgoal. The routes answer a check that could not run apart from a proof that
# rests on sorry, with a ``retry`` other than ``safe``.

#: what the tip query (IPS_Sledgehammer.ML) answers now for a clean ``apply`` suggestion (a goal
#: with two subgoals)
APPLY_CLEAN = ["cvc5: Try this: apply (simp add: foo) (0.4 ms)", "outcome=some", "method=apply (simp add: foo)"]


#: a suggestion whose check could not run (the reviewer's APPLY_LINES, as a `qed <method>` is)
UNCHECKED = ["cvc5: Try this: proof - qed simp (0.4 ms)", "outcome=some",
             "unchecked=cannot check a proof that ends with `qed <method>`\tproof - qed simp"]


#: a proof whose own theorem holds skip_proof that the walk cannot name (design A: no names)
UNNAMED_LINES = ["Try this: using p by simp (0.2 ms)", "outcome=some", "rests_on_sorry=\tusing p by simp"]


def _both_routes(lines: List[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel
    from server.app.api.v1.deps import get_session_manager  # pylint: disable=import-outside-toplevel
    from server.app.main import app  # pylint: disable=import-outside-toplevel
    from tests.automation import test_sledgehammer_results as t1  # pylint: disable=import-outside-toplevel

    app.dependency_overrides[get_session_manager] = lambda: t1._Manager(  # pylint: disable=protected-access
        t1._Session(lines, at={"found": True, "results": list(lines)}))  # pylint: disable=protected-access
    try:
        client = TestClient(app, raise_server_exceptions=False)
        tip = client.post(f"/api/v1/sessions/{t1.SID}/sledgehammer", json={"timeout_s": 5},
                          headers=t1.LEASE).json()
        at = client.post(f"/api/v1/sessions/{t1.SID}/sledgehammer_at",
                         json={"line": 3, "subgoal": 1, "timeout_s": 5}, headers=t1.LEASE).json()
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    return tip, at


def test_sorry4_2_the_walk_checks_apply_and_prefer_apply_suggestions() -> None:
    """IPS_Sorry_Check.ML (the record, design A, the server's mode): a last ``apply`` and
    ``prefer 2 apply`` are checked on their subgoal; one that rests on a ``[simp]`` sorry lemma
    names it; one that does not close its subgoal is unchecked with Isabelle's line."""
    checked = answers("checked")["two subgoals: apply, prefer 2 apply, a method that fails"][WORKER]
    assert checked == ("rests_on_sorry=bad apply simp | clean= prefer 2 apply simp"
                       " | unchecked=Failed to apply proof method: apply (rule TrueI)")
    # the sledgehammer query itself, with try0's simp as its only prover (no solver; the live
    # test's premise): an `apply` suggestion is offered, or named with the sorry lemma it uses
    hammer = answers("hammer")
    assert hammer["simp only, two subgoals"][WORKER] == "outcome=some | method=apply simp"
    assert hammer["simp only, two subgoals, a simp sorry lemma"][WORKER].startswith(
        "outcome=some | rests_on_sorry=bad apply simp")
    # a fill row must close its host's goal: a found proof that does not is not checked
    assert answers("row")["a found proof that does not close its goal"][WORKER].startswith("checked=0")


def test_sorry4_2_a_clean_apply_suggestion_is_a_success_in_both_routes() -> None:
    tip, at = _both_routes(APPLY_CLEAN)
    assert tip["success"] is True and tip["outcome"] == "proved" and tip["method"] == "apply (simp add: foo)"
    assert tip["suggestions"] == [APPLY_CLEAN[0]] and tip["retry"] is None
    assert at["found"] is True and at["results"] == [APPLY_CLEAN[0]] and at["retry"] is None


def test_sorry4_2_a_check_that_could_not_run_is_answered_apart_and_never_safe() -> None:
    """A suggestion whose check could not run: no success, not offered, said apart from "rests
    on sorry", and the retry is not ``safe`` (the same call meets the same refusal)."""
    tip, at = _both_routes(UNCHECKED)
    assert tip["success"] is False and tip["outcome"] == "error" and tip["suggestions"] == []
    assert (tip["state"], tip["retry"]) == ("unchanged", "unknown")
    assert "could not be checked" in tip["error"] and "still contains sorry" not in tip["error"]
    assert tip["rests_on_sorry"][0]["lemmas"] == [] and tip["rests_on_sorry"][0]["reason"]
    assert at["found"] is False and at["results"] == [] and (at["state"], at["retry"]) == ("unchanged", "unknown")


def test_a2_proofs_resting_on_sorry_and_unchecked_ones_are_named_each() -> None:
    lines = ["Try this: by (simp add: bad) (1 ms)", "outcome=some", "rests_on_sorry=bad\tby (simp add: bad)",
             "unchecked=no time was left to check it\tby blast"]
    tip, at = _both_routes(lines)
    assert tip["outcome"] == "rests_on_sorry" and tip["retry"] == "unknown"
    assert "bad, which still contains sorry" in tip["error"] and "1 proof(s) found could not be checked" in tip["error"]
    assert at["retry"] == "unknown"
    resting_only = ["Try this: by (simp add: bad) (1 ms)", "outcome=some", "rests_on_sorry=bad\tby (simp add: bad)"]
    tip2, at2 = _both_routes(resting_only)
    assert tip2["retry"] == at2["retry"] == "change_input" and "could not be checked" not in tip2["error"]


def test_design_a_an_assumption_is_no_theorem_and_an_unnamed_sorry_still_rests() -> None:
    """Design A (owner, 2026-11-24; CONTRACT §4): an obtained fact is an assumption, no theorem of
    the suggestion's own closed theorem, so a suggestion that uses it is offered (the new record);
    a suggestion whose theorem holds skip_proof that the walk cannot name still rests on sorry."""
    assert answers("checked")["an obtained fact used"][WORKER] == "clean= using hk by blast | clean= by blast"
    assert sc.classify_sledgehammer(UNNAMED_LINES) == ("rests_on_sorry", None)
    resting = sc.sledgehammer_resting(UNNAMED_LINES)
    assert resting == [{"method": "using p by simp", "lemmas": [], "reason": None}] and sc.rests(resting[0])
    msg = sc.resting_error(resting)
    assert "a sorry that the walk of its theorem cannot name" in msg and "could not be checked" not in msg
    assert sc.resting_retry(resting) == "change_input"
    assert sc.sledgehammer_fields(UNNAMED_LINES)[0] == []  # not offered
