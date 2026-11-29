"""A memory death after a DELETE (fifth fix round C2, server side; FILLEND6-1; owner, 2026-11-24, Q5).

The reviewer's scratch tests (``r6audit_FILLEND/test_r6_fillend.py`` T1, T1b) showed that after a
DELETE (``stopped_by: cancel``), a memory death of the job's prover (its in-flight step, or the
DELETE's own final load) was recorded as ``final_check.cause: session_lost``, and the DELETE
answered ``{"cancelled": true, "status": "none"}``: the job had been forgotten by the discard.

Now (owner Q5):
- the job's own memory error sets ``final_check.cause: memory_error`` whatever ``stopped_by`` says
  (``stopped_by`` stays ``cancel``), in the 404 record and in the job's own body; a DELETE whose
  in-flight step died of memory loads nothing on the dead prover;
- a DELETE whose session was discarded during it answers 404 ``session_gone`` with the job's
  record (``fill_job``), as a GET of the discarded session does;
- the client's ``fill_cancel`` raises ``ServerError`` with that body.
"""

from __future__ import annotations

import collections

import asyncio
import threading
import time
import uuid
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.main import app
from server.app.memory import memory_hooks
from server.app.fill.fill_ends import StoppedBy
from server.app.sessions.session_manager import SessionManager
from tests.fill import test_fill_routes as tfr
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_sorry_check import _hammer
from tests.fill.test_fill_final import _ans
from tests.fill.test_fill_end_record import _GoneMgr, _register
from tests.fill.test_fill_final_load_rules import _OomSess

NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
STORE = "Run out of store - interrupting threads"


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _dying(monkeypatch: Any) -> None:
    real = memory_hooks.check_prover_dead
    monkeypatch.setattr(
        memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "dying", False)) or real(s)
    )


def _delete_then(monkeypatch: Any, where: str) -> Any:
    """a (try0, clean), b from a (waits for the final check), c slow. A DELETE lands during c's
    step. ``where``: "final" (the DELETE's final load dies after Poly/ML's line) or "step" (c's
    step, in flight under the DELETE, dies after the line)."""
    _dying(monkeypatch)

    def hammer(s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 2:
            return {"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"]}
        if i == 4:
            time.sleep(0.5)
            if where == "step":
                s.dying = True
        return NONE

    class _Sess(_OomSess):
        dying = False

        def store_lines_since(self, since: float) -> List[str]:
            self.since.append(since)
            return [STORE] if self.dying else []

        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            out = super().load_document(text, *a, **k)
            if where == "final":
                self.dying = True
            return out

    sess = _Sess(
        {(0, "by simp"): _ans(), (2, "using a by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=hammer,
    )

    async def go() -> Any:
        mgr = _GoneMgr()
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))  # c's step runs
        await mgr.fill.cancel_job(sess.session_id, sess, final=True, stopped_by=StoppedBy.CANCEL)
        await asyncio.sleep(0.05)
        return mgr, job

    mgr, job = asyncio.run(go())
    return sess, mgr, job


def test_t1_delete_then_its_final_load_dies_of_memory_the_record_says_memory_error(
    monkeypatch: Any,
) -> None:
    sess, mgr, job = _delete_then(monkeypatch, "final")
    rec = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert sess.since and STORE in rec["error"]
    assert rec["stopped_by"] == "cancel"  # the first end stays
    assert (
        rec["final_check"]["cause"] == "memory_error"
        and rec["final_check"]["status"] == "not_confirmed"
    )
    assert job.final_check["cause"] == "memory_error"  # the job's own record too


def test_t1b_delete_then_the_in_flight_step_dies_of_memory_the_record_says_memory_error(
    monkeypatch: Any,
) -> None:
    sess, mgr, job = _delete_then(monkeypatch, "step")
    rec = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert STORE in rec["error"]
    assert rec["stopped_by"] == "cancel"
    assert (rec["final_check"]["status"], rec["final_check"]["cause"]) == (
        "not_run",
        "memory_error",
    )
    assert sess.loads == []  # the DELETE loaded nothing on the dead prover
    assert (job.final_check["status"], job.final_check["cause"]) == ("not_run", "memory_error")
    assert job.stopped_by is StoppedBy.CANCEL


def test_t1c_control_without_a_delete_the_record_says_memory_error_twice(monkeypatch: Any) -> None:
    """Control: the same final-load death in the job's own end (no DELETE)."""
    real = memory_hooks.check_prover_dead
    monkeypatch.setattr(
        memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "pass2", False)) or real(s)
    )
    sess = _OomSess(
        {(0, "by simp"): _ans(), (2, "using a by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=_hammer({2: "using a by simp"}),
    )

    async def go() -> Any:
        mgr = _GoneMgr()
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr

    mgr = asyncio.run(go())
    rec = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert rec["stopped_by"] == "memory_error" and rec["final_check"]["cause"] == "memory_error"


def test_a_helpers_memory_death_is_not_the_jobs_own(monkeypatch: Any) -> None:
    """A helper session's prover dying of memory leaves the job's own session intact: its final
    check still runs there (A4), so no memory word is put on the check in advance."""
    from server.app.fill import fill_memory  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel

    mgr = tir._FMgr()  # pylint: disable=protected-access
    fj = fs.FillJob(
        session_id=str(uuid.uuid4()),
        text=tir.THREE,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(tir.THREE_CMDS),
    )
    from server.app.memory.prover_judge import Facts, Trigger, judge  # pylint: disable=import-outside-toplevel
    from server.app.memory.prover_records import PolyLine, Record  # pylint: disable=import-outside-toplevel

    verdict = judge(
        Record(rc=1, rc_text="Return code: 1 (ERROR)", lines=(PolyLine(STORE, None),)),
        Trigger("a step", since=1.0),
        Facts("ok"),
    )
    helper = tir._FSess()  # pylint: disable=protected-access
    fill_memory.job_died_of_memory(fj, helper.session_id, verdict)
    assert fj.stopped_by is StoppedBy.MEMORY_ERROR  # the job stopped (C1)
    assert fj.to_dict()["final_check"] is None  # its own session's check is still to run
    own = tir._FSess()  # pylint: disable=protected-access
    fj2 = fs.FillJob(
        session_id=str(own.session_id),
        text=tir.THREE,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(tir.THREE_CMDS),
    )
    fill_memory.job_died_of_memory(fj2, own.session_id, verdict)
    assert fj2.to_dict()["final_check"]["cause"] == "memory_error"


# --- the DELETE route and the client ----------------------------------------------------------------


class _RouteSess(tfr._Session):  # pylint: disable=protected-access
    """The route fake whose sledgehammer step dies of memory once ``die`` is set."""

    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(self) -> None:
        super().__init__(delay=0.4)
        self.dying, self.die, self.loads = False, False, 0
        self.lease_id = "lease-1"

    def sledgehammer_at_command(
        self, index: Any, subgoal: Any, timeout_s: Any, max_proofs: Any, provers: Any, **_k: Any
    ) -> Any:
        out = super().sledgehammer_at_command(index, subgoal, timeout_s, max_proofs, provers)
        self.dying = self.dying or self.die
        return out

    def store_lines_since(self, since: float) -> List[str]:
        return [STORE] if self.dying else []

    def load_document(self, *a: Any, **k: Any) -> Any:
        self.loads += 1
        return super().load_document(*a, **k)

    def close(self) -> None:
        pass


class _RouteMgr(tfr._Manager):  # pylint: disable=protected-access
    """The route fake manager with the real discard_dead / note_ended / missing, whose
    get_session answers the 404 of a session it no longer holds."""

    ENDED_KEEP = 2000
    discard_dead = SessionManager.discard_dead
    note_ended = SessionManager.note_ended
    missing = SessionManager.missing

    def __init__(self, session: Any) -> None:
        super().__init__(session)
        self._lock = threading.Lock()
        self._lru: Dict[Any, Any] = {session.session_id: session}
        self._ended: Dict[Any, Any] = collections.OrderedDict()  # the pool's ended records

    def get_session(self, session_id: Any, lease_id: Any = None, require_lease: bool = True) -> Any:
        sid = uuid.UUID(str(session_id))
        with self._lock:
            held = self._lru.get(sid)
        if held is None:
            raise self.missing(sid, lease_id)
        return held


def _delete_route(monkeypatch: Any) -> Any:
    _dying(monkeypatch)
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    sess = _RouteSess()
    mgr = _RouteMgr(sess)
    app.dependency_overrides[get_session_manager] = (lambda m: lambda: m)(mgr)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post(
                f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                json={"text": tfr.TEXT},
                headers=tfr.LEASE,
            )
            assert r.status_code == 202, r.text
            t0 = time.monotonic()
            while sess.calls == 0 and time.monotonic() - t0 < 10:  # the step is in flight
                time.sleep(0.005)
            sess.die = True  # it dies of memory under the DELETE
            deleted = client.delete(f"/api/v1/sessions/{tfr.SID}/fill_sorries", headers=tfr.LEASE)
            other = client.get(
                f"/api/v1/sessions/{tfr.SID}/fill_sorries", headers={"X-Lease-Id": "lease-2"}
            )
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved
    return sess, deleted, other


def test_a_delete_whose_session_was_discarded_during_it_answers_404_with_the_record(
    monkeypatch: Any,
) -> None:
    sess, r, other = _delete_route(monkeypatch)
    body = r.json()
    assert r.status_code == 404 and body["error"] == "session_gone", r.text
    assert body["state"] == "discarded" and body["retry"] == "new_session"
    rec = body["fill_job"]
    assert rec["stopped_by"] == "cancel" and rec["final_check"]["cause"] == "memory_error"
    assert STORE in rec["error"] and rec["patched_text"] == tfr.TEXT
    assert sess.loads == 1  # the POST's load only: nothing loaded on the dead prover
    assert (
        other.status_code == 404 and "fill_job" not in other.json()
    )  # another lease reads no record


def test_the_clients_fill_cancel_raises_server_error_with_the_record() -> None:
    """``fill_cancel`` raises ``ServerError`` whose ``body`` holds the 404's ``fill_job``."""
    from client._base import ServerError  # pylint: disable=import-outside-toplevel
    from client.async_client import PoolAsyncClient  # pylint: disable=import-outside-toplevel

    record = {
        "status": "error",
        "stopped_by": "cancel",
        "final_check": {"status": "not_run", "cause": "memory_error"},
        "results": [],
        "patched_text": "x",
    }

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE" and request.url.path.endswith("/fill_sorries")
        return httpx.Response(
            404,
            json={
                "error": "session_gone",
                "detail": "session s ended 0 s ago: …",
                "state": "discarded",
                "retry": "new_session",
                "fill_job": record,
            },
        )

    async def go() -> Any:
        client = PoolAsyncClient("http://test")
        client.client = httpx.AsyncClient(
            base_url="http://test", transport=httpx.MockTransport(answer)
        )
        try:
            with pytest.raises(ServerError) as info:
                await client.fill_cancel("s", lease_id="lease-1")
        finally:
            await client.close()
        return info.value

    exc = asyncio.run(go())
    assert exc.status == 404 and exc.error == "session_gone" and exc.retry == "new_session"
    assert exc.body["fill_job"] == record
