"""Fourth fix round, Part B (memory; the reviewer's MEM re-audit of the third fix round,
2026-11-23). Unit-level fakes only: no server, no Isabelle. Each test starts from the reviewer's
scratch test for its finding (``r5audit_MEM/snap2/tests/test_mem5_scratch.py``), inverted."""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from tests.test_round2_fixes2_memory import MB, _IdleSession, _create_manager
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

import sys  # noqa: E402
import threading  # noqa: E402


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


def test_b5_mem5_1a_a_release_noted_when_the_prune_lets_the_lock_go_is_kept(monkeypatch):
    """The reviewer's test_mem5_1a, inverted, with the interleaving forced at the lock itself (not
    at an inner function): a close noted right after the prune's first release of the lock stays."""
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()  # the reading at both closes
    sm.note_release(_IdleSession(3000, lambda: None))  # X ended
    late = _IdleSession(2000, lambda: None)  # Y ends while the prune runs
    lock, ledger = sm._ledger()  # pylint: disable=protected-access
    sm.__dict__["_release_ledger"] = (_HookLock(lock, lambda: sm.note_release(late)), ledger)
    sm.prune_release_ledger(sm.memory.read())
    pending = sm.pending_release_bytes(sm.memory.read()) / MB
    assert len(ledger) == 2 and pending == 5000, (len(ledger), pending)


def test_b5_mem5_1b_real_threads_lose_no_ledger_entry(monkeypatch):
    """The reviewer's test_mem5_1b, inverted: one thread notes releases, one prunes against a
    real reading in a loop (nothing expires or shows freed), with a 1 µs switch interval."""
    from server.app.core.config import Memory  # noqa: PLC0415
    monkeypatch.setattr(Memory, "RELEASE_LEDGER_S", 3600.0)  # the race alone: nothing expires
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()
    snap = sm.memory.read()
    n = 5000
    done = threading.Event()
    sess = _IdleSession(10, lambda: None)

    def closer() -> None:
        for _ in range(n):
            sm.note_release(sess)
        done.set()

    def pruner() -> None:
        while not done.is_set():
            sm.prune_release_ledger(snap)

    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=pruner), threading.Thread(target=closer)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(old)
    _lock, ledger = sm._ledger()  # pylint: disable=protected-access
    assert len(ledger) == n, n - len(ledger)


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


def test_b3_a_second_sweep_gives_another_due_session_its_gc_while_one_runs(monkeypatch):
    """Since the fifth fix round (owner Q8-2 (a), MEM6-3) the second sweep starts its own pass
    over the due sessions not already in a GC: two GCs, on two sessions, each its own."""
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", gc_s=0.6, cached="critical")
    sm.sweep_interval = lambda: 0.2  # type: ignore[method-assign]  # budget 0.1 s

    async def go() -> None:
        await sm.cleanup_once()
        await sm.cleanup_once()  # the first pass's GC still runs
        for task in list(getattr(sm, "_gc_passes", [])):
            await task

    asyncio.run(go())
    assert order.count("full_gc") == 2 and order.count("relief") == 2, order


# ---- B4 (MEM4-4, MEM5-6; owner: before the merge): one credit rule for the dry run and the create -


def test_b4_mem5_6_the_facts_and_the_create_agree(monkeypatch):
    """The reviewer's test_mem5_6, inverted: X ended with 300 MB not yet shown freed; Y, idle and
    unleased, holds 300 MB; 10500 of 14336 MB. The facts count Y's eviction and X's credit; the
    create evicts Y and reads 10200: the drop is Y's (each drop taken once, in end order), X keeps
    its 300 MB: 10200 - 300 + 2048 = 11948, admitted, as the facts said."""
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()
    sm.note_release(_IdleSession(300, lambda: None))  # X
    idle = _IdleSession(300, lambda: reading.update(mb=reading["mb"] - 300))  # Y
    sm._lru[idle.session_id] = idle  # pylint: disable=protected-access
    said = sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]

    async def create() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id="L1")  # pylint: disable=protected-access
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(create())
    if hasattr(got, "close"):
        got.close()
    assert said["admit"] is True and idle.closed, said
    assert type(got).__name__ != "MemoryPressure", got  # the create agrees with the facts


def test_b4_mem4_4_two_closes_one_gone_credit_the_other(monkeypatch):
    """The reviewer's test_mem4_4 under the fifth round's rule (B1, liveness): two 3000 MB closes,
    one prover gone: the other's 3000 MB stays; both gone: none."""
    from tests.test_round2_fixes2_memory import _ended, _ledger_manager  # noqa: PLC0415
    from tests.test_round2_fixes5_memory import live_table, with_prover  # noqa: PLC0415
    table = live_table(monkeypatch)
    sm, snap = _ledger_manager(11500)
    a, b = with_prover(_ended(3000), table), with_prover(_ended(3000), table)
    sm.note_release(a)
    sm.note_release(b)
    assert sm.pending_release_bytes(snap(11500, 14336)) / MB == 6000
    table.discard(a.ml_pid)
    assert sm.pending_release_bytes(snap(8500, 14336)) / MB == 3000
    table.discard(b.ml_pid)
    assert sm.pending_release_bytes(snap(5500, 14336)) / MB == 0


def test_b4_a_free_elsewhere_takes_nothing_from_a_live_provers_credit(monkeypatch):
    """Under the fifth round's rule no drop is taken at all: a free elsewhere leaves Y's credit."""
    from tests.test_round2_fixes2_memory import _ended, _ledger_manager  # noqa: PLC0415
    from tests.test_round2_fixes5_memory import live_table, with_prover  # noqa: PLC0415
    table = live_table(monkeypatch)
    sm, snap = _ledger_manager(10500)
    x = with_prover(_ended(3000), table)
    sm.note_release(x)
    table.discard(x.ml_pid)  # X shows freed
    sm.note_release(with_prover(_ended(2000), table))  # Y
    assert sm.pending_release_bytes(snap(7500, 14336)) / MB == 2000
    assert sm.pending_release_bytes(snap(5500, 14336)) / MB == 2000


# ---- B6 (MEM5-7): the named survivors and records --------------------------------------------------


def _one_ended(monkeypatch: Any, credit_mb: float) -> Any:
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()
    sm.note_release(_IdleSession(credit_mb, lambda: None))
    return sm


def test_b6_build_headroom_takes_the_credit(monkeypatch):
    """The reviewer's killer of R5_B3c: 10500 - 3000 + 4096 = 11596; 12185.6 - 11596 = 589.6 MB."""
    build = _one_ended(monkeypatch, 3000).memory_facts()["admission"]["build"]
    assert build == {"admit": True, "headroom_mb": 589.6}, build


def test_b6_build_admit_takes_the_credit_once(monkeypatch):
    """The reviewer's killer of R1g (a double credit that admits): 10500 - 2000 + 4096 = 12596 >
    12185.6: refused, headroom -410.4 MB; admit and headroom from one ledger value."""
    build = _one_ended(monkeypatch, 2000).memory_facts()["admission"]["build"]
    assert build == {"admit": False, "headroom_mb": -410.4}, build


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
