"""The replacement round C1 (FILLEND7-1; owner, 2026-11-24: the recommendation): in the close, the
reaper also checks that the judged lease has not been used since the judgment (the session's
activity time); if it has, it skips the session this sweep. The reason stays true, and a returning
client keeps its session and its new job. The reviewer's ``r7audit_FILLEND/test_r7_fillend.py``
U1 and U2, with their assertions inverted."""
from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any, List

from server.app.sessions.session_class import MemoryAwareSession
from tests import test_fill_routes as tfr

TERMINAL = ("done", "cancelled", "error")
TEXT2 = 'lemma a: "A" sorry\n(* the holder\'s new text *)\n'


async def _until(pred: Any, limit: float = 10.0) -> None:
    end = time.monotonic() + limit
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.005)


def _session(sid: str) -> MemoryAwareSession:
    return MemoryAwareSession(
        session_id=uuid.UUID(sid), session_theories=[], loaded_theories=["x"],
        dependency_key="k", wrapper_theory=None, session_field="HOL",
        backend=tfr._Backend(), task_group="default")  # pylint: disable=protected-access


def test_c1_u1_inverted_a_lease_used_after_the_judgment_keeps_its_session(monkeypatch: Any) -> None:
    sm, _ = tfr._real_manager_with_job()  # pylint: disable=protected-access
    with sm._lock:  # pylint: disable=protected-access
        sm._lru.clear()  # pylint: disable=protected-access
    one, two = _session("00000000-0000-0000-0000-0000000000b1"), _session("00000000-0000-0000-0000-0000000000b2")
    one.acquire_lease("lease-A1")
    two.acquire_lease("lease-A2")
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[one.session_id] = one  # pylint: disable=protected-access
        sm._lru[two.session_id] = two  # pylint: disable=protected-access
    real_close = sm.close_session

    def queued_close(sid: Any, **kw: Any) -> Any:
        if sid == one.session_id:
            two.update_activity()  # A2's holder came back: its step ended just now
        return real_close(sid, **kw)

    async def go() -> Any:
        sm.max_lease_age = 100.0
        one.last_activity = two.last_activity = time.time() - 200.0
        monkeypatch.setattr(sm, "close_session", queued_close)
        return await sm.sweep.cleanup_once()

    closed = asyncio.run(go())
    assert closed == [one.session_id]  # A1 was idle and is closed
    assert two.session_id in sm._lru and two.lease_id == "lease-A2"  # pylint: disable=protected-access


def test_c1_u2_inverted_a_new_job_of_the_judged_lease_survives_the_sweep(monkeypatch: Any) -> None:
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access
    real_close = sm.close_session
    entered, go_on = threading.Event(), threading.Event()

    def queued_close(sid: Any, **kw: Any) -> Any:
        entered.set()
        go_on.wait(10)
        return real_close(sid, **kw)

    async def go() -> Any:
        old = sm.fill.start_fill(sess, text=tfr.TEXT, commands=tfr.REPORT["commands"], timeout_s=5,
                            max_total_s=60, provers="")
        await _until(lambda: old.status in TERMINAL)
        sm.max_lease_age = 100.0
        sess.last_activity = time.time() - 200.0
        monkeypatch.setattr(sm, "close_session", queued_close)
        sweep = asyncio.create_task(sm.sweep.cleanup_once())
        await _until(entered.is_set)
        new = sm.fill.start_fill(sess, text=TEXT2, commands=tfr.REPORT["commands"], timeout_s=5,
                            max_total_s=60, provers="")
        sess.update_activity()
        go_on.set()
        time.sleep(0.3)  # the close thread runs before the new job's first operation
        closed = await sweep
        await _until(lambda: new.status in TERMINAL)
        return new, closed

    new, closed = asyncio.run(go())
    assert closed == [] and sess.session_id in sm._lru  # pylint: disable=protected-access
    assert new.stopped_by is None and new.status == "done", (new.status, new.stopped_by)
    assert "fill_job" not in sm.missing(sess.session_id, "lease-1").extra()


def test_c3_fillend7_4_a_reaped_sessions_done_job_says_its_document_is_gone(monkeypatch: Any) -> None:
    """FILLEND7-4: the reaper's 404 record of a finished job said the gone session's document held
    patched_text. Every end's record now goes through ``fill_rows.ended_record``."""
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access

    async def go() -> Any:
        job = sm.fill.start_fill(sess, text=tfr.TEXT, commands=tfr.REPORT["commands"], timeout_s=5,
                            max_total_s=60, provers="")
        await _until(lambda: job.status in TERMINAL)
        sm.max_lease_age = 100.0
        sess.last_activity = time.time() - 200.0
        return await sm.sweep.cleanup_once()

    assert asyncio.run(go()) == [sess.session_id]
    rec = sm.missing(sess.session_id, "lease-1").extra()["fill_job"]
    assert rec["final_check"]["document_holds_patched_text"] is False, rec["final_check"]
