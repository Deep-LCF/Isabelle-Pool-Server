"""The memory round (design (B)): the Sledgehammer solvers are bounded by a fixed slot count
(``ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER``), with no shrinking by tier, and no new solver starts
while a fresh reading says critical, decided in one place (``SledgehammerSlots.acquire``): an
interactive call is refused (503 ``memory_pressure``, nothing ran), a fill step waits (parks) and
re-reads. With memory management off a wait for a slot is a queue only. ``docs/MEMORY.md``,
"Solvers"."""
from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any, List

import pytest

from server.app.automation import sledgehammer_slots as ss
from server.app.errors import MemoryPressure
from server.app.memory import memory_monitor as mm

MB = 1024 * 1024


class _Monitor:
    """``read`` gives the reading ``tier`` says; ``last_state`` is the cached tier (stale)."""

    def __init__(self, tier: str, cached: str = "ok") -> None:
        self.tier, self.last_state, self.reads = tier, cached, 0
        self.last_snapshot = None

    def read(self) -> Any:
        self.reads += 1
        used = {"ok": 2000, "warning": 10500, "critical": 13500}[self.tier]
        snap = mm.MemorySnapshot(used_bytes=used * MB, limit_bytes=14336 * MB)
        self.last_snapshot, self.last_state = snap, self.tier
        return snap

    def state_for(self, snap: Any) -> str:
        return self.tier


class _Mgr:
    memory_policy = property(lambda self: self)  # the pool and its memory policy, in one fake

    def __init__(self, tier: str, cached: str = "ok", managed: bool = True) -> None:
        self.memory = _Monitor(tier, cached)
        self.memory_management_enabled = managed

    def memory_facts(self, snap: Any = None) -> Any:
        return {"state": self.memory.tier}


def test_the_slot_count_does_not_shrink_with_the_tier():
    assert not hasattr(ss, "STATE_CAPACITY")
    slots = ss.SledgehammerSlots(_Mgr("warning", "warning"), max_slots=3)

    async def go() -> int:
        for _ in range(3):
            await slots.acquire(parkable=False)
        return slots.running

    assert asyncio.run(go()) == 3  # at warning the old capacity was 1


def test_no_new_solver_at_critical_reads_fresh():
    """The cached tier says ok (the last reading was a minute ago); the fresh reading says
    critical: the interactive call is refused and nothing runs."""
    mgr = _Mgr("critical", cached="ok")
    slots = ss.SledgehammerSlots(mgr, max_slots=2)
    with pytest.raises(MemoryPressure):
        asyncio.run(slots.acquire(parkable=False))
    assert slots.running == 0 and mgr.memory.reads >= 1


def test_a_fill_step_parks_at_critical_and_runs_once_the_reading_drops(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    mgr = _Mgr("critical")
    slots = ss.SledgehammerSlots(mgr, max_slots=2)
    seen: List[Any] = []

    async def go() -> Any:
        task = asyncio.create_task(slots.acquire(parkable=True,
                                                 on_wait=lambda p, r: seen.append(r)))
        await asyncio.sleep(0.2)
        parked = not task.done()
        mgr.memory.tier = "ok"
        await asyncio.wait_for(task, 2.0)
        return parked

    assert asyncio.run(go()) and slots.running == 1
    assert "critical" in seen


def test_a_parked_step_whose_deadline_passes_says_critical(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)
    with pytest.raises(ss.SlotWaitExpired) as exc:
        asyncio.run(slots.acquire(parkable=True, deadline=time.time() + 0.2))
    assert exc.value.parked_reason == "critical"


def test_management_off_a_wait_is_a_queue_only():
    slots = ss.SledgehammerSlots(_Mgr("critical", managed=False), max_slots=1)
    asyncio.run(slots.acquire(parkable=False))
    assert slots.running == 1 and slots.parked_reason() is None


def test_the_critical_refusal_is_in_one_place():
    from server.app.api.v1 import deps  # noqa: PLC0415
    from server.app.memory.memory_policy import MemoryPolicy  # noqa: PLC0415
    assert not hasattr(MemoryPolicy, "refuse_heavy_if_critical")
    assert "refuse_heavy_if_critical" not in inspect.getsource(deps)
