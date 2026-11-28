"""A whole-document load (``Session.load_document``, ``PUT …/document``): what its report and answer
say about the load it ran."""

from __future__ import annotations

from typing import Any, List

from server.app.main import app

from tests.test_memory_api import (  # noqa: F401  (harness + fixture)
    LEASE,
    SID,
    _Manager,
    _session,
    api,
)


# SRV-31 (round 3, U12 (a)-(c); IR-13a-c). No Isabelle: fakes only.
#
# (a) A phase read that times out is abandoned and counted; while every worker holds one (a
#     hung JVM) the death check answers "unknown" at once instead of queueing behind them.
# (b) The document route and the fill POST read their report inside the operation, not after
#     the lock is released (another request could have replaced it meanwhile).
# (c) Every read getter waits on the backend with a bound: its JVM budget plus the grace.

def test_the_document_route_reports_what_its_own_load_produced(api, monkeypatch) -> None:  # noqa: F811
    sess = _session()
    mine = {"report": {"success": True, "timed_out": False, "commands": [{"i": 0, "kind": "mine"}]}}

    def load_document(*a: Any, **k: Any) -> Any:
        sess.last_chunk_report = mine
        return sess.canned_step

    release = sess._release_request  # pylint: disable=protected-access

    def release_and_overwrite() -> None:  # another operation writes right after the lock frees
        release()
        sess.last_chunk_report = {"report": {"commands": [{"i": 0, "kind": "theirs"}]}}

    sess.load_document = load_document  # type: ignore[method-assign]
    sess._release_request = release_and_overwrite  # type: ignore[method-assign]  # pylint: disable=protected-access
    monkeypatch.setattr(app.state, "session_manager", _Manager(sess), raising=False)
    r = api(_Manager(sess)).put(f"/api/v1/sessions/{SID}/document",
                                json={"text": "theory T imports Main begin\n", "report": True},
                                headers=LEASE)
    assert r.status_code == 200, r.text
    assert r.json()["report"]["commands"][0]["kind"] == "mine"
