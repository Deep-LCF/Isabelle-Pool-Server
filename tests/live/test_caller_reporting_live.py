"""The caller-reporting audit's round C1 (claude-work/2026-11-17-plan-caller-reporting-and-features,
AUDIT.md G1-G11, G16), live. Owner, 2026-11-17: every call that fails or does nothing tells the
caller why, the state it left and whether a retry helps. Each case below answered wrongly
before (probe_audit_out.txt, probe_audit2_out.txt: success for a no-op, a wedged session, a null
error).
"""

from __future__ import annotations

from typing import Any, Dict, Iterator

import pytest

from .support import MAIN_URL, Api, LiveSession

LEMMA = 'lemma ok: "True" by simp'


@pytest.fixture
def s() -> Iterator[LiveSession]:
    api = Api(MAIN_URL)
    with api.session(label="caller-reporting") as sess:
        yield sess
    api.close()


def _json(r: Any) -> Dict[str, Any]:
    return dict(r.json())


def _contract(body: Dict[str, Any], state: str, retry: str) -> None:
    assert body.get("state") == state and body.get("retry") == retry, body
    assert body.get("error") or body.get("detail"), body


def test_g1_a_rollback_before_any_theory_says_nothing_was_rolled_back(s: LiveSession) -> None:
    r = s.post("rollback")
    assert r.status_code == 409, r.text
    _contract(_json(r), "unchanged", "never")
    assert "no theory is entered" in _json(r)["detail"]


def test_g2_an_invalid_theory_name_is_refused(s: LiveSession) -> None:
    r = s.post("enter_theory/My-Thy")
    assert r.status_code == 422, r.text
    _contract(_json(r), "unchanged", "change_input")


def test_g3_sledgehammer_with_no_goal_says_it_did_not_run(s: LiveSession) -> None:
    body = _json(s.post("sledgehammer", {"timeout_s": 10}))
    assert body["outcome"] == "not_run" and "did not run" in (body.get("error") or ""), body
    _contract(body, "unchanged", "never")


def test_g4_global_facts_at_theory_level(s: LiveSession) -> None:
    s.enter("CR_Facts")
    assert s.command(LEMMA)["success"] is True
    body = _json(s.get("facts/global"))
    assert body["count"] > 0 and any("ok" in f for f in body["facts"]), body


def test_g5_a_rollback_never_removes_a_document_load(s: LiveSession) -> None:
    doc = "theory CR_Load imports Main begin\n" + LEMMA + "\n"
    assert s.document(doc, timeout=60).status_code == 200
    assert _json(s.post("commands", {"command": 'lemma b: "True" by simp', "timeout": 30}))[
        "success"
    ]
    assert s.post("rollback").status_code == 200  # the step after the load is rolled back
    r = s.post("rollback")
    assert r.status_code == 409 and "document load" in _json(r)["detail"], r.text
    _contract(_json(r), "unchanged", "never")
    assert "lemma ok" in str(_json(s.get("source")).get("source"))  # the load stays


@pytest.mark.parametrize(
    "header",
    ["theory CR_NoImp begin", "theory CR_NoImp imports Mainn begin"],
    ids=["no_imports", "misspelt_import"],
)
def test_g9_g10_a_rejected_header_inserts_nothing_and_the_session_recovers(
    s: LiveSession, header: str
) -> None:
    assert (
        s.post("enter_theory/CR_NoImp").status_code == 200
    )  # no imports: the header is the client's
    r = s.post("commands", {"command": header, "timeout": 30})
    assert r.status_code == 200, r.text  # not a 500 with the Java stack
    body = _json(r)
    assert body["success"] is False and "nothing was inserted" in body["error"], body
    _contract(body, "unchanged", "change_input")
    assert (
        _json(s.post("commands", {"command": "theory CR_NoImp imports Main begin", "timeout": 30}))[
            "success"
        ]
        is True
    )  # it recovers
    assert s.command(LEMMA)["success"] is True


def test_g11_a_failing_chunk_says_why_and_that_it_was_rolled_back(s: LiveSession) -> None:
    s.enter("CR_Chunk", ["Main"])
    body = _json(s.verify_chunk('lemma bad: "False" by simp'))
    assert body["success"] is False and "rolled back" in (body.get("error") or ""), body
    _contract(body, "rolled_back", "change_input")


def test_g16_a_failed_permissive_step_says_it_stays(s: LiveSession) -> None:
    if s.api.http.get("/").json().get("ml_mode") != "permissive":
        pytest.skip("the main server is not permissive")
    s.enter("CR_Kept", ["Main"])
    body = _json(s.post("commands", {"command": 'lemma bad: "False" by simp', "timeout": 30}))
    assert body["success"] is False and "stays in the document" in (body.get("note") or ""), body
    _contract(body, "kept", "change_input")


def test_a_timed_out_step_says_a_larger_timeout_may_help(s: LiveSession) -> None:
    s.enter("CR_Sleep", ["Main"])
    body = _json(s.post("commands", {"command": 'lemma z: "True" by (sleep 8)', "timeout": 2}))
    assert body["success"] is False, body
    _contract(body, "rolled_back", "larger_timeout")


# ----- round C2 -------------------------------------------------------------------------------


def test_g22_a_closed_session_says_it_ended_and_why() -> None:
    api = Api(MAIN_URL)
    with api.session(label="caller-reporting-gone") as sess:
        sid, lease = sess.sid, sess.lease
        assert api.http.delete(f"{Api.S}/{sid}", headers=api._h(lease)).status_code == 200  # pylint: disable=protected-access
        r = api.http.post(f"{Api.S}/{sid}/commands", json={"command": LEMMA}, headers=api._h(lease))  # pylint: disable=protected-access
        body = _json(r)
        assert r.status_code == 404 and body["error"] == "session_gone", body
        assert "closed by its client" in body["detail"], body
        _contract(body, "discarded", "new_session")
    api.close()


def test_g27_a_bad_session_id_is_a_404() -> None:
    api = Api(MAIN_URL)
    r = api.http.post(f"{Api.S}/abc/commands", json={"command": LEMMA}, headers={"X-Lease-Id": "x"})
    assert r.status_code == 404 and _json(r)["error"] == "session_not_found", r.text
    api.close()


def test_g36_a_negative_timeout_is_refused_before_anything_runs(s: LiveSession) -> None:
    r = s.post("commands", {"command": LEMMA, "timeout": -1})
    assert r.status_code == 422 and _json(r)["error"] == "invalid_request", r.text
    _contract(_json(r), "unchanged", "change_input")


def test_g33_a_chunk_before_the_theory_is_begun_says_what_to_do(s: LiveSession) -> None:
    assert s.post("enter_theory/CR_NotBegun").status_code == 200
    body = _json(s.verify_chunk(LEMMA))
    assert body["success"] is False and "not begun" in (body.get("error") or ""), body
    _contract(body, "unchanged", "change_input")


def test_g37_enter_theory_takes_a_timeout(s: LiveSession) -> None:
    r = s.post("enter_theory/CR_Budget", {"imports": ["Main"], "timeout": 60})
    assert r.status_code == 200 and _json(r)["success"] is True, r.text


# ----- round C3 -------------------------------------------------------------------------------


def test_g8_a_checkpoint_id_is_never_reused_after_a_reset(s: LiveSession) -> None:
    doc = "theory CR_Cp imports Main begin\n" + LEMMA + "\n"
    assert s.document(doc, timeout=60).status_code == 200
    first = _json(s.post("checkpoints"))["checkpoint_id"]
    assert s.document(doc.replace("CR_Cp", "CR_Cp2"), timeout=60).status_code == 200  # a reset
    second = _json(s.post("checkpoints"))["checkpoint_id"]
    assert second != first, (first, second)
    r = s.post(f"checkpoints/{first}/restore")  # owner, review CR-3: a 404 through the contract
    body = _json(r)
    assert r.status_code == 404 and body["error"] == "checkpoint_unknown", body
    _contract(body, "unchanged", "never")
    assert "is unknown" in body["detail"], body


@pytest.mark.heavy  # runs an isabelle build
def test_g31_a_failed_big_step_says_nothing_is_kept(s: LiveSession) -> None:
    r = s.api.http.post(
        "/api/v1/sessions/bigstep",
        json={
            "theory_name": "CR_Big",
            "theory": "theory CR_Other imports Main begin\nend\n",
            "timeout": 120,
        },
    )
    body = _json(r)
    assert r.status_code == 200 and body["success"] is False, body
    _contract(body, "unchanged", "change_input")


# ----- round C4 (the server side) -------------------------------------------------------------


def test_h13_a_fill_whose_load_failed_says_why(s: LiveSession) -> None:
    text = 'theory CR_Fill imports Main begin\nlemma bad: "False" by simp\nend\n'
    r = s.post("fill_sorries", {"text": text, "load_timeout": 60})
    body = _json(r)
    assert r.status_code == 200 and body["load_success"] is False, body
    assert body.get("load_error"), body  # it was null when an ordinary command failed
