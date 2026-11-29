"""A DELETE never loses its job's body to a release or a close by the same lease (round 2 fixes6 C2;
the fifth re-audit's FILLEND7-2, a regression of the fifth round's C2).

The owner's Q7 lets a release or a close wait for the end a DELETE runs. The DELETE then hopped to a
thread (``_gone``) before it read the job, and in that hop the waiting release forgot the job: the
DELETE answered ``{"cancelled": true, "status": "none"}`` (after a close, a 404 with no record). The
reviewer's ``test_u4…`` (``r7audit_FILLEND/test_r7_fillend.py``), inverted here. Now the DELETE reads
the job's body before the hop: a release leaves it the body to answer; a close makes it the 404's
``fill_job``, whose document no longer holds ``patched_text`` (the session is gone).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from server.app.errors import SessionGone
from tests.fill import test_fill_routes as tfr


async def _until(pred: Any, limit: float = 10.0) -> None:
    end = time.monotonic() + limit
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.005)


def test_u4_a_delete_with_a_release_of_the_same_lease_keeps_the_jobs_body() -> None:
    from server.app.api.v1.routes import fill as rf  # pylint: disable=import-outside-toplevel
    from server.app.api.v1.routes import sessions as rs  # pylint: disable=import-outside-toplevel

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
        await _until(lambda: sess.in_use)  # its step runs
        delete = asyncio.create_task(rf.fill_cancel(session=sess, session_manager=sm))
        await _until(lambda: job.ending)
        release = asyncio.create_task(
            rs.release_session(str(sess.session_id), sm, x_lease_id="lease-1")
        )
        return await delete, await release

    deleted, released = asyncio.run(go())
    assert deleted["cancelled"] is True
    assert (deleted["status"], deleted["stopped_by"]) == (
        "cancelled",
        "cancel",
    )  # the job's last state
    assert "fill_job" in released


def test_a_delete_with_a_close_of_the_same_lease_answers_404_with_the_jobs_record(
    monkeypatch: Any,
) -> None:
    """The close ends the session while the DELETE hops to read it: the 404 ``session_gone`` carries
    the job's last state for this lease, and says the gone session's document holds no
    patched_text."""
    from server.app.api.v1.routes import fill as rf  # pylint: disable=import-outside-toplevel

    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access
    plain = rf._gone  # pylint: disable=protected-access

    def gone_after_a_close(manager: Any, session: Any) -> Any:
        with manager._lock:  # pylint: disable=protected-access
            manager.pop_ended_locked(session.session_id, "closed by its holder", "lease-1")
        return plain(manager, session)

    monkeypatch.setattr(rf, "_gone", gone_after_a_close)

    async def go() -> Any:
        sm.fill.start_fill(
            sess,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
        await _until(lambda: sess.in_use)
        with pytest.raises(SessionGone) as raised:
            await rf.fill_cancel(session=sess, session_manager=sm)
        return raised.value

    gone = asyncio.run(go())
    record = gone.extra().get("fill_job")
    assert (
        record is not None and record["status"] == "cancelled" and record["stopped_by"] == "cancel"
    )
    assert record["final_check"]["document_holds_patched_text"] is False
    assert "does not hold patched_text" in record["final_check"]["note"]
