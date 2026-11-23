"""Interactive ``apply`` suggestions are checked like ``by`` (third fix round A2; SORRY4-2; owner,
2026-11-23, Q3 = (a)).

The reviewer's scratch tests (``r4audit_SORRY/snap/tests/test_r4audit_sorry.py``
``test_sorry4_2…``, ``test_sorry4_2b…``), copied here and inverted. What REPL.ML answers is in
the offline record (``tests/fixtures/fill_check_walk.txt``): a last ``apply`` and ``prefer i
apply`` are checked on their subgoal; an assumption is named as one. The routes answer a check
that could not run apart from a proof that rests on sorry, with a ``retry`` other than ``safe``.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from server.app.services import success_checker as sc
from tests.test_fill_check_walk import _record

#: what REPL.ML's tip query answers now for a clean ``apply`` suggestion (a goal with two subgoals)
APPLY_CLEAN = ["cvc5: Try this: apply (simp add: foo) (0.4 ms)", "outcome=some", "method=apply (simp add: foo)"]
#: a suggestion whose check could not run (the reviewer's APPLY_LINES, as a `qed <method>` is)
UNCHECKED = ["cvc5: Try this: proof - qed simp (0.4 ms)", "outcome=some",
             "unchecked=cannot check a proof that ends with `qed <method>`\tproof - qed simp"]
#: a proof that uses an obtained fact: REPL.ML names it as an assumption now
ASSUME_LINES = ["Try this: using p by simp (0.2 ms)", "outcome=some", "rests_on_sorry=assumption p\tusing p by simp"]


def _both_routes(lines: List[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel
    from server.app.dependencies import get_session_manager  # pylint: disable=import-outside-toplevel
    from server.app.main import app  # pylint: disable=import-outside-toplevel
    from tests import test_fill_stage1a as t1  # pylint: disable=import-outside-toplevel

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
    """REPL.ML (the record): a last ``apply`` and ``prefer 2 apply`` are checked on their
    subgoal; one that rests on a ``[simp]`` sorry lemma names it; the fill job's check, which must
    close the goal, still refuses a last ``apply``."""
    rec = _record()
    assert rec["tip apply on the first of two subgoals"] == ""  # clean
    assert rec["tip prefer 2 apply"] == ""
    assert rec["tip apply resting on a simp sorry lemma"] == "Scratch.bad"
    assert rec["checked apply suggestions on two subgoals"].startswith(
        "rests_on_sorry=bad\tapply simp | clean=\tprefer 2 apply simp")
    assert rec["fill: a last apply is not a closed proof"].endswith(
        'error=cannot check a proof that ends with "apply"')
    # the sledgehammer query itself, with try0's simp as its only prover (no solver; the live
    # test's premise): an `apply` suggestion is offered, or named with the sorry lemma it uses
    assert rec["hammer simp only, two subgoals"] == "outcome=some | method=apply simp"
    assert rec["hammer simp only, two subgoals, a simp sorry lemma"].startswith(
        "outcome=some | rests_on_sorry=bad\tapply simp")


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


def test_sorry4_2b_an_assumption_is_named_as_an_assumption() -> None:
    """The known limit (an assumption at an obtain-sorry's level): the interactive answer names
    ``p`` as an assumption whose block rests on sorry, not as a lemma that "still contains sorry"."""
    assert _record()["checked an obtained fact is named as an assumption"] == "rests_on_sorry=assumption hk\tby blast"
    assert sc.classify_sledgehammer(ASSUME_LINES) == ("rests_on_sorry", None)
    resting = sc.sledgehammer_resting(ASSUME_LINES)
    assert resting[0]["assumptions"] == ["p"] and resting[0]["lemmas"] == []
    msg = sc.resting_error(resting)
    assert "uses the assumption p, whose proof block rests on sorry" in msg
    assert "p, which still contains sorry" not in msg
    assert sc.sledgehammer_fields(ASSUME_LINES)[0] == []  # not offered
