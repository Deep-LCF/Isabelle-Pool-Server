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
    """The reviewer's test_mem5_3, inverted: capacity_now ignores the tier with management off,
    and so does parked_reason now; the step only queues."""
    from server.app.services import memory_gc  # noqa: PLC0415
    from server.app.services.sledgehammer_slots import SledgehammerSlots, SlotWaitExpired  # noqa: PLC0415

    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", managed=False, cached="unknown")

    async def no_gc(_manager: Any, _budget: Any = None) -> int:
        return 0

    monkeypatch.setattr(memory_gc, "sweep", no_gc)
    asyncio.run(sm.cleanup_once())  # the sweep reads the tier whatever the setting (B3)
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
    assert slots.capacity_now() == 1 and seen and seen[0][1] is None, seen
    assert why is None and slots.parked_reason() is None  # queued, never parked


def test_b2_with_management_on_critical_still_parks(monkeypatch):
    """The control: with management on the same tier parks the step (capacity 0)."""
    from server.app.services.sledgehammer_slots import SledgehammerSlots  # noqa: PLC0415
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", managed=True, cached="critical")
    slots = SledgehammerSlots(sm, max_slots=1)
    assert slots.capacity_now() == 0 and slots.parked_reason() == "critical"


# ---- B5 (MEM5-1): the prune reads and writes the ledger in one hold of its lock -----------------



class _HookLock:
    """The ledger's lock, which runs ``hook`` once, right after its first release: another
    thread's close landing the moment the prune lets the lock go."""

    def __init__(self, inner: Any, hook: Any) -> None:
        self.inner, self.hook = inner, hook

    def __enter__(self) -> "_HookLock":
        self.inner.acquire()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.inner.release()
        hook, self.hook = self.hook, None
        if hook is not None:
            hook()


# ---- B3 (MEM5-2; owner Q3 (a)): the relief waits for the GC pass at most its budget -------------


def test_b3_mem5_2_the_relief_starts_within_the_budget_while_a_gc_runs_on(monkeypatch):
    """The reviewer's test_mem5_2, inverted: interval 1 s (budget 0.5 s), one GC of 1.5 s. The
    relief starts within the budget; the GC goes on to its end, and its session is in use while
    the relief runs, so the relief skips it."""
    class _Timed(list):
        t0 = 0.0

        def append(self, item: Any) -> None:
            super().append((item, round(time.time() - self.t0, 2)))

    order: Any = _Timed()
    sm = _idle_pool(monkeypatch, order, "critical", gc_s=1.5, cached="critical")
    sm.sweep_interval = lambda: 1.0  # type: ignore[method-assign]
    in_use_at_relief: List[bool] = []

    def relief(*_a: Any, **_k: Any) -> None:
        in_use_at_relief.append(any(s.in_use for s in sm._lru.values()))  # pylint: disable=protected-access
        order.append("relief")

    sm._relieve_memory_pressure = relief  # type: ignore[method-assign]

    async def go() -> None:
        order.t0 = time.time()
        await sm.cleanup_once()
        running = getattr(sm, "_gc_pass", None)
        if running is not None:
            await running  # the GC goes on after the sweep, to its own end

    asyncio.run(go())
    relief_at = [t for what, t in order if what == "relief"][0]
    gcs = [t for what, t in order if what == "full_gc"]
    assert relief_at < 1.0 and gcs and gcs[0] >= 1.5, (relief_at, gcs)
    assert in_use_at_relief == [True]  # the GC's session is busy: the relief skips it


def test_b3_a_second_sweep_starts_no_gc_while_one_runs(monkeypatch):
    """One GC at a time (the replacement round, M4, replacing two passes): a second sweep while
    the first pass's GC still runs starts no pass and no GC; both sweeps run their relief."""
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", gc_s=0.6, cached="critical")
    sm.sweep_interval = lambda: 0.2  # type: ignore[method-assign]  # budget 0.1 s

    async def go() -> None:
        await sm.cleanup_once()
        await sm.cleanup_once()  # the first pass's GC still runs
        task = getattr(sm, "_gc_pass", None)
        if task is not None:
            await task

    asyncio.run(go())
    assert order.count("full_gc") == 1 and order.count("relief") == 2, order


# ---- B4 (MEM4-4, MEM5-6; owner: before the merge): one credit rule for the dry run and the create -


# ---- B6 (MEM5-7): the named survivors and records --------------------------------------------------


def test_b6_r3c_a_tier_read_that_raises_does_not_stop_the_sweep(monkeypatch):
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", cached="critical")

    def broken() -> Any:
        order.append("read")
        raise OSError("cgroup file gone")

    sm.memory.read = broken  # type: ignore[method-assign]
    asyncio.run(sm.cleanup_once())
    assert order[0] == "read" and order.count("full_gc") == 3 and order[-1] == "relief", order


def test_b6_mem4_3_a_build_at_its_own_provers_cap_is_a_failed_build(fake_build, tmp_path, monkeypatch):  # noqa: F811
    """MEM4-3: Poly/ML at its own cap prints "Run out of store", then "Failed to recover", and
    exits 1; no process fact says memory, so the build is a verdict: 200, success false,
    retry change_input (the same text fails again at the same cap)."""
    from server.app.services import build_verify  # noqa: PLC0415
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
        sm.start_fill(sess, text=tfr.TEXT, commands=tfr.REPORT["commands"], timeout_s=5,
                      max_total_s=60, provers="")
        await asyncio.sleep(0.01)
        sm.max_lease_age = 0.0
        sess.last_activity = 0.0
        await sm.cleanup_once()

    asyncio.run(go())
    gone = sm.missing(sess.session_id, "lease-1").extra()
    assert gone.get("fill_job", {}).get("stopped_by") == "reap", gone
    # the reap lands during the first step, with nothing to check: not_needed (fifth round RV6-2)
    assert (gone["fill_job"]["final_check"]["status"], gone["fill_job"]["final_check"]["cause"]) == (
        "not_needed", None)
    assert "fill_job" not in sm.missing(sess.session_id).extra()  # another caller: none (J11b)
