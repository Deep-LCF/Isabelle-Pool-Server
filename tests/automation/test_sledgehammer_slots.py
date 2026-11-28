"""The server-wide Sledgehammer slots (``automation/sledgehammer_slots.py``): a fixed count, the waits
and their deadlines."""

from __future__ import annotations

import pytest


# Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), waits and snapshots:
#
# - IR-52: a lookup that met an outdated snapshot reached the client as 500 on six routes
#   (reviewer L's ``l1``); it is now 409 ``snapshot_outdated`` with ``Retry-After``.

def test_ir55_the_slot_wait_shares_the_requests_deadline() -> None:
    """The lock wait used part of the budget: the slot wait gets only the rest, and its 409
    names the slot shortage, not the session."""
    import asyncio
    import time
    from types import SimpleNamespace

    from server.app.api.v1 import deps
    from server.app.errors import SlotsBusyError
    from server.app.automation.sledgehammer_slots import SledgehammerSlots

    slots = SledgehammerSlots(SimpleNamespace(memory_management_enabled=False), max_slots=1)
    slots.running = 1  # every slot taken elsewhere

    async def go() -> float:
        async with deps.sledgehammer_slot(SimpleNamespace(slots=slots), 0.4) as take:  # type: ignore[arg-type]
            await asyncio.sleep(0.3)  # the lock wait
            t0 = time.time()
            with pytest.raises(SlotsBusyError) as exc:
                await take()
            assert exc.value.error_word == "sledgehammer_slots_busy"
            return time.time() - t0

    assert asyncio.run(go()) < 0.25  # the rest of 0.4 s, not a second 0.4 s
