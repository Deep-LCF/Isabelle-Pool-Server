"""Fifth fix round, Part B: shutdown stops the GC pass (MEM6-2) and the sweep's tier read (R3c).
Unit-level fakes only: no server, no Isabelle. (Its release-ledger tests went with the ledger in
the replacement round, M1.)
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

# ---- B2 (MEM6-3, MEM6-2; owner Q8-2 (a)) -----------------------------------------------------------

from typing import List  # noqa: E402


def _gc_log(monkeypatch: Any, sess: Any, seconds: float, log: List[Any], t0: List[float]) -> None:
    def full_gc(_self: Any) -> None:
        log.append(("start", str(sess.session_id)[:4], round(time.time() - t0[0], 2)))
        time.sleep(seconds)
        log.append(("end", str(sess.session_id)[:4], round(time.time() - t0[0], 2)))
    monkeypatch.setattr(type(sess.backend.raw), "full_gc", full_gc, raising=False)


def _pool(monkeypatch: Any, durations: List[float], log: List[Any], t0: List[float],
          interval: float) -> Any:
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests import test_isolation_round as tir  # noqa: PLC0415
    from tests.test_round2_fixes3_memory import _Tier  # noqa: PLC0415
    order: List[str] = []
    sm = SessionManager()
    sm.memory_management_enabled = True
    sm.memory = _Tier("critical", order, "critical")
    for d in durations:
        s = tir._session(sm)  # pylint: disable=protected-access
        s.last_activity = time.time() - 5  # due at warning and above
        _gc_log(monkeypatch, s, d, log, t0)
    sm.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    sm._relieve_memory_pressure = (  # type: ignore[method-assign]
        lambda *_a, **_k: log.append(("relief", round(time.time() - t0[0], 2))))
    sm.gateway = None
    sm.sweep_interval = lambda: interval  # type: ignore[method-assign]
    return sm


async def _all_passes(sm: Any) -> None:
    task = getattr(sm, "_gc_pass", None)
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)


def test_b2_mem6_2_shutdown_stops_the_gc_pass(monkeypatch):
    """The reviewer's test_mem6_2, inverted: shutdown cancels the cleanup task and the pass: no GC
    starts after it, and no pass task is left running."""
    log: List[Any] = []
    t0 = [time.time()]
    sm = _pool(monkeypatch, [0.4, 0.4, 0.4], log, t0, interval=4.0)

    async def go() -> Any:
        t0[0] = time.time()
        task = asyncio.create_task(sm.cleanup_once())
        sm._cleanup_task = task  # pylint: disable=protected-access
        await asyncio.sleep(0.1)
        cancel_at = time.time() - t0[0]
        await sm.shutdown()
        await asyncio.sleep(1.2)
        left = [t for t in [getattr(sm, "_gc_pass", None)] if t is not None and not t.done()]
        return cancel_at, left

    cancel_at, left = asyncio.run(go())
    started_after = [e for e in log if e[0] == "start" and e[2] > cancel_at + 0.05]
    assert started_after == [] and left == [], (log, left)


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
    asyncio.run(sm.cleanup_once())
    assert order[0] == "read" and order.count("full_gc") == 3 and order[-1] == "relief", order

