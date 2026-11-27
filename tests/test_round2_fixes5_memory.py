"""Fifth fix round, Part B: the sweep's tier read (R3c); its GC test (MEM6-2) went with the GC pass.
Unit-level fakes only: no server, no Isabelle. (Its release-ledger tests went with the ledger in
the replacement round, M1.)
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

# ---- B2 (MEM6-3, MEM6-2; owner Q8-2 (a)) -----------------------------------------------------------

from typing import List  # noqa: E402


# ---- B3 (MEM6-4): value tests of the new rule; R3c with another type than OSError ----------------


def test_b3_r3c_a_tier_read_that_raises_any_error_does_not_stop_the_sweep(monkeypatch):
    """MEM6-4: the fourth round's test raised OSError only (mutant R3c narrowed to it survived)."""
    from tests.test_round2_fixes3_memory import _idle_pool  # noqa: PLC0415
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", cached="critical")

    def broken() -> Any:
        order.append("read")
        raise RuntimeError("the monitor's file parser broke")

    sm.memory.read = broken  # type: ignore[method-assign]
    asyncio.run(sm.sweep.cleanup_once())
    assert order[0] == "read" and order[-1] == "relief", order  # the relief still runs
