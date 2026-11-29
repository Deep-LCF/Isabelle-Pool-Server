"""The fill POST (``POST …/fill_sorries``): a second POST during the load is refused before its load
and the guard is released when the load raises; chunk mode is gone (422); a load that timed out
starts no job and, in the strict mode, says the document was reset."""

from __future__ import annotations

import threading

import pytest
from pydantic import ValidationError

from server.app.api.v1.routes import fill as fill_route
from server.app.api.v1.schemas.fill_models import FillSorriesRequest
from tests.fill.test_fill_routes import LEASE, REPORT, SID, TEXT, api
from tests.fill.test_fill_routes import _Session as _RouteSession

# FILL-3 (owner: "a guard is good"; R4): a second fill POST on a session is refused with
# 409 fill_in_flight BEFORE its load, not after it, so it can never replace the document
# under the first job.


def test_a_second_post_during_the_load_is_refused_before_its_load(api):  # noqa: F811
    s = _RouteSession()
    entered, release, loads = threading.Event(), threading.Event(), []

    def slow_load(*a, **k):
        loads.append(a[0] if a else k.get("text"))
        entered.set()
        release.wait(10)
        s.last_chunk_report = {"report": REPORT}

    s.load_document = slow_load  # type: ignore[method-assign]
    client, _mgr = api(s)
    with client:
        first = {}
        t = threading.Thread(
            target=lambda: first.update(
                r=client.post(
                    f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT}, headers=LEASE
                )
            )
        )
        t.start()
        assert entered.wait(10)
        second = client.post(
            f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT + "\n"}, headers=LEASE
        )
        assert second.status_code == 409 and second.json()["error"] == "fill_in_flight"
        assert len(loads) == 1  # the second POST's load never ran
        release.set()
        t.join(10)
        assert first["r"].status_code == 202
        client.delete(f"/api/v1/sessions/{SID}/fill_sorries", headers=LEASE)
    assert fill_route._LOADING == set()  # pylint: disable=protected-access


def test_the_guard_is_released_when_the_load_raises(api):  # noqa: F811
    s = _RouteSession()

    def boom(*a, **k):
        raise RuntimeError("load failed")

    s.load_document = boom  # type: ignore[method-assign]
    client, _mgr = api(s)
    with client:
        r = client.post(f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT}, headers=LEASE)
        assert r.status_code >= 400
    assert fill_route._LOADING == set()  # pylint: disable=protected-access


# FILL-1 (decision D5, B-23 C3): chunk mode is gone; a timed-out document load starts no
# job; the job reports the parallelism that actually ran.


def test_chunk_mode_is_a_422() -> None:
    with pytest.raises(ValidationError):
        FillSorriesRequest(text="lemma a: True sorry", mode="chunk")
    assert FillSorriesRequest(text="lemma a: True sorry").mode == "document"


def test_a_timed_out_load_starts_no_job(api):  # noqa: F811
    s = _RouteSession()
    s.load_document = lambda *a, **k: setattr(  # type: ignore[method-assign]
        s, "last_chunk_report", {"report": {**REPORT, "timed_out": True, "success": False}}
    )
    client, mgr = api(s)
    with client:
        r = client.post(f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT}, headers=LEASE)
        body = r.json()
        assert r.status_code == 200 and body["n"] == 0 and body["load_success"] is False
        assert "timed out" in body["load_error"]
        assert mgr.fill.fill_job(SID) is None


def test_a_strict_timed_out_load_says_the_document_was_reset(api, monkeypatch):  # noqa: F811
    """IR-51: in the strict mode the timed-out load is reset (V5); the answer says so."""
    from server.app.core.config import Server
    from server.app.strict import strict_steps

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    resets = []
    monkeypatch.setattr(strict_steps, "_reset_document", lambda sess: resets.append(sess))
    s = _RouteSession()
    s.load_document = lambda *a, **k: setattr(  # type: ignore[method-assign]
        s, "last_chunk_report", {"report": {**REPORT, "timed_out": True, "success": False}}
    )
    client, mgr = api(s)
    with client:
        body = client.post(
            f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT}, headers=LEASE
        ).json()
        assert resets == [s] and body["n"] == 0 and mgr.fill.fill_job(SID) is None
        assert "reset" in body["load_error"] and "no fill job" in body["load_error"], body
