"""FILL-1 (decision D5, B-23 C3): chunk mode is gone; a timed-out document load starts no
job; the job reports the parallelism that actually ran."""

from __future__ import annotations

import asyncio
import time

import pytest
from pydantic import ValidationError
from tests.test_fill_job import _cmd, _JobMgr, _Session
from tests.test_fill_routes import LEASE, REPORT, SID, TEXT
from tests.test_fill_routes import _Session as _RouteSession
from tests.test_fill_routes import api  # noqa: F401  (fixture)

from server.app.api.v1.schemas.fill_models import FillSorriesRequest
from server.app.fill import fill_stages


def test_chunk_mode_is_a_422() -> None:
    with pytest.raises(ValidationError):
        FillSorriesRequest(text="lemma a: True sorry", mode="chunk")
    assert FillSorriesRequest(text="lemma a: True sorry").mode == "document"


def test_a_timed_out_load_starts_no_job(api):  # noqa: F811
    s = _RouteSession()
    s.load_document = lambda *a, **k: setattr(  # type: ignore[method-assign]
        s, "last_chunk_report", {"report": {**REPORT, "timed_out": True, "success": False}})
    client, mgr = api(s)
    with client:
        r = client.post(f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT}, headers=LEASE)
        body = r.json()
        assert r.status_code == 200 and body["n"] == 0 and body["load_success"] is False
        assert "timed out" in body["load_error"]
        assert mgr.fill.fill_job(SID) is None


def test_the_job_reports_the_parallelism_that_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_siblings(*a, **k):
        return []  # no sibling session could be had

    monkeypatch.setattr(fill_stages, "acquire_siblings", no_siblings)
    s, mgr = _Session({}, delay=0.0), _JobMgr()

    async def go() -> None:
        job = mgr.fill.start_fill(s, text="lemma a: A sorry\n", commands=[_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=12)],
                             timeout_s=5, max_total_s=1.0, provers="", parallel=3)
        t = time.time()
        while job.status not in ("done", "cancelled", "error") and time.time() - t < 5:
            await asyncio.sleep(0.05)
        assert mgr.fill.fill_status(s.session_id)["parallel"] == 1  # asked for 3, ran with 1

    asyncio.run(go())


def test_a_strict_timed_out_load_says_the_document_was_reset(api, monkeypatch):  # noqa: F811
    """IR-51: in the strict mode the timed-out load is reset (V5); the answer says so."""
    from server.app.core.config import Server
    from server.app.strict import strict_steps

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    resets = []
    monkeypatch.setattr(strict_steps, "_reset_document", lambda sess: resets.append(sess))
    s = _RouteSession()
    s.load_document = lambda *a, **k: setattr(  # type: ignore[method-assign]
        s, "last_chunk_report", {"report": {**REPORT, "timed_out": True, "success": False}})
    client, mgr = api(s)
    with client:
        body = client.post(f"/api/v1/sessions/{SID}/fill_sorries", json={"text": TEXT},
                           headers=LEASE).json()
        assert resets == [s] and body["n"] == 0 and mgr.fill.fill_job(SID) is None
        assert "reset" in body["load_error"] and "no fill job" in body["load_error"], body
