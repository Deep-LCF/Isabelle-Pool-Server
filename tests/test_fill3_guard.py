"""FILL-3 (owner: "a guard is good"; R4): a second fill POST on a session is refused with
409 fill_in_flight BEFORE its load, not after it, so it can never replace the document
under the first job."""

from __future__ import annotations

import threading

from tests.test_fill_routes import LEASE, REPORT, SID, TEXT
from tests.test_fill_routes import _Session as _RouteSession
from tests.test_fill_routes import api  # noqa: F401  (fixture)

from server.app.api.v1.routes import fill as fill_route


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
        t = threading.Thread(target=lambda: first.update(
            r=client.post(f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT}, headers=LEASE)))
        t.start()
        assert entered.wait(10)
        second = client.post(f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT + "\n"},
                             headers=LEASE)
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
