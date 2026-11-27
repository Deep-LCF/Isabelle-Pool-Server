"""An interactive Sledgehammer at critical is refused at once, wherever it would wait
(``docs/MEMORY.md``, "Solvers").

An interactive call (``acquire(parkable=False)``) reads the memory on arrival, before it joins the
queue: at critical it answers 503 ``memory_pressure`` at once (nothing ran), also behind a parked
fill step or with every slot running. It reads again at the head with a free slot (as before) and
when its wait ends with no slot (at critical the memory answer, not "slots busy"). With memory
management off no reading runs at all. The parked reason is a fact about the queue: ``critical``
while a fill step is parked because its reading said so, else None. The 503 carries the reading
that refused.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import time
from typing import Any, List

import pytest

from server.app.automation import sledgehammer_slots as ss
from server.app.errors import MemoryPressure

from tests.test_memory_round_slots import _Mgr


def test_interactive_behind_a_parked_step_at_critical_is_refused_at_once(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)

    async def go() -> Any:
        parked = asyncio.create_task(slots.acquire(parkable=True))
        await asyncio.sleep(0.1)
        t0 = time.time()
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 2.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc, time.time() - t0
        finally:
            parked.cancel()
        return None, 0.0

    got, took = asyncio.run(go())
    assert isinstance(got, MemoryPressure) and took < 0.5, (got, took)


def test_interactive_at_critical_with_every_slot_running_is_refused_at_once():
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        slots._manager.memory.tier = "critical"
        t0 = time.time()
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 2.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc, time.time() - t0
        return None, 0.0

    got, took = asyncio.run(go())
    assert isinstance(got, MemoryPressure) and took < 0.5, (got, took)


def test_interactive_queued_at_ok_is_refused_when_a_slot_frees_at_critical(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 2.0))
        await asyncio.sleep(0.1)
        slots._manager.memory.tier = "critical"
        await slots.release()
        try:
            await asyncio.wait_for(waiter, 1.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    assert isinstance(asyncio.run(go()), MemoryPressure)


def test_interactive_whose_wait_ends_at_critical_gets_the_memory_answer(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 0.4))
        await asyncio.sleep(0.1)
        slots._manager.memory.tier = "critical"
        try:
            await asyncio.wait_for(waiter, 2.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    assert isinstance(asyncio.run(go()), MemoryPressure)


def test_interactive_whose_wait_ends_at_ok_gets_slots_busy(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 0.3)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    got = asyncio.run(go())
    assert isinstance(got, ss.SlotWaitExpired) and got.parked_reason is None, got


def test_interactive_queued_at_ok_takes_the_slot_when_it_frees():
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> int:
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 2.0))
        await asyncio.sleep(0.1)
        await slots.release()
        await asyncio.wait_for(waiter, 1.0)
        return slots.running

    assert asyncio.run(go()) == 1


def test_an_interactive_refusal_does_not_set_the_parked_reason():
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)
    with pytest.raises(MemoryPressure):
        asyncio.run(slots.acquire(parkable=False))
    assert slots.parked_reason() is None


def test_the_refusal_carries_the_reading_that_refused():
    """The 503's facts are built from the snapshot that refused, not from a second reading."""
    got: List[Any] = []

    class _Facts(_Mgr):
        def memory_facts(self, snap: Any = None) -> Any:
            got.append(snap)
            return {"state": "critical"}

    mgr = _Facts("critical")
    slots = ss.SledgehammerSlots(mgr, max_slots=2)
    with pytest.raises(MemoryPressure):
        asyncio.run(slots.acquire(parkable=False))
    assert got and got[0] is not None and got[0] is mgr.memory.last_snapshot, got
    assert mgr.memory.reads == 1, mgr.memory.reads


def test_a_cancelled_parked_step_leaves_no_parked_reason(monkeypatch):
    """A step only queued behind a running one never reads as parked at critical."""
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    mgr = _Mgr("critical")
    slots = ss.SledgehammerSlots(mgr, max_slots=1)

    async def go() -> Any:
        a = asyncio.create_task(slots.acquire(parkable=True))
        await asyncio.sleep(0.1)
        during = slots.parked_reason()
        a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await a
        mgr.memory.tier = "ok"
        await slots.acquire(parkable=False)
        seen: List[Any] = []
        with pytest.raises(ss.SlotWaitExpired) as exc:
            await slots.acquire(parkable=True, on_wait=lambda p, r: seen.append(r),
                                deadline=time.time() + 0.3)
        return during, seen, exc.value.parked_reason, slots.snapshot()["sledgehammer_parked_reason"]

    during, seen, why, snap = asyncio.run(go())
    assert during == "critical"
    assert set(seen) == {None} and why is None and snap is None, (seen, why, snap)


def test_a_parked_step_says_critical_while_parked(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)

    async def go() -> Any:
        a = asyncio.create_task(slots.acquire(parkable=True))
        await asyncio.sleep(0.1)
        try:
            return slots.parked_reason(), slots.snapshot()["sledgehammer_parked_reason"]
        finally:
            a.cancel()

    assert asyncio.run(go()) == ("critical", "critical")


def _release_latency(monkeypatch: Any, managed: bool) -> float:
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok", managed=managed), max_slots=1)

    async def go() -> float:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=1))
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 5))
        await asyncio.sleep(0.05)
        blocker = loop.run_in_executor(None, time.sleep, 1.0)
        await asyncio.sleep(0.12)
        t0 = time.time()
        await slots.release()
        took = time.time() - t0
        await blocker
        await asyncio.wait_for(waiter, 3.0)
        return took

    return asyncio.run(go())


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "unmanaged"])
def test_release_does_not_wait_for_a_queued_callers_reading(monkeypatch, managed):
    """A queued call's reading is never taken under the queue's lock on every wake: a busy
    thread pool does not hold up ``release()``."""
    assert _release_latency(monkeypatch, managed) < 0.1


def test_with_memory_management_off_no_reading_runs():
    mgr = _Mgr("critical", managed=False)
    slots = ss.SledgehammerSlots(mgr, max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 0.2)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    got = asyncio.run(go())
    assert isinstance(got, ss.SlotWaitExpired) and mgr.memory.reads == 0, (got, mgr.memory.reads)
