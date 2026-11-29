"""A used session that goes to a new lease starts clean (``smallstep/clean_start.py``): the previous
holder's fill job, history and report are cleared at acquire and its document reset before the new
holder's first operation; ``reuse_dirty: false`` never hands out a used session; a gateway restart
or an eviction prunes the fill registry."""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1 import outcomes
from server.app.core.config import Timeouts
from server.app.errors import (
    BackendRunningTimeout,
    BackendTimeout,
    Retry,
    SessionLeaseError,
    SessionNotFound,
    SessionPoisoned,
    State,
)
from server.app.main import app
from server.app.smallstep import kept_runs

from tests.fill.test_fill_isolation import (
    A_TEXT,
    B_TEXT,
    NO_SORRY_REPORT,
    _acquire,
    _put_document,
    world,
)
from tests.memory.test_memory_api import LEASE, SID, _session, api  # noqa: F401  (harness)
from tests.smallstep.test_kept_runs import _kept_session


# The isolation and results round (reviewer's brief 2026-11-20, Parts A and B): one section per
# item, each test failing before its fix. The fake is the reviewer's (verify J11): the real
# ``SessionManager``, the real routes through FastAPI's ``TestClient``, a real
# ``MemoryAwareSession`` whose backend calls are faked. No Isabelle, no server.


def _fill_and_wait(client: TestClient, sid: str, lease: str, text: str) -> Dict[str, Any]:
    r = client.post(
        f"/api/v1/sessions/{sid}/fill_sorries",
        json={"text": text, "try0_s": 0, "nitpick_s": 0, "split": False},
        headers={"X-Lease-Id": lease},
    )
    assert r.status_code == 202, r.text
    for _ in range(100):
        st = client.get(
            f"/api/v1/sessions/{sid}/fill_sorries", headers={"X-Lease-Id": lease}
        ).json()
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
        assert (
            client.post(
                f"/api/v1/sessions/{sid}/release", headers={"X-Lease-Id": lease_a}
            ).status_code
            == 200
        )
        assert sm.fill.fill_job(sid) is None  # forgotten with the lease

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
        assert any(
            e["session_id"] == sid for e in client.get("/api/v1/sessions").json()["sessions"]
        )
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
        assert (
            client.post(
                f"/api/v1/sessions/{sid}/release", headers={"X-Lease-Id": lease_a}
            ).status_code
            == 200
        )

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
        from server.app.strict import strict_steps  # pylint: disable=import-outside-toplevel

        loads.append(sess.backend.resets)
        strict_steps.reset_document(sess, "the load's reset", unrun_safe=True)
        sess.last_chunk_report = {
            "report": NO_SORRY_REPORT,
            "execution_time": 0.0,
            "timestamp": 0.0,
        }
        return type("R", (), {"success": True, "error": None, "output": ""})()

    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
        assert (
            client.post(
                f"/api/v1/sessions/{sid}/release", headers={"X-Lease-Id": a["lease_id"]}
            ).status_code
            == 200
        )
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
        assert (
            client.post(
                f"/api/v1/sessions/{sid}/release", headers={"X-Lease-Id": a["lease_id"]}
            ).status_code
            == 200
        )
    with sm._lock:  # pylint: disable=protected-access
        assert (
            sm._find_and_lease_session_locked(  # pylint: disable=protected-access
                lease_id="B", theories=["Main"], field="HOL", reuse_dirty=False
            )
            is None
        )


# --- A4 (J-N2): every session end prunes the fill registry ------------------------------------


def test_a4_a_gateway_restart_prunes_the_fill_registry(world: Any) -> None:
    """A gateway restart ends every session, leased ones included: their jobs went nowhere."""
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)  # still leased: no release
        assert sm.fill.fill_job(sid) is not None
        sm.gateway_life.recover_locked()  # pylint: disable=protected-access
        assert sess.session_id not in sm._lru  # pylint: disable=protected-access
        assert sm.fill.fill_job(sid) is None


def test_a4_an_eviction_prunes_the_fill_registry(world: Any) -> None:
    """The reviewer's case: a job left in the registry when the session left the pool by an
    eviction (here the lease ended without the manager's release, as no path does today)."""
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
    sess.release_lease()
    from server.app.memory import memory_plan  # noqa: PLC0415

    memory_plan.close_one(sm, sess.session_id, "evicted (test)", "memory")  # the relief's close
    assert sess.session_id not in sm._lru  # pylint: disable=protected-access
    assert sm.fill.fill_job(sid) is None


# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts: tests/live/test_full_operation_live.py.
# The evaluation side (F6, and G5's tests of F6 and F7) is in the evaluation repository.

# ----- F13: a session any holder called is never handed out as clean ----------------------------


def test_f13_a_leased_call_marks_the_session_used(api) -> None:  # noqa: F811
    from tests.memory.test_memory_api import _Manager  # pylint: disable=import-outside-toplevel

    sess = _session()
    assert vars(sess).get("used") is None
    r = api(_Manager(sess)).get(f"/api/v1/sessions/{SID}", headers=LEASE)
    assert r.status_code == 200, r.text
    assert vars(sess).get("used") is True


def test_f13_acquire_with_reuse_dirty_false_skips_a_used_session() -> None:
    import uuid  # pylint: disable=import-outside-toplevel

    from server.app.smallstep.session import _Isabelle_Session  # pylint: disable=import-outside-toplevel
    from server.app.sessions.session_manager import SessionManager  # pylint: disable=import-outside-toplevel

    sm = SessionManager()
    key = sm.build_dependency_key(["Main"], "HOL")
    s = _Isabelle_Session(
        session_id=uuid.uuid4(),
        session_theories=["Main"],
        session_field="HOL",
        backend=object(),
        dependency_key=key,
    )
    sm._lru[s.session_id] = s  # pylint: disable=protected-access

    def find(reuse_dirty: bool) -> Any:
        with sm._lock:  # pylint: disable=protected-access
            got = sm._find_and_lease_session_locked(  # pylint: disable=protected-access
                lease_id="B", theories=["Main"], field="HOL", reuse_dirty=reuse_dirty
            )
        if got is not None:
            got.release_lease()
        return got

    assert find(False) is s  # never called: clean
    vars(s)["used"] = True  # a holder called it (enter_theory, verify_chunk, … or a read)
    assert s.command_history == []
    assert find(False) is None
    assert find(True) is s


# The reviewer's pass over the caller-reporting rounds (REVIEW_CALLER_REPORTING.md, CR-2 to
# CR-6): the sweep's reset note reaches one answer, worded for it (CR-2); a failed restore and a
# failed diagnostic answer with the contract's fields (CR-3, owner: a restore of an unknown
# checkpoint is a 404); release says what it cancelled or discarded (CR-4); the lease and id
# refusals say what helps (CR-5); a load's reset that never ran is the 504 it is (CR-6).

# ----- CR-2: the sweep's reset note ------------------------------------------------------------


def _swept(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(Timeouts, "KEEP_MAX_S", 20.0)
    s = _kept_session()
    assert kept_runs.stop_kept_run(s) is True
    return s


def test_cr2_a_failed_step_carries_the_reset_once_worded_for_a_step(monkeypatch) -> None:
    s = _swept(monkeypatch)
    note = outcomes.session_note(s, State.KEPT.value, None, None)
    assert note and "ISABELLE_KEEP_MAX_S" in note and "enter the theory again" in note, note
    assert "this load starts fresh" not in note
    assert outcomes.session_note(s, State.KEPT.value, None, None) is None  # once, not until a load


def test_cr2_enter_theory_carries_the_reset_and_clears_it(monkeypatch) -> None:
    s = _swept(monkeypatch)
    note = outcomes.enter_note(s)
    assert note and "ISABELLE_KEEP_MAX_S" in note and "empty document" in note, note
    assert outcomes.enter_note(s) is None
    assert outcomes.session_note(s, State.KEPT.value, None, None) is None


def test_cr2_the_load_still_says_it_starts_fresh(monkeypatch) -> None:
    from tests.smallstep.test_document_sync import _DOC_V1  # pylint: disable=import-outside-toplevel

    s = _swept(monkeypatch)
    out = s.load_document(_DOC_V1, report=True).output
    assert "ISABELLE_KEEP_MAX_S" in out and "this load starts fresh" in out, out


def test_a_lease_that_ended_without_the_release_hands_no_job_to_the_next_holder(world: Any) -> None:
    """The clear at acquire (``clean_start.new_lease``) forgets the previous holder's fill job
    itself: behind the release's own forget, it is what keeps a lease that ended another way (here
    dropped on the session directly) from handing its job to the next holder."""
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        assert _fill_and_wait(client, sid, a["lease_id"], A_TEXT)["status"] == "done"
        sess.release_lease()  # the lease ends, the release's forget does not run
        assert sm.fill.fill_job(sid) is not None
        b = _acquire(client)
        assert b["session_id"] == sid and b["reused"] is True
        assert sm.fill.fill_job(sid) is None  # forgotten at acquire
        got = client.get(
            f"/api/v1/sessions/{sid}/fill_sorries", headers={"X-Lease-Id": b["lease_id"]}
        )
        assert got.status_code == 404 and got.json()["error"] == "no_fill_job"
