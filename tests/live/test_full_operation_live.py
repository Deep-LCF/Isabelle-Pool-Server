"""The full-operation audit's merge-gate findings, live (REVIEW_FULL_OPERATION.md §3, F11–F14).

Light: the main server, one session at a time (F13: two, for a few seconds), no build; the
fill jobs here hold one ``sorry`` that try0 closes, so no ATP runs. Mode-neutral: these run in
the permissive pass.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from .support import Api, LiveSession


H = "theory FullOpF imports Main begin\n"
FILL_TEXT = H + 'lemma s: "(x::nat) + 0 = x" sorry\nlemma t1: "True" by simp\nend'
FILL = {
    "text": FILL_TEXT,
    "mode": "document",
    "timeout_s": 5,
    "max_total_s": 30,
    "try0_s": 2,
    "nitpick_s": 0,
    "isar": False,
    "split": False,
}


def _start_fill(s: LiveSession) -> None:
    s.enter("FullOpF")
    r = s.post("fill_sorries", FILL)
    assert r.status_code == 202, r.text[:300]


def _cancelled(body: Dict[str, Any]) -> None:
    job = body.get("fill_job") or {}
    assert job.get("status") == "cancelled", body
    assert "cancelled" in (body.get("note") or ""), body


# ----- F11: a fill job's cancel leaves the session free for its caller -------------------------


def test_f11_close_at_once_after_a_fill_job_reports_it(api: Api) -> None:
    with api.session(label="live-f11-close") as s:
        _start_fill(s)
        r = api.http.delete(f"{Api.S}/{s.sid}", headers={"X-Lease-Id": s.lease}, timeout=300)
        assert r.status_code == 200, r.text[:400]
        _cancelled(r.json())


def test_f11_release_at_once_after_a_fill_job_reports_it(api: Api) -> None:
    s = api.session(label="live-f11-release")
    _start_fill(s)
    r = api.http.post(f"{Api.S}/{s.sid}/release", headers={"X-Lease-Id": s.lease}, timeout=300)
    try:
        assert r.status_code == 200, r.text[:400]
        _cancelled(r.json())
    finally:
        if r.status_code == 200:  # take it back from the pool and close it
            got = api.http.post(
                f"{Api.S}/acquire", json={"theories": ["Main"], "field": "HOL"}, timeout=300
            ).json()
            api.http.delete(
                f"{Api.S}/{got['session_id']}", headers={"X-Lease-Id": got["lease_id"]}, timeout=300
            )
            assert got["session_id"] == s.sid, got
        else:
            with s:  # still leased: close it
                pass


def test_f11_close_at_once_after_cancelling_a_fill_job(api: Api) -> None:
    with api.session(label="live-f11-cancel") as s:
        _start_fill(s)
        r = api.http.delete(
            f"{Api.S}/{s.sid}/fill_sorries", headers={"X-Lease-Id": s.lease}, timeout=300
        )
        assert r.status_code == 200 and r.json().get("status") == "cancelled", r.text[:400]
        r = api.http.delete(f"{Api.S}/{s.sid}", headers={"X-Lease-Id": s.lease}, timeout=300)
        assert r.status_code == 200, r.text[:400]


# ----- F12: a load's answer says what it left, also with report: false (the default) -----------


def _source(s: LiveSession) -> str:
    r = s.get("source")
    assert r.status_code == 200, r.text[:300]
    return str(r.json().get("source") or "")


@pytest.mark.both_modes  # F12 is mode-independent; the strict pass runs it too (owner, R6)
def test_f12_a_load_that_times_out_says_the_document_is_empty(api: Api) -> None:
    with api.session(label="live-f12-timeout") as s:
        assert (
            s.document(
                'theory FullOpL imports Main begin\nlemma a: "True" by simp\nend', report=False
            ).status_code
            == 200
        )
        r = s.document(
            'theory FullOpL imports Main begin\nlemma a: "True" by (sleep 30, simp)\nend',
            timeout=5,
            report=False,
        )
        body = r.json()
        assert r.status_code == 200 and body["success"] is False, r.text[:400]
        assert (body["state"], body["retry"]) == ("reset", "larger_timeout"), body
        err = body["error"] or ""
        assert ("empty" in err or "reset" in err) and "the document is unchanged" not in err, body
        assert "the document is unchanged" not in (body.get("output") or ""), body  # re-audit G6
        assert _source(s).strip() == "", "the answer said reset, so the source must be empty"


@pytest.mark.both_modes
@pytest.mark.parametrize("report", [False, True])
def test_f12_a_load_that_inserts_nothing_says_the_document_is_empty(api: Api, report: bool) -> None:
    with api.session(label="live-f12-nothing") as s:
        assert (
            s.document(
                'theory FullOpN imports Main begin\nlemma a: "True" by simp\nend', report=False
            ).status_code
            == 200
        )
        # a thy_name that is not the header's name: Isabelle refuses the header, nothing is inserted
        r = s.document(
            'theory FullOpN imports Main begin\nlemma b: "True" by simp\nend',
            report=report,
            thy_name="FullOpOther",
        )
        body = r.json()
        assert r.status_code == 200 and body["success"] is False, r.text[:400]
        assert (body["state"], body["retry"]) == ("reset", "change_input"), body
        assert "empty" in (body["error"] or "") or "reset" in (body["error"] or ""), body
        assert _source(s).strip() == "", "the answer said reset, so the source must be empty"


# ----- F14: enter_theory with imports on a theory that is already begun -------------------------


@pytest.mark.both_modes  # F14 is mode-independent; the strict pass runs it too (owner, R6)
def test_f14_entering_a_begun_theory_again_inserts_no_second_header(api: Api) -> None:
    with api.session(label="live-f14") as s:
        r = s.post("enter_theory/FullOpE", {"imports": ["Main"]})
        assert r.status_code == 200, r.text[:300]
        r = s.post("enter_theory/FullOpE", {"imports": ["Main"]})  # a retry: the same header
        assert r.status_code == 200 and r.json()["success"] is True, r.text[:400]
        assert s.verify_chunk('lemma a: "True" by simp').json()["success"] is True
        r = s.post("enter_theory/FullOpE", {"imports": ["Main"]})  # the node holds more now
        body = r.json()
        assert r.status_code == 409 and body["error"] == "theory_already_begun", r.text[:400]
        assert (body["state"], body["retry"]) == ("unchanged", "change_input"), body
        src = _source(s)
        assert src.count("theory FullOpE imports") == 1 and "lemma a" in src, src


# ----- F13: acquire with reuse_dirty: false never hands out a session another holder used --------


def test_f13_a_session_used_by_enter_and_chunk_is_not_handed_out_as_clean(api: Api) -> None:
    """Two HOL sessions live for a few seconds (about 4 GB on the one server)."""
    a = api.http.post(
        f"{Api.S}/acquire",
        json={"theories": ["Main"], "field": "HOL", "reuse_dirty": False},
        timeout=300,
    ).json()
    sa = LiveSession(api, a["session_id"], a["lease_id"])
    sb, released = None, False
    try:
        assert sa.post("enter_theory/FullOpD", {"imports": ["Main"]}).status_code == 200
        assert sa.verify_chunk('lemma aux: "True" by simp').json()["success"] is True
        r = api.http.post(
            f"{Api.S}/{sa.sid}/release", headers={"X-Lease-Id": sa.lease}, timeout=300
        )
        assert r.status_code == 200, r.text[:300]
        released = True
        b = api.http.post(
            f"{Api.S}/acquire",
            json={"theories": ["Main"], "field": "HOL", "reuse_dirty": False},
            timeout=300,
        ).json()
        sb = LiveSession(api, b["session_id"], b["lease_id"])
        assert b["session_id"] != a["session_id"] and b.get("reused") is False, (a, b)
        assert "aux" not in _source(sb)
    finally:
        if sb is not None:
            with sb:
                pass
        if not released:
            with sa:
                pass
        elif sb is None or sb.sid != sa.sid:  # take A's released session back and close it
            back = api.http.post(
                f"{Api.S}/acquire", json={"theories": ["Main"], "field": "HOL"}, timeout=300
            ).json()
            with LiveSession(api, back["session_id"], back["lease_id"]):
                pass
