"""The seventh round, item 10 (END8-5): the reviewer's V2 and V9 (``SP/r8audit_END/test_r8_end.py``),
which kill two mutants every earlier test let live: C1-m4 (the reaper's pre-cancel re-check
without the activity time) and C3-m5 (``job.final_loads`` never counted)."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from server.app.fill import fill_final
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
        box["new"] = sm.fill.start_fill(sess, text=TEXT2, commands=tfr.REPORT["commands"], timeout_s=5,
                                   max_total_s=60, provers="")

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
    print("\nV2 closed:", [str(s)[-4:] for s in closed], "| the second holder's new job:", new.status,
          new.stopped_by, "| its session in the pool:", sess.session_id in sm._lru)  # pylint: disable=protected-access
    assert closed == [first.session_id]
    assert new.stopped_by is None and new.status == "done"
    assert sess.session_id in sm._lru  # pylint: disable=protected-access



def test_v9_a_final_load_that_raises_counts_its_load() -> None:
    """``job.final_loads`` feeds the discard record's ``loads`` (FILLEND7-3, via ``provisional``) and
    the generic error path's ``loads``. The builder's FILLEND7-3 test sets ``final_loads`` by hand,
    so a mutant that never counts (C3-m5) passes every test. Here a real final load raises."""
    from tests import test_isolation_round as tir  # pylint: disable=import-outside-toplevel
    from tests import test_round2_fixes6_a3 as a3  # pylint: disable=import-outside-toplevel
    from tests import test_round2_fixes6_c3 as c3  # pylint: disable=import-outside-toplevel

    class Boom(a3.Sess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            raise RuntimeError("boom: the gateway failed mid-load")

    job, _t, _leaves = c3._split_job()  # pylint: disable=protected-access
    asyncio.run(fill_final.run(tir._FMgr().fill, job, Boom({}, [])))  # pylint: disable=protected-access
    print("\nV9 final_check:", job.final_check, "| final_loads:", job.final_loads)
    assert job.final_check["loads"] == 1  # type: ignore[index]
