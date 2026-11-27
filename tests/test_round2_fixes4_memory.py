"""Fourth fix round, Part B (memory; the reviewer's MEM re-audit of the third fix round,
2026-11-23). Unit-level fakes only: no server, no Isabelle. Each test starts from the reviewer's
scratch test for its finding (``r5audit_MEM/snap2/tests/test_mem5_scratch.py``), inverted."""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from tests.test_round2_fixes3_memory import _idle_pool


# ---- B2 (MEM5-3): with management off a wait for a slot is a queue, never a park -----------------


def test_b2_mem5_3_management_off_a_queued_step_is_not_parked(monkeypatch):
    """The reviewer's test_mem5_3, inverted: with management off the slots read no tier, and
    parked_reason says nothing; the step only queues."""
    from server.app.automation.sledgehammer_slots import SledgehammerSlots, SlotWaitExpired  # noqa: PLC0415

    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", managed=False, cached="unknown")

    asyncio.run(sm.sweep.cleanup_once())  # the sweep reads the tier whatever the setting (B3)
    assert sm.memory.last_state == "critical"
    slots = SledgehammerSlots(sm, max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=True)  # another job's step holds the one slot
        seen: List[Any] = []
        try:
            await slots.acquire(parkable=True, on_wait=lambda p, r: seen.append((p, r)),
                                deadline=time.time() + 0.3)
        except SlotWaitExpired as exc:
            return seen, exc.parked_reason
        return seen, "acquired"

    seen, why = asyncio.run(go())
    assert slots.max_slots == 1 and seen and seen[0][1] is None, seen
    assert why is None and slots.parked_reason() is None  # queued, never parked


def test_b2_with_management_on_critical_still_parks(monkeypatch):
    """The control: with management on a fresh critical reading parks a real step (it waits,
    says ``critical`` while parked, and takes no slot)."""
    from server.app.automation import sledgehammer_slots as ss  # noqa: PLC0415
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", managed=True, cached="critical")
    slots = ss.SledgehammerSlots(sm, max_slots=1)

    async def go() -> Any:
        seen: List[Any] = []
        step = asyncio.create_task(slots.acquire(parkable=True, on_wait=lambda p, r: seen.append(r)))
        await asyncio.sleep(0.2)
        try:
            return slots.parked_reason(), seen, step.done(), slots.running
        finally:
            step.cancel()

    reason, seen, done, running = asyncio.run(go())
    assert reason == "critical" and "critical" in seen and not done and running == 0, (reason, seen)
    assert order.count("read") >= 2  # it read again while parked


# ---- B3 (MEM5-2; owner Q3 (a)): the relief waits for the GC pass at most its budget -------------


# ---- B6 (MEM5-7): the named survivors and records --------------------------------------------------


def test_b6_r3c_a_tier_read_that_raises_does_not_stop_the_sweep(monkeypatch):
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", cached="critical")

    def broken() -> Any:
        order.append("read")
        raise OSError("cgroup file gone")

    sm.memory.read = broken  # type: ignore[method-assign]
    asyncio.run(sm.sweep.cleanup_once())
    assert order[0] == "read" and order[-1] == "relief", order  # the relief still runs


def test_b6_mem4_3_a_build_at_its_own_provers_cap_is_a_failed_build(fake_build, tmp_path, monkeypatch):  # noqa: F811
    """MEM4-3: Poly/ML at its own cap prints "Run out of store", then "Failed to recover", and
    exits 1; no process fact says memory, so the build is a verdict: 200, success false,
    retry change_input (the same text fails again at the same cap)."""
    from server.app.bigstep import build_verify  # noqa: PLC0415
    from tests.test_round2_fixes2_memory import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _big_mgr  # noqa: PLC0415
    monkeypatch.setattr(build_verify, "session_return_code", lambda *_a, **_k: 1)
    mgr, _other = _big_mgr(tmp_path, "ok")
    fake_build["rc"] = 1
    fake_build["err"] = b"Run out of store - interrupting threads\nFailed to recover - exiting\n"
    r = _bigstep(mgr, KILL_THEORY)
    body = r.json()
    assert r.status_code == 200 and body["success"] is False and body["retry"] == "change_input", body


from tests.test_isolation_round2_bigstep import fake_build  # noqa: E402,F401  (fixture)


# ---- C1, the reaper's 404 (the FILL helper's residue, in the sweep's files) --------------------


def test_c1_the_reapers_404_carries_the_jobs_last_state_for_its_lease():
    """A reaped lease's fill job ends with stopped_by "reap"; the holder's next call meets the 404
    session_gone, which carries that job's last state for its lease only (J11b), as a discard's
    404 does (the brief's C1: the fields on the 404 record too)."""
    from tests import test_fill_routes as tfr  # noqa: PLC0415
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access

    async def go() -> None:
        sm.fill.start_fill(sess, text=tfr.TEXT, commands=tfr.REPORT["commands"], timeout_s=5,
                      max_total_s=60, provers="")
        await asyncio.sleep(0.01)
        sm.max_lease_age = 0.0
        sess.last_activity = 0.0
        await sm.sweep.cleanup_once()

    asyncio.run(go())
    gone = sm.missing(sess.session_id, "lease-1").extra()
    assert gone.get("fill_job", {}).get("stopped_by") == "reap", gone
    # the reap lands during the first step, with nothing to check: not_needed (fifth round RV6-2)
    assert (gone["fill_job"]["final_check"]["status"], gone["fill_job"]["final_check"]["cause"]) == (
        "not_needed", None)
    assert "fill_job" not in sm.missing(sess.session_id).extra()  # another caller: none (J11b)
