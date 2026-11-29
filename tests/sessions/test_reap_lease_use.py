"""The reaper re-judges a session in its close (``sessions/reap.py``): a lease used after the judgment,
or a new job of the judged lease, keeps its session; a job started before the reaper's cancel is not
cancelled."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any, List

from server.app.sessions.session_class import MemoryAwareSession

from tests.fill import test_fill_routes as tfr


# The replacement round C1 (FILLEND7-1; owner, 2026-11-24: the recommendation): in the close, the
# reaper also checks that the judged lease has not been used since the judgment (the session's
# activity time); if it has, it skips the session this sweep. The reason stays true, and a returning
# client keeps its session and its new job. The reviewer's ``r7audit_FILLEND/test_r7_fillend.py``
# U1 and U2, with their assertions inverted.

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
        session_id=uuid.UUID(sid),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=tfr._Backend(),
        task_group="default",
    )  # pylint: disable=protected-access


def test_c1_u1_inverted_a_lease_used_after_the_judgment_keeps_its_session(monkeypatch: Any) -> None:
    sm, _ = tfr._real_manager_with_job()  # pylint: disable=protected-access
    with sm._lock:  # pylint: disable=protected-access
        sm._lru.clear()  # pylint: disable=protected-access
    one, two = (
        _session("00000000-0000-0000-0000-0000000000b1"),
        _session("00000000-0000-0000-0000-0000000000b2"),
    )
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
        old = sm.fill.start_fill(
            sess,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
        await _until(lambda: old.status in TERMINAL)
        sm.max_lease_age = 100.0
        sess.last_activity = time.time() - 200.0
        monkeypatch.setattr(sm, "close_session", queued_close)
        sweep = asyncio.create_task(sm.sweep.cleanup_once())
        await _until(entered.is_set)
        new = sm.fill.start_fill(
            sess,
            text=TEXT2,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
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


def test_c3_fillend7_4_a_reaped_sessions_done_job_says_its_document_is_gone(
    monkeypatch: Any,
) -> None:
    """FILLEND7-4: the reaper's 404 record of a finished job said the gone session's document held
    patched_text. Every end's record now goes through ``fill_rows.ended_record``."""
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access

    async def go() -> Any:
        job = sm.fill.start_fill(
            sess,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
        await _until(lambda: job.status in TERMINAL)
        sm.max_lease_age = 100.0
        sess.last_activity = time.time() - 200.0
        return await sm.sweep.cleanup_once()

    assert asyncio.run(go()) == [sess.session_id]
    rec = sm.missing(sess.session_id, "lease-1").extra()["fill_job"]
    assert rec["final_check"]["document_holds_patched_text"] is False, rec["final_check"]


# The seventh round, item 10 (END8-5): the reviewer's V2 and V9 (``SP/r8audit_END/test_r8_end.py``),
# which kill two mutants every earlier test let live: C1-m4 (the reaper's pre-cancel re-check
# without the activity time) and C3-m5 (``job.final_loads`` never counted).


def test_v2_a_new_job_started_before_the_reapers_cancel_is_not_cancelled(monkeypatch: Any) -> None:
    """Two leased sessions are judged idle. While the first one's close runs, the second one's
    holder comes back and starts a new fill job (its POST's load moves the activity time). The
    reaper's re-check before the cancel (reap.still_judged, with the judged activity time) must
    skip the second session: its new job runs on and the session stays. This holds on ca3927d; it
    kills the mutant C1-m4 (the pre-cancel check without the activity time), which the builder's
    tests let live: with it, the reaper cancels the new job, reads the activity again after its
    cancel, and closes the session."""
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access
    first = _session("00000000-0000-0000-0000-0000000000d1")
    first.acquire_lease("lease-D1")
    with sm._lock:  # pylint: disable=protected-access
        sm._lru.move_to_end(sess.session_id)  # pylint: disable=protected-access
        sm._lru[first.session_id] = first  # pylint: disable=protected-access
        sm._lru.move_to_end(first.session_id, last=False)  # pylint: disable=protected-access
    real_close = sm.close_session
    box: dict = {}

    def queued_close(sid: Any, **kw: Any) -> Any:
        if sid == first.session_id:  # the holder of the second session came back meanwhile
            fut = asyncio.run_coroutine_threadsafe(_start_new(), box["loop"])
            fut.result(5)
        return real_close(sid, **kw)

    async def _start_new() -> None:
        sess.update_activity()  # its POST's load (session.load_document) moves the activity time
        box["new"] = sm.fill.start_fill(
            sess,
            text=TEXT2,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )

    async def go() -> Any:
        box["loop"] = asyncio.get_running_loop()
        sm.max_lease_age = 100.0
        first.last_activity = sess.last_activity = time.time() - 200.0
        monkeypatch.setattr(sm, "close_session", queued_close)
        closed = await sm.sweep.cleanup_once()
        new = box["new"]
        await _until(lambda: new.status in TERMINAL)
        return closed, new

    closed, new = asyncio.run(go())
    print(
        "\nV2 closed:",
        [str(s)[-4:] for s in closed],
        "| the second holder's new job:",
        new.status,
        new.stopped_by,
        "| its session in the pool:",
        sess.session_id in sm._lru,
    )  # pylint: disable=protected-access
    assert closed == [first.session_id]
    assert new.stopped_by is None and new.status == "done"
    assert sess.session_id in sm._lru  # pylint: disable=protected-access
