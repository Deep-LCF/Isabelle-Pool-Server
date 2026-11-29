"""The isolation and results round (reviewer's brief 2026-11-20, Parts A and B): one section per
item, each test failing before its fix. The fake is the reviewer's (verify J11): the real
``SessionManager``, the real routes through FastAPI's ``TestClient``, a real
``MemoryAwareSession`` whose backend calls are faked. No Isabelle, no server."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from typing import Any, Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1 import deps
from server.app.api.v1.routes import execution as exec_routes
from server.app.api.v1.routes import fill as fill_routes
from server.app.api.v1.schemas.execution_models import DocumentLoadRequest
from server.app.api.v1.schemas.fill_models import FillSorriesRequest
from server.app.errors import Refused, SessionLeaseError
from server.app.main import app
from server.app.sessions.session_manager import SessionManager
from server.app.smallstep import session_ops
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_isolation import (  # pylint: disable=unused-import
    A_TEXT,
    B_TEXT,
    _acquire,
    _put_document,
    world,  # noqa: F401
)

# --- B6 (J10): nothing changes the document under a running fill job --------------------------


def test_b6_a_call_that_changes_the_document_is_refused_while_a_fill_job_runs(world: Any) -> None:
    sm, sess = world
    loads: list = []
    plain_load = sess.load_document

    def load_document(text: str, *a: Any, **k: Any) -> Any:
        loads.append(text)
        return plain_load(text, *a, **k)

    def slow_hammer(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.4)
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    sess.load_document = load_document  # type: ignore[method-assign]
    sess.fill_queries.sledgehammer_at_command = slow_hammer  # type: ignore[method-assign]
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
        r = client.post(
            f"/api/v1/sessions/{sid}/fill_sorries",
            json={"text": A_TEXT, "try0_s": 0, "nitpick_s": 0, "split": False},
            headers=h,
        )
        assert r.status_code == 202, r.text
        put = _put_document(client, sid, a["lease_id"], "theory T imports Main begin\n" + B_TEXT)
        assert put.status_code == 409 and put.json()["error"] == "fill_in_flight", put.text
        assert put.json()["state"] == "unchanged" and put.json()["retry"] == "after_seconds"
        step = client.post(
            f"/api/v1/sessions/{sid}/commands", json={"command": "lemma x: True"}, headers=h
        )
        assert step.status_code == 409 and step.json()["error"] == "fill_in_flight"
        assert client.get(f"/api/v1/sessions/{sid}/history", headers=h).status_code == 200  # a read
        assert loads == [A_TEXT]  # only the job's own load reached the document
        for _ in range(100):
            if (
                client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=h).json()["status"]
                == "done"
            ):
                break
            time.sleep(0.05)
        after = _put_document(client, sid, a["lease_id"], "theory T imports Main begin\n" + B_TEXT)
        assert after.status_code != 409  # the job ended: the document is the client's again


# The follow-up round to the isolation and results round (reviewer's brief 2026-11-20,
# ``BUILDER_BRIEF_ISOLATION_ROUND2.md``), Parts A and C: one section per item, each test failing
# before its fix. The ISO tests are the reviewer's scratch tests (``reaudit_ISO``) with their
# assertions inverted; the fakes are the previous round's (``tests/test_isolation_round.py``: the
# real ``SessionManager``, a real ``MemoryAwareSession`` whose backend calls are faked). The route
# handlers are called directly, in one event loop, in the order the loop allows: FastAPI resolves
# the lease dependencies before the handler reaches ``run_op``, so other requests run between.

A_FULL = "theory T imports Main begin\n" + tir.A_TEXT


B_FULL = "theory T imports Main begin\n" + tir.B_TEXT


def _manager() -> Tuple[SessionManager, Any]:
    sm = SessionManager()
    sm.memory_management_enabled = False
    return sm, tir._session(sm)  # pylint: disable=protected-access


async def _until_over(job: Any, limit: float = 5.0) -> None:
    t0 = time.time()
    while (
        job is not None
        and job.status not in ("done", "cancelled", "error")
        and time.time() - t0 < limit
    ):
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
            await exec_routes.load_document(
                DocumentLoadRequest(text=A_FULL, report=True), a_sess, sm
            )
        b = deps.leased_session(str(sess.session_id), lease_b, sm)  # B's own read: /history
        return (
            str(refused.value),
            _wrong_lease_answer(sm, sess.session_id, lease_a),
            [h["command"] for h in b.command_history],
            sess.lease_id == lease_b,
            sess.backend.resets - resets,
        )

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
                FillSorriesRequest(text=tir.A_TEXT, try0_s=0, nitpick_s=0, split=False), a_sess, sm
            )
        b_sess = deps.leased_session(str(sess.session_id), lease_b, sm)
        await _until_over(sm.fill.fill_job(sess.session_id))
        return (
            await fill_routes.fill_status(b_sess, sm),  # B's GET …/fill_sorries
            session_ops.fill_owns_document(sess),
            [h["command"] for h in sess.command_history],
        )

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
        r = client.post(
            f"/api/v1/sessions/{sid}/fill_sorries",
            headers={"X-Lease-Id": lease},
            json={"text": tir.B_TEXT, "try0_s": 0, "nitpick_s": 0},
        )  # LeasedSession
        assert r.status_code == 200, r.text
        r = client.put(
            f"/api/v1/sessions/{sid}/document",
            headers={"X-Lease-Id": lease},
            json={"text": B_FULL, "report": True},
        )  # EditingSession
        assert r.status_code == 200, r.text
    assert len(seen) == 2 and all(c is not None and c.lease_id == lease for c in seen), seen


# --- A2 (ISO-1): fill_in_flight is checked under the same lock as the document change ----------


def test_a2_a_put_that_passed_its_check_before_the_fill_post_runs_nothing() -> None:
    """A PUT's claim (``EditingSession``) that passed its check before the fill POST runs nothing
    once the POST holds the document."""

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
            events.append(
                ("step", index, "on A's text" if "secret_of_A" in doc["text"] else "on B's text")
            )
            return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

        sess.load_document = load_document  # type: ignore[method-assign]
        sess.fill_queries.sledgehammer_at_command = hammer  # type: ignore[method-assign]

        # PUT …/document: its dependencies pass now (no job, no fill_loading); its own context
        put_sess = deps.editing_session(deps.leased_session(str(sess.session_id), lease, sm))
        put_ctx = contextvars.copy_context()
        # the fill POST arrives in its own request: fill_loading, the lock, its load starts
        deps.leased_session(str(sess.session_id), lease, sm)
        fill = asyncio.create_task(
            fill_routes.fill_sorries(
                FillSorriesRequest(text=tir.A_TEXT, try0_s=0, nitpick_s=0, split=False), sess, sm
            )
        )
        await asyncio.sleep(0.05)
        # the PUT's handler runs: run_op waits for the lock behind the fill load
        put = asyncio.create_task(
            exec_routes.load_document(DocumentLoadRequest(text=B_FULL, report=True), put_sess, sm),
            context=put_ctx,
        )
        await asyncio.sleep(0.05)
        gate.set()
        body = await fill
        with pytest.raises(Refused) as refused:
            await put
        job = sm.fill.fill_job(sess.session_id)
        await _until_over(job)
        return events, body, refused.value, job

    events, body, refused, job = asyncio.run(go())
    print("A2 events:", events, "| PUT:", refused.status, refused.error_word)
    assert body.get("status") in ("queued", "running", "done")
    assert (refused.status, refused.error_word) == (409, "fill_in_flight")  # nothing ran
    # the job's own final check then loads its patched_text, A's text (second fix round A2)
    assert events == [("load", "A"), ("step", 2, "on A's text"), ("load", "A")]
    assert job.status == "done" and job.results[0].outcome == "proved"


# --- A3 (ISO-3): the B6 guard on every route, the fill load's window, the fill POST's reset ---

GUARDED = [  # every route that changes the document (method, path after the session, body)
    ("post", "commands", {"command": "lemma x: True"}),
    ("post", "verify_chunk", {"chunk": "lemma x: True by simp"}),
    ("put", "document", {"text": "theory T imports Main begin\n" + tir.B_TEXT, "report": True}),
    ("post", "enter_theory/T", None),
    ("post", "checkpoints/1/restore", None),
    ("post", "rollback", None),
    ("post", "diagnostic", {"command": "thm conjI"}),
]


@pytest.mark.parametrize("method,path,body", GUARDED, ids=[p for _m, p, _b in GUARDED])
def test_a3_every_document_route_is_refused_while_a_fill_job_runs(
    world: Any, method: str, path: str, body: Any
) -> None:
    sm, sess = world
    started = threading.Event()
    release = threading.Event()

    def held_hammer(*_a: Any, **_k: Any) -> Any:  # the job's step runs until released
        started.set()
        release.wait(5)
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    sess.fill_queries.sledgehammer_at_command = held_hammer  # type: ignore[method-assign]
    with TestClient(app, raise_server_exceptions=False) as client:
        a = tir._acquire(client)  # pylint: disable=protected-access
        sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
        r = client.post(
            f"/api/v1/sessions/{sid}/fill_sorries",
            json={"text": tir.A_TEXT, "try0_s": 0, "nitpick_s": 0, "split": False},
            headers=h,
        )
        assert r.status_code == 202, r.text
        assert started.wait(5)
        try:
            kw = {"json": body} if body is not None else {}
            got = getattr(client, method)(f"/api/v1/sessions/{sid}/{path}", headers=h, **kw)
        finally:
            release.set()
        assert got.status_code == 409 and got.json()["error"] == "fill_in_flight", got.text
        assert got.json()["state"] == "unchanged" and got.json()["retry"] == "after_seconds"


def test_a3_a_put_checked_during_the_fill_load_is_refused() -> None:
    """The reviewer's ISO-3 guard: the fill POST marks ``fill_loading`` before its load."""

    async def go() -> Any:
        sm, sess = _manager()
        _s, _r, lease = await sm.acquire_session(theories=["Main"], field="HOL")
        gate = threading.Event()
        plain = sess.load_document

        def load_document(text: str, *a: Any, **k: Any) -> Any:
            gate.wait(5)
            return plain(text, *a, **k)

        sess.load_document = load_document  # type: ignore[method-assign]
        fill = asyncio.create_task(
            fill_routes.fill_sorries(
                FillSorriesRequest(text=tir.A_TEXT, try0_s=0, nitpick_s=0, split=False), sess, sm
            )
        )
        await asyncio.sleep(0.05)
        try:
            deps.editing_session(deps.leased_session(str(sess.session_id), lease, sm))
            refused = False
        except Refused:
            refused = True
        gate.set()
        await fill
        await _until_over(sm.fill.fill_job(sess.session_id))
        return refused

    assert asyncio.run(go()) is True


def test_a3_a_reused_sessions_first_fill_post_resets_once(world: Any) -> None:
    """The fill POST's load resets by itself (``resets=True``): the reset owed to a new lease
    does not run before it (two prover restarts)."""
    _sm, sess = world
    loads: List[int] = []

    def load_document(text: str, *_a: Any, **_k: Any) -> Any:  # the reset path of a real load
        from server.app.strict import strict_steps  # pylint: disable=import-outside-toplevel

        loads.append(sess.backend.resets)
        strict_steps.reset_document(sess, "the load's reset", unrun_safe=True)
        sess.last_chunk_report = {
            "report": tir.NO_SORRY_REPORT,
            "execution_time": 0.0,
            "timestamp": 0.0,
        }
        return type("R", (), {"success": True, "error": None, "output": ""})()

    with TestClient(app, raise_server_exceptions=False) as client:
        a = tir._acquire(client)  # pylint: disable=protected-access
        sid = a["session_id"]
        assert tir._put_document(client, sid, a["lease_id"], A_FULL).status_code == 200  # pylint: disable=protected-access
        assert (
            client.post(
                f"/api/v1/sessions/{sid}/release", headers={"X-Lease-Id": a["lease_id"]}
            ).status_code
            == 200
        )
        b = tir._acquire(client)  # pylint: disable=protected-access
        assert b["session_id"] == sid and b["reused"] is True
        sess.load_document = load_document  # type: ignore[method-assign]
        r = client.post(
            f"/api/v1/sessions/{sid}/fill_sorries",
            headers={"X-Lease-Id": b["lease_id"]},
            json={"text": tir.B_TEXT, "try0_s": 0, "nitpick_s": 0},
        )
        assert r.status_code == 200, r.text
        assert loads == [0] and sess.backend.resets == 1  # the load's own reset, not two


# --- ISO2-2 (round 2 fixes E2): two more lines of the claim that no test carried --------------


def test_iso2_2_the_old_holders_late_fill_post_marks_nothing_while_b_is_busy() -> None:
    """The fill POST's ``check_request`` in its handler (before ``fill_loading``): A's late POST
    must not mark B's session while it waits behind B's operation, or B's own PUT reads
    ``fill_in_flight`` meanwhile (the reviewer's probe P7)."""

    async def go() -> Any:
        sm, sess = _manager()
        sid = str(sess.session_id)
        _s, _r, lease_a = await sm.acquire_session(theories=["Main"], field="HOL")
        a_ctx = contextvars.Context()
        a_sess = a_ctx.run(deps.leased_session, sid, lease_a, sm)  # A's fill POST dependency
        sm.release_session(sess.session_id, lease_a)
        _s2, _r2, lease_b = await sm.acquire_session(theories=["Main"], field="HOL")
        gate = threading.Event()
        b_ctx = contextvars.Context()
        b_ctx.run(deps.leased_session, sid, lease_b, sm)
        b_op = asyncio.create_task(
            session_ops.run_op(sess, lambda: gate.wait(5), 10.0), context=b_ctx
        )
        while not session_ops.op_lock(sess).locked():  # B's operation holds the session
            await asyncio.sleep(0.005)
        a_post = asyncio.create_task(
            fill_routes.fill_sorries(
                FillSorriesRequest(text=tir.A_TEXT, try0_s=0, nitpick_s=0, split=False), a_sess, sm
            ),
            context=a_ctx,
        )
        for _ in range(500):  # until A's POST is answered, or waits for the lock having marked B
            if a_post.done() or session_ops.fill_owns_document(sess):
                break
            await asyncio.sleep(0.01)
        marked = session_ops.fill_owns_document(sess)
        try:  # B's PUT dependency, while B's own operation still runs
            contextvars.Context().run(
                lambda: deps.editing_session(deps.leased_session(sid, lease_b, sm))
            )
            b_put = "passes"
        except Refused as exc:
            b_put = f"{exc.status} {exc.error_word}"
        gate.set()
        await b_op
        try:
            await a_post
            a_answer = "accepted"
        except Exception as exc:  # pylint: disable=broad-exception-caught
            a_answer = type(exc).__name__
        return marked, b_put, a_answer

    marked, b_put, a_answer = asyncio.run(go())
    print("ISO2-2 A's late fill POST: marked B", marked, "| B's PUT:", b_put, "| A:", a_answer)
    assert not marked and b_put == "passes" and a_answer == "SessionLeaseError"
