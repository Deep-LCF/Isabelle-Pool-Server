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
