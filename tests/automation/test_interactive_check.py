"""Each interactive Sledgehammer suggestion is checked as a fill row is (design A): only a proof
whose own theorem holds no ``skip_proof`` is a success; the others are listed apart with the lemmas
they rest on; an ``apply`` suggestion is checked on its subgoal; a check that could not run is said
apart."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from server.app.automation import sledgehammer_results as sc  # noqa: E402
from tests.fill.test_fill_sorry_check import SLEDGEHAMMER_ML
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
APPLY_CLEAN = [
    "cvc5: Try this: apply (simp add: foo) (0.4 ms)",
    "outcome=some",
    "method=apply (simp add: foo)",
]


#: a suggestion whose check could not run (the reviewer's APPLY_LINES, as a `qed <method>` is)
UNCHECKED = [
    "cvc5: Try this: proof - qed simp (0.4 ms)",
    "outcome=some",
    "unchecked=cannot check a proof that ends with `qed <method>`\tproof - qed simp",
]


#: a proof whose own theorem holds skip_proof that the walk cannot name (design A: no names)
UNNAMED_LINES = [
    "Try this: using p by simp (0.2 ms)",
    "outcome=some",
    "rests_on_sorry=\tusing p by simp",
]


def _both_routes(lines: List[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel

    from server.app.api.v1.deps import get_session_manager  # pylint: disable=import-outside-toplevel
    from server.app.main import app  # pylint: disable=import-outside-toplevel
    from tests.automation import test_sledgehammer_results as t1  # pylint: disable=import-outside-toplevel

    app.dependency_overrides[get_session_manager] = lambda: t1._Manager(  # pylint: disable=protected-access
        t1._Session(lines, at={"found": True, "results": list(lines)})  # pylint: disable=protected-access
    )
    try:
        client = TestClient(app, raise_server_exceptions=False)
        tip = client.post(
            f"/api/v1/sessions/{t1.SID}/sledgehammer", json={"timeout_s": 5}, headers=t1.LEASE
        ).json()
        at = client.post(
            f"/api/v1/sessions/{t1.SID}/sledgehammer_at",
            json={"line": 3, "subgoal": 1, "timeout_s": 5},
            headers=t1.LEASE,
        ).json()
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    return tip, at


def test_sorry4_2_the_walk_checks_apply_and_prefer_apply_suggestions() -> None:
    """IPS_Sorry_Check.ML (the record, design A, the server's mode): a last ``apply`` and
    ``prefer 2 apply`` are checked on their subgoal; one that rests on a ``[simp]`` sorry lemma
    names it; one that does not close its subgoal is unchecked with Isabelle's line."""
    checked = answers("checked")["two subgoals: apply, prefer 2 apply, a method that fails"][WORKER]
    assert checked == (
        "rests_on_sorry=bad apply simp | clean= prefer 2 apply simp"
        " | unchecked=Failed to apply proof method: apply (rule TrueI)"
    )
    # the sledgehammer query itself, with try0's simp as its only prover (no solver; the live
    # test's premise): an `apply` suggestion is offered, or named with the sorry lemma it uses
    hammer = answers("hammer")
    assert hammer["simp only, two subgoals"][WORKER] == "outcome=some | method=apply simp"
    assert hammer["simp only, two subgoals, a simp sorry lemma"][WORKER].startswith(
        "outcome=some | rests_on_sorry=bad apply simp"
    )
    # a fill row must close its host's goal: a found proof that does not is not checked
    assert answers("row")["a found proof that does not close its goal"][WORKER].startswith(
        "checked=0"
    )


def test_sorry4_2_a_clean_apply_suggestion_is_a_success_in_both_routes() -> None:
    tip, at = _both_routes(APPLY_CLEAN)
    assert (
        tip["success"] is True
        and tip["outcome"] == "proved"
        and tip["method"] == "apply (simp add: foo)"
    )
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
    assert (
        at["found"] is False
        and at["results"] == []
        and (at["state"], at["retry"]) == ("unchanged", "unknown")
    )


def test_a2_proofs_resting_on_sorry_and_unchecked_ones_are_named_each() -> None:
    lines = [
        "Try this: by (simp add: bad) (1 ms)",
        "outcome=some",
        "rests_on_sorry=bad\tby (simp add: bad)",
        "unchecked=no time was left to check it\tby blast",
    ]
    tip, at = _both_routes(lines)
    assert tip["outcome"] == "rests_on_sorry" and tip["retry"] == "unknown"
    assert (
        "bad, which still contains sorry" in tip["error"]
        and "1 proof(s) found could not be checked" in tip["error"]
    )
    assert at["retry"] == "unknown"
    resting_only = [
        "Try this: by (simp add: bad) (1 ms)",
        "outcome=some",
        "rests_on_sorry=bad\tby (simp add: bad)",
    ]
    tip2, at2 = _both_routes(resting_only)
    assert (
        tip2["retry"] == at2["retry"] == "change_input"
        and "could not be checked" not in tip2["error"]
    )


def test_design_a_an_assumption_is_no_theorem_and_an_unnamed_sorry_still_rests() -> None:
    """Design A (owner, 2026-11-24; CONTRACT §4): an obtained fact is an assumption, no theorem of
    the suggestion's own closed theorem, so a suggestion that uses it is offered (the new record);
    a suggestion whose theorem holds skip_proof that the walk cannot name still rests on sorry."""
    assert (
        answers("checked")["an obtained fact used"][WORKER]
        == "clean= using hk by blast | clean= by blast"
    )
    assert sc.classify_sledgehammer(UNNAMED_LINES) == ("rests_on_sorry", None)
    resting = sc.sledgehammer_resting(UNNAMED_LINES)
    assert resting == [{"method": "using p by simp", "lemmas": [], "reason": None}] and sc.rests(
        resting[0]
    )
    msg = sc.resting_error(resting)
    assert (
        "a sorry that the walk of its theorem cannot name" in msg
        and "could not be checked" not in msg
    )
    assert sc.resting_retry(resting) == "change_input"
    assert sc.sledgehammer_fields(UNNAMED_LINES)[0] == []  # not offered


# FILL2-10 (round 2 fixes E4; owner, 2026-11-21: "a lemma should never be proven by some lemma
# that contains sorry"): the fill job checks every proof it finds against Isabelle's record of the
# theorem's dependencies before a row says ``proved``.
#
# Part 1, the plumbing: ``Session.fill_check_at_command`` asks the backend (Scala
# ``Document_Utils.fill_check_at_command_json``, the ML query ``isabelle_pool_server_fill_check``)
# and parses its answer. The ML check itself was run offline against a HOL theory (the M2 case, a
# ``[simp]`` sorry lemma used by ``simp``/``auto``, unnamed lemmas, Isar and apply proofs, local
# facts by name and as ``this``, split leaves): claude-work evidence, not a host test, since the
# host suite runs no Isabelle.

M2_LINES = [  # what the checked sledgehammer query (IPS_Sledgehammer.ML) prints for the M2 goal
    "simp: Try this: using m2_false by simp (0.3 ms)",
    "metis: Try this: by (metis m2_false) (2 ms)",
    "outcome=some",
    "rests_on_sorry=m2_false\tusing m2_false by simp",
    "rests_on_sorry=m2_false\tby (metis m2_false)",
]


def test_a_suggestion_resting_on_sorry_is_no_success_and_listed_apart():
    outcome, method = sc.classify_sledgehammer(M2_LINES)
    assert (outcome, method) == ("rests_on_sorry", None)
    resting = sc.sledgehammer_resting(M2_LINES)
    assert resting == [
        {"method": "using m2_false by simp", "lemmas": ["m2_false"], "reason": None},
        {"method": "by (metis m2_false)", "lemmas": ["m2_false"], "reason": None},
    ]
    shown, _fields = sc.sledgehammer_fields(M2_LINES)
    # owner Q3 (second fix round A5, SORRY3-6 inverted): a proof resting on sorry leaves the
    # printed list too; it stays only in rests_on_sorry
    assert shown == []


def test_a_clean_suggestion_still_wins_and_the_others_are_listed():
    lines = M2_LINES[:2] + [
        "Try this: by simp (1 ms)",
        "outcome=some",
        "method=by simp",
        M2_LINES[3],
    ]
    assert sc.classify_sledgehammer(lines) == ("proved", "by simp")
    assert [r["method"] for r in sc.sledgehammer_resting(lines)] == ["using m2_false by simp"]


def test_found_proofs_that_could_not_be_checked_are_no_success():
    lines = [
        "Try this: by (metis foo) (> 1.0 s, timed out)",
        "outcome=some",
        "unchecked=Timeout after 10.0s\tby (metis foo)",
    ]
    assert sc.classify_sledgehammer(lines) == ("error", None)
    assert "could not be checked" in sc.sledgehammer_resting(lines)[0]["reason"]


def test_the_routes_say_why_a_found_proof_is_no_success():
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel

    from server.app.api.v1.deps import get_session_manager  # pylint: disable=import-outside-toplevel
    from server.app.main import app  # pylint: disable=import-outside-toplevel
    from tests.automation import test_sledgehammer_results as t1  # pylint: disable=import-outside-toplevel

    app.dependency_overrides[get_session_manager] = lambda: t1._Manager(  # pylint: disable=protected-access
        t1._Session(M2_LINES, at={"found": True, "results": list(M2_LINES)})  # pylint: disable=protected-access
    )
    try:
        client = TestClient(app, raise_server_exceptions=False)
        tip = client.post(
            f"/api/v1/sessions/{t1.SID}/sledgehammer", json={"timeout_s": 5}, headers=t1.LEASE
        ).json()
        at = client.post(
            f"/api/v1/sessions/{t1.SID}/sledgehammer_at",
            json={"line": 3, "subgoal": 1, "timeout_s": 5},
            headers=t1.LEASE,
        ).json()
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    assert tip["success"] is False and tip["outcome"] == "rests_on_sorry" and tip["method"] is None
    assert tip["rests_on_sorry"][0] == {
        "method": "using m2_false by simp",
        "lemmas": ["m2_false"],
        "reason": None,
    }
    assert "may_rest_on" not in tip and "may_rest_on" not in at  # design A: no such field
    assert "m2_false" in tip["error"] and (tip["state"], tip["retry"]) == (
        "unchanged",
        "change_input",
    )
    assert at["found"] is False and at["outcome"] == "rests_on_sorry" and at["method"] is None
    assert at["rests_on_sorry"][1]["method"] == "by (metis m2_false)" and "m2_false" in at["error"]
    # owner Q3 (A5, SORRY3-6 inverted): the printed lists never offer a proof resting on sorry
    for shown in (tip["suggestions"], [tip["raw_output"]], at["results"]):
        assert not any("m2_false" in s for s in shown), shown


def test_a5_a_clean_suggestion_is_shown_and_the_resting_ones_are_not():
    lines = [
        "simp: Try this: using m2_false by simp (0.3 ms)",
        "e: Try this: using foo by auto (2 ms)",
        "metis: Try this: by (metis m2_false) (> 1.0 s, timed out)",
        "Try this: by auto (1 ms)",
        "outcome=some",
        "method=using foo by auto",
        "rests_on_sorry=m2_false\tusing m2_false by simp",
        "rests_on_sorry=m2_false\tby (metis m2_false)",
        "unchecked=Timeout after 10.0s\tby auto",
    ]
    shown, fields = sc.sledgehammer_fields(lines)
    assert shown == [
        "e: Try this: using foo by auto (2 ms)"
    ]  # a clean one; "by auto" could not be checked
    assert fields["method"] == "using foo by auto"
    assert sc.classify_sledgehammer(lines) == ("proved", "using foo by auto")


def test_the_interactive_query_checks_each_found_method():
    ml = SLEDGEHAMMER_ML.read_text(encoding="utf-8")
    tip = ml[ml.index("fun sledgehammer_results") : ml.index("fun sledgehammer_fill")]
    assert "checked_outcome_lines outcome i state (! methods) printed" in tip
