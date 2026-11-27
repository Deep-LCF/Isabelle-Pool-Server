"""Second fix round C3 (re-audit FILL3-3, FILL3-5): the reviewer's scratch tests N7 and N8
(``r3audit_FILL/test_fill_r3.py``). (N4 and N5, a fill POST during a memory suspension, went with
the suspension: the memory round, sub-decision ①.)

- A4b: a stop waits for the session (``wait_free``), so a probe in flight (no ``inflight``) has
  its try0 proof in the first terminal answer.
- A6: a DELETE in the same event-loop turn as ``start_fill`` (before the job's task first runs)
  ends ``cancelled`` with every row's reason (``cancel_job``'s own ``close_rows``).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from server.app.smallstep import session_ops
from tests import test_isolation_round as tir

_cmd, _FSess, _FMgr, _start = tir._cmd, tir._FSess, tir._FMgr, tir._start  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 5.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def test_n7_a_stop_waits_for_a_probe_in_flight_its_try0_proof_is_in_the_first_terminal_answer() -> None:
    """A4b: the probe (no ``inflight``) runs 0.5 s and finds a try0 proof; a cancel stops the job
    while it runs. The stop waits for the session: the first terminal answer has the proof."""
    class _Slow(_FSess):
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def fill_probe_at_command(self, index: int, subgoal: int, try0_s: int, nitpick_s: int) -> Any:
            self.probing = True  # pylint: disable=attribute-defined-outside-init
            time.sleep(0.5)
            return dict(tir.ATOM, try0="by simp")

    async def go() -> Any:
        mgr, sess = _FMgr(), _Slow()
        job = _start(mgr, sess, 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                     try0_s=1)
        await _until(lambda: getattr(sess, "probing", False))
        await asyncio.sleep(0.05)
        stop = asyncio.create_task(mgr.fill.cancel_job(sess.session_id, sess))
        await _until(lambda: job.status in TERMINAL)
        await stop
        first, busy = job.to_dict(), session_ops.op_lock(sess).locked()
        await asyncio.sleep(0.6)
        return first, busy, job.to_dict()

    first, busy, later = asyncio.run(go())
    r = first["results"][0]
    assert first["status"] == "cancelled" and not busy
    assert r["outcome"] == "proved" and r["method"] == "by simp" and r["stage"] == "try0"
    assert later == first


def test_n8_a_delete_before_the_job_s_task_first_runs_gives_every_row_a_reason() -> None:
    """A6: a cancel in the same event-loop turn as start_fill, before the task's first step:
    ``cancel_job``'s own ``close_rows`` gives every row its reason, and a new job is accepted."""
    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess()
        job = _start(mgr, sess, tir.THREE, tir.THREE_CMDS)
        cancelled = await mgr.fill.cancel_job(sess.session_id, sess, final=True)  # the task never ran
        again = _start(mgr, sess, tir.THREE, tir.THREE_CMDS)
        await _until(lambda: again.status in TERMINAL)
        return cancelled, job, sess, again

    cancelled, job, sess, again = asyncio.run(go())
    assert cancelled is True and job.status == "cancelled" and job.started_at is None
    assert [(r.outcome, r.reason) for r in job.results] == [
        ("skipped", "cancelled before this sorry was tried")] * 3
    assert job.final_check is not None and job.final_check["status"] == "not_needed"
    assert again.status == "done" and len(sess.calls) == 3  # only the second job ran steps


def test_n7b_a_stop_its_own_loop_sees_first_still_keeps_the_probe_s_try0_proof() -> None:
    """The main builder's C1: a stop that sets ``job.cancelled`` at once before its task runs, so
    the job's own loop may see the cancel when the probe returns. The try0 proof
    the probe found still counts (J1), as when a cancel interrupts the probe (``late_probe``)."""
    class _Slow(_FSess):
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def fill_probe_at_command(self, index: int, subgoal: int, try0_s: int, nitpick_s: int) -> Any:
            self.probing = True  # pylint: disable=attribute-defined-outside-init
            time.sleep(0.3)
            return dict(tir.ATOM, try0="by simp")

    async def go() -> Any:
        mgr, sess = _FMgr(), _Slow()
        job = _start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)
        await _until(lambda: getattr(sess, "probing", False))
        job.cancelled, job.error = True, "stopped by a memory error (Out of memory)"  # no cancel_job yet
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict(), sess

    body, sess = asyncio.run(go())
    first, *rest = body["results"]
    assert body["status"] == "error" and first["outcome"] == "proved" and first["stage"] == "try0"
    assert all(r["outcome"] == "skipped" and "not tried" in r["reason"] for r in rest)
    assert not sess.calls  # no hammer step after the stop
