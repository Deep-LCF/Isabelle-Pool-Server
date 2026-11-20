"""The isolation and results round (reviewer's brief 2026-11-20, Parts A and B): one section per
item, each test failing before its fix. The fake is the reviewer's (verify J11): the real
``SessionManager``, the real routes through FastAPI's ``TestClient``, a real
``MemoryAwareSession`` whose backend calls are faked. No Isabelle, no server."""

from __future__ import annotations

import contextlib
import time
import uuid
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from server.app.dependencies import get_heap_pool, get_session_manager
from server.app.main import app
from server.app.services.session_manager import SessionManager
from server.app.services.session_memory import MemoryAwareSession

A_TEXT = 'lemma secret_of_A: "A" sorry\n'
B_TEXT = 'lemma b: "True" by simp\n'

SORRY_REPORT = {
    "success": True,
    "commands": [
        {"i": 2, "kind": "lemma", "line": 1, "node_line": 2,
         "range": {"start": {"line": 2, "col": 1}, "end": {"line": 2, "col": 22}}},
        {"i": 4, "kind": "sorry", "line": 1, "node_line": 2,
         "range": {"start": {"line": 2, "col": 24}, "end": {"line": 2, "col": 29}}},
    ],
}
NO_SORRY_REPORT = {"success": True, "commands": [SORRY_REPORT["commands"][0]]}


class _Backend:
    """Runs each call at once in the caller's thread; ``raw`` records the resets."""

    def __init__(self) -> None:
        self.resets = 0
        self.raw = type("Raw", (), {"reset": lambda _self: self._reset(),
                                    "current_thy_name_string": lambda _self: "T"})()

    def _reset(self) -> None:
        self.resets += 1

    def submit(self, fn: Any) -> Any:
        import concurrent.futures  # pylint: disable=import-outside-toplevel
        fut: Any = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001  pylint: disable=broad-exception-caught
            fut.set_exception(e)
        return fut

    def close(self) -> None:
        pass


def _session(sm: SessionManager) -> MemoryAwareSession:
    key = sm.build_dependency_key(["Main"], "HOL")
    s = MemoryAwareSession(session_id=uuid.uuid4(), session_theories=["Main"], loaded_theories=["Main"],
                           dependency_key=key, wrapper_theory=None, session_field="HOL",
                           backend=_Backend(), task_group="default")

    def load_document(text: str, *_a: Any, **_k: Any) -> Any:
        rep = SORRY_REPORT if "sorry" in text else NO_SORRY_REPORT
        s.last_chunk_report = {"report": rep, "execution_time": 0.01, "timestamp": time.time()}
        s.command_history.append({"type": "document_load", "command": text[:40], "success": True})
        return type("R", (), {"success": True, "error": None})()

    s.load_document = load_document  # type: ignore[method-assign]
    s.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True, "subgoals": 1, "results": ["Try this: by (simp add: A_private_fact) (1 ms)"]}
    s.check_prover_dead = lambda *a, **k: False  # type: ignore[method-assign]
    s.maybe_probe_mem = lambda *a, **k: False  # type: ignore[method-assign]
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s


@contextlib.asynccontextmanager
async def _no_lifespan(_app: Any) -> Any:
    yield


@pytest.fixture()
def world() -> Any:
    saved = app.router.lifespan_context
    app.router.lifespan_context = _no_lifespan
    sm = SessionManager()
    sm.memory_management_enabled = False
    sess = _session(sm)
    app.dependency_overrides[get_session_manager] = lambda: sm
    app.dependency_overrides[get_heap_pool] = lambda: object()
    try:
        yield sm, sess
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.dependency_overrides.pop(get_heap_pool, None)
        app.router.lifespan_context = saved


def _acquire(client: TestClient, **extra: Any) -> Dict[str, Any]:
    r = client.post("/api/v1/sessions/acquire", json={"theories": ["Main"], "field": "HOL", **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _fill_and_wait(client: TestClient, sid: str, lease: str, text: str) -> Dict[str, Any]:
    r = client.post(f"/api/v1/sessions/{sid}/fill_sorries",
                    json={"text": text, "try0_s": 0, "nitpick_s": 0, "split": False},
                    headers={"X-Lease-Id": lease})
    assert r.status_code == 202, r.text
    for _ in range(100):
        st = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers={"X-Lease-Id": lease}).json()
        if st["status"] in ("done", "cancelled", "error"):
            return st
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# --- A1 (J11): a fill job ends with its lease ------------------------------------------------


def test_a1_the_next_holder_never_reads_the_previous_holder_s_fill_job(world: Any) -> None:
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, lease_a = a["session_id"], a["lease_id"]
        assert sid == str(sess.session_id)
        st = _fill_and_wait(client, sid, lease_a, A_TEXT)
        assert st["status"] == "done" and "A_private_fact" in st["patched_text"]
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": lease_a}).status_code == 200
        assert sm.fill_job(sid) is None  # forgotten with the lease

        b = _acquire(client)  # client B, the default reuse_dirty=True: the same session
        hb = {"X-Lease-Id": b["lease_id"]}
        assert b["session_id"] == sid and b["reused"] is True
        got = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=hb)
        assert got.status_code == 404 and got.json()["error"] == "no_fill_job"
        d = client.delete(f"/api/v1/sessions/{sid}/fill_sorries", headers=hb)
        assert d.status_code == 200 and d.json() == {"cancelled": False, "status": "none"}


def test_a1_a_post_with_no_sorry_forgets_the_older_job(world: Any) -> None:
    _sm, _sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
        p = client.post(f"/api/v1/sessions/{sid}/fill_sorries", json={"text": B_TEXT}, headers=h)
        assert p.status_code == 200 and p.json()["n"] == 0
        g = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=h)
        assert g.status_code == 404 and "secret_of_A" not in g.text


# --- A2 (J11b): the 404 session_gone gives the fill job to the holder's lease only -------------


def test_a2_session_gone_gives_the_fill_job_only_to_the_lease_that_held_it(world: Any) -> None:
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, lease_a = a["session_id"], a["lease_id"]
        assert any(e["session_id"] == sid for e in client.get("/api/v1/sessions").json()["sessions"])
        _fill_and_wait(client, sid, lease_a, A_TEXT)
        assert sm.discard_dead(sess.session_id, reason="prover_died") is True
        for path in (f"/api/v1/sessions/{sid}/fill_sorries", f"/api/v1/sessions/{sid}"):
            other = client.get(path, headers={"X-Lease-Id": "not-a-lease"})
            assert other.status_code == 404 and other.json()["error"] == "session_gone"
            assert "fill_job" not in other.json() and "A_private_fact" not in other.text
        own = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers={"X-Lease-Id": lease_a})
        assert own.status_code == 404 and own.json()["error"] == "session_gone"
        assert "A_private_fact" in own.json()["fill_job"]["patched_text"]  # G18 kept for the holder
        assert lease_a not in str(sm.__dict__["_ended"])  # only a hash of the lease is kept


# --- A3 (J-N1, owner's option (a)): a used session that goes to a new lease starts clean ------


def _put_document(client: TestClient, sid: str, lease: str, text: str) -> Any:
    return client.put(f"/api/v1/sessions/{sid}/document", json={"text": text, "report": True},
                      headers={"X-Lease-Id": lease})


def test_a3_the_next_holder_sees_nothing_of_the_previous_holder(world: Any) -> None:
    sm, sess = world
    sess.save_checkpoint = lambda *a, **k: None  # type: ignore[method-assign]
    sess.checkpoints[1] = time.time()  # A's checkpoint
    sources: list = []

    def get_source() -> Any:  # the document as the backend holds it: A's text until a reset
        sources.append(sess.backend.resets)
        return "" if sess.backend.resets else "theory T imports Main begin\n" + A_TEXT

    sess.get_source = get_source  # type: ignore[method-assign]
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, lease_a = a["session_id"], a["lease_id"]
        _fill_and_wait(client, sid, lease_a, A_TEXT)  # A's load, history, report and fill job
        assert sess.command_history and sess.last_chunk_report
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": lease_a}).status_code == 200

        b = _acquire(client)  # the default reuse_dirty=True gives B the same session
        hb = {"X-Lease-Id": b["lease_id"]}
        assert b["session_id"] == sid and b["reused"] is True
        h = client.get(f"/api/v1/sessions/{sid}/history", headers=hb)
        assert h.status_code == 200 and h.json()["history"] == []
        lr = client.get(f"/api/v1/sessions/{sid}/last_report", headers=hb)
        assert lr.status_code == 404 and "secret_of_A" not in lr.text
        info = client.get(f"/api/v1/sessions/{sid}", headers=hb).json()
        assert info["commands_executed"] == 0 and info["checkpoints"] == 0
        assert client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=hb).status_code == 404
        src = client.get(f"/api/v1/sessions/{sid}/source", headers=hb)
        assert src.status_code == 200 and "secret_of_A" not in src.text  # reset before the read
        assert sess.backend.resets == 1 and sources == [1]
        client.get(f"/api/v1/sessions/{sid}/source", headers=hb)
        assert sess.backend.resets == 1  # owed once


def test_a3_a_load_as_the_first_call_resets_once(world: Any) -> None:
    """A whole-document load resets by itself: no second reset before it."""
    sm, sess = world
    loads: list = []

    def load_document(text: str, *_a: Any, **_k: Any) -> Any:  # the reset path of a real load
        from server.app.services import strict_steps  # pylint: disable=import-outside-toplevel
        loads.append(sess.backend.resets)
        strict_steps.reset_document(sess, "the load's reset", unrun_safe=True)
        sess.last_chunk_report = {"report": NO_SORRY_REPORT, "execution_time": 0.0, "timestamp": 0.0}
        return type("R", (), {"success": True, "error": None, "output": ""})()

    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": a["lease_id"]}).status_code == 200
        b = _acquire(client)
        sess.load_document = load_document  # type: ignore[method-assign]
        r = _put_document(client, sid, b["lease_id"], "theory T imports Main begin\n" + B_TEXT)
        assert r.status_code == 200, r.text
        assert loads == [0] and sess.backend.resets == 1  # the load's own reset, not two


def test_a3_reuse_dirty_false_still_skips_a_used_session(world: Any) -> None:
    sm, _sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        client.get(f"/api/v1/sessions/{sid}/history", headers={"X-Lease-Id": a["lease_id"]})
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": a["lease_id"]}).status_code == 200
    with sm._lock:  # pylint: disable=protected-access
        assert sm._find_and_lease_session_locked(  # pylint: disable=protected-access
            lease_id="B", theories=["Main"], field="HOL", reuse_dirty=False) is None


# --- A4 (J-N2): every session end prunes the fill registry ------------------------------------


def test_a4_a_gateway_restart_prunes_the_fill_registry(world: Any) -> None:
    """A gateway restart ends every session, leased ones included: their jobs went nowhere."""
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)  # still leased: no release
        assert sm.fill_job(sid) is not None
        sm._recover_gateway_locked()  # pylint: disable=protected-access
        assert sess.session_id not in sm._lru  # pylint: disable=protected-access
        assert sm.fill_job(sid) is None


def test_a4_an_eviction_prunes_the_fill_registry(world: Any) -> None:
    """The reviewer's case: a job left in the registry when the session left the pool by an
    eviction (here the lease ended without the manager's release, as no path does today)."""
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
    sess.release_lease()
    with sm._lock:  # pylint: disable=protected-access
        popped = sm._pop_evictable_locked()  # pylint: disable=protected-access
    assert popped is not None and str(popped[0]) == sid
    assert sm.fill_job(sid) is None
