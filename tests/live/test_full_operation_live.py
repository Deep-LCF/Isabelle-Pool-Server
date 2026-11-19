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
FILL = {"text": FILL_TEXT, "mode": "document", "timeout_s": 5, "max_total_s": 30, "try0_s": 2,
        "nitpick_s": 0, "isar": False, "split": False}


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
            got = api.http.post(f"{Api.S}/acquire", json={"theories": ["Main"], "field": "HOL"},
                                timeout=300).json()
            api.http.delete(f"{Api.S}/{got['session_id']}", headers={"X-Lease-Id": got["lease_id"]},
                            timeout=300)
            assert got["session_id"] == s.sid, got
        else:
            with s:  # still leased: close it
                pass


def test_f11_close_at_once_after_cancelling_a_fill_job(api: Api) -> None:
    with api.session(label="live-f11-cancel") as s:
        _start_fill(s)
        r = api.http.delete(f"{Api.S}/{s.sid}/fill_sorries", headers={"X-Lease-Id": s.lease}, timeout=300)
        assert r.status_code == 200 and r.json().get("status") == "cancelled", r.text[:400]
        r = api.http.delete(f"{Api.S}/{s.sid}", headers={"X-Lease-Id": s.lease}, timeout=300)
        assert r.status_code == 200, r.text[:400]
