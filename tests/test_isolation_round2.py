"""The follow-up round to the isolation and results round (reviewer's brief 2026-11-20,
``BUILDER_BRIEF_ISOLATION_ROUND2.md``), Parts A and C: one section per item, each test failing
before its fix. The ISO tests are the reviewer's scratch tests (``reaudit_ISO``) with their
assertions inverted; the fakes are the previous round's (``tests/test_isolation_round.py``: the
real ``SessionManager``, a real ``MemoryAwareSession`` whose backend calls are faked). The route
handlers are called directly, in one event loop, in the order the loop allows: FastAPI resolves
the lease dependencies before the handler reaches ``run_op``, so other requests run between."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from typing import Any, List, Tuple

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1 import deps
from server.app.api.v1.routes import execution as exec_routes
from server.app.api.v1.routes import fill as fill_routes
from server.app.api.v1.schemas.API_models import DocumentLoadRequest
from server.app.api.v1.schemas.fill_models import FillSorriesRequest
from server.app.errors import Refused, SessionLeaseError
from server.app.main import app
from server.app.services import session_ops
from server.app.services.session_manager import SessionManager
from tests import test_isolation_round as tir
from tests.test_isolation_round import world  # noqa: F401  pylint: disable=unused-import

A_FULL = "theory T imports Main begin\n" + tir.A_TEXT
B_FULL = "theory T imports Main begin\n" + tir.B_TEXT


def _manager() -> Tuple[SessionManager, Any]:
    sm = SessionManager()
    sm.memory_management_enabled = False
    return sm, tir._session(sm)  # pylint: disable=protected-access


async def _until_over(job: Any, limit: float = 5.0) -> None:
    t0 = time.time()
    while job is not None and job.status not in ("done", "cancelled", "error") and time.time() - t0 < limit:
        await asyncio.sleep(0.02)


def _wrong_lease_answer(sm: SessionManager, sid: Any, lease: str) -> str:
    """What the lease dependency answers now for ``lease``."""
    with pytest.raises(SessionLeaseError) as e:
        deps.leased_session(str(sid), lease, sm)
    return str(e.value)


# --- A1 (ISO-2): an operation checks its lease again once it holds the session's lock ----------


def test_a1_the_old_holders_late_put_runs_nothing_on_the_new_holders_session() -> None:
    async def go() -> Any:
        sm, sess = _manager()
        _s, _r, lease_a = await sm.acquire_session(theories=["Main"], field="HOL")
        # A's PUT: its dependencies pass (the thread-pool hop before the handler)
        a_sess = deps.editing_session(deps.leased_session(str(sess.session_id), lease_a, sm))
        # meanwhile A's release (the route: no job to cancel, then release_session) and B's acquire
        sm.release_session(sess.session_id, lease_a)
        s2, reused, lease_b = await sm.acquire_session(theories=["Main"], field="HOL")
        assert s2 is sess and reused and sess.lease_id == lease_b
        resets = sess.backend.resets
        # A's PUT handler now runs: it reaches the lock and must run nothing
        with pytest.raises(SessionLeaseError) as refused:
            await exec_routes.load_document(DocumentLoadRequest(text=A_FULL, report=True), a_sess, sm)
        b = deps.leased_session(str(sess.session_id), lease_b, sm)  # B's own read: /history
        return (str(refused.value), _wrong_lease_answer(sm, sess.session_id, lease_a),
                [h["command"] for h in b.command_history], sess.lease_id == lease_b,
                sess.backend.resets - resets)

    refused, wrong_lease, b_history, b_holds, resets = asyncio.run(go())
    print("A1 A's late PUT:", refused, "| B holds:", b_holds, "| B's /history:", b_history)
    assert refused == wrong_lease  # the same answer as a request with a wrong lease
    assert b_holds and b_history == [] and resets == 0  # nothing of A's reached B, no reset ran


def test_a1_the_old_holders_late_fill_post_starts_no_job_on_b() -> None:
    async def go() -> Any:
        sm, sess = _manager()
        _s, _r, lease_a = await sm.acquire_session(theories=["Main"], field="HOL")
        a_sess = deps.leased_session(str(sess.session_id), lease_a, sm)  # A's fill POST dependency
        sm.release_session(sess.session_id, lease_a)
        _s2, _reused, lease_b = await sm.acquire_session(theories=["Main"], field="HOL")
        with pytest.raises(SessionLeaseError):  # A's fill POST handler, after B's acquire
            await fill_routes.fill_sorries(
                FillSorriesRequest(text=tir.A_TEXT, try0_s=0, nitpick_s=0, split=False), a_sess, sm)
        b_sess = deps.leased_session(str(sess.session_id), lease_b, sm)
        await _until_over(sm.fill_job(sess.session_id))
        return (await fill_routes.fill_status(b_sess, sm),  # B's GET …/fill_sorries
                session_ops.fill_owns_document(sess), [h["command"] for h in sess.command_history])

    got, owns, history = asyncio.run(go())
    print("A1 B's GET …/fill_sorries:", getattr(got, "status_code", got))
    assert getattr(got, "status_code", None) == 404  # no_fill_job: A's job was never started
    assert not owns and history == []  # A's load never ran, and no fill_loading mark stays


def test_a1_the_claim_reaches_the_operation_through_fastapi(world: Any, monkeypatch: Any) -> None:
    """Production wiring: FastAPI runs a sync dependency in a copy of the request's context, so a
    claim set there never reaches the handler; the async dependency records it (ISO-2)."""
    seen: List[Any] = []
    real = session_ops.check_request

    def spy(session: Any) -> None:
        seen.append(session_ops.current_claim())
        real(session)

    monkeypatch.setattr(session_ops, "check_request", spy)
    with TestClient(app, raise_server_exceptions=False) as client:
        a = tir._acquire(client)  # pylint: disable=protected-access
        sid, lease = a["session_id"], a["lease_id"]
        r = client.post(f"/api/v1/sessions/{sid}/fill_sorries", headers={"X-Lease-Id": lease},
                        json={"text": tir.B_TEXT, "try0_s": 0, "nitpick_s": 0})  # LeasedSession
        assert r.status_code == 200, r.text
        r = client.put(f"/api/v1/sessions/{sid}/document", headers={"X-Lease-Id": lease},
                       json={"text": B_FULL, "report": True})  # EditingSession
        assert r.status_code == 200, r.text
    assert len(seen) == 2 and all(c is not None and c.lease_id == lease for c in seen), seen


# --- A2 (ISO-1): fill_in_flight is checked under the same lock as the document change ----------


def test_a2_a_put_that_passed_its_check_before_the_fill_post_runs_nothing() -> None:
    async def go() -> Any:
        sm, sess = _manager()
        _s, _r, lease = await sm.acquire_session(theories=["Main"], field="HOL")
        events: List[Tuple[Any, ...]] = []
        gate = threading.Event()
        plain = sess.load_document
        doc = {"text": ""}

        def load_document(text: str, *a: Any, **k: Any) -> Any:
            if "secret_of_A" in text:
                gate.wait(5)  # the fill POST's load holds the lock until released
            doc["text"] = text
            events.append(("load", "A" if "secret_of_A" in text else "B"))
            return plain(text, *a, **k)

        def hammer(index: int, subgoal: int, *_a: Any, **_k: Any) -> Any:
            events.append(("step", index, "on A's text" if "secret_of_A" in doc["text"] else "on B's text"))
            return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

        sess.load_document = load_document  # type: ignore[method-assign]
        sess.sledgehammer_at_command = hammer  # type: ignore[method-assign]

        # PUT …/document: its dependencies pass now (no job, no fill_loading); its own context
        put_sess = deps.editing_session(deps.leased_session(str(sess.session_id), lease, sm))
        put_ctx = contextvars.copy_context()
        # the fill POST arrives in its own request: fill_loading, the lock, its load starts
        deps.leased_session(str(sess.session_id), lease, sm)
        fill = asyncio.create_task(fill_routes.fill_sorries(
            FillSorriesRequest(text=tir.A_TEXT, try0_s=0, nitpick_s=0, split=False), sess, sm))
        await asyncio.sleep(0.05)
        # the PUT's handler runs: run_op waits for the lock behind the fill load
        put = asyncio.create_task(exec_routes.load_document(
            DocumentLoadRequest(text=B_FULL, report=True), put_sess, sm), context=put_ctx)
        await asyncio.sleep(0.05)
        gate.set()
        body = await fill
        with pytest.raises(Refused) as refused:
            await put
        job = sm.fill_job(sess.session_id)
        await _until_over(job)
        return events, body, refused.value, job

    events, body, refused, job = asyncio.run(go())
    print("A2 events:", events, "| PUT:", refused.status, refused.error_word)
    assert body.get("status") in ("queued", "running", "done")
    assert (refused.status, refused.error_word) == (409, "fill_in_flight")  # nothing ran
    assert events == [("load", "A"), ("step", 2, "on A's text")]
    assert job.status == "done" and job.results[0].outcome == "proved"
