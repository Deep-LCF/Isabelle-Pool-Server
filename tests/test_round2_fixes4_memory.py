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
