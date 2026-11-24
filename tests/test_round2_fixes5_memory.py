"""Fifth fix round, Part B: the sweep's GC passes (MEM6-3, MEM6-2) and its tier read (R3c).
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
    for task in list(getattr(sm, "_gc_passes", []) or [getattr(sm, "_gc_pass", None)]):
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)


def test_b2_mem6_3_a_sweep_while_a_pass_runs_gives_the_other_due_sessions_their_gc(monkeypatch):
    """The reviewer's test_mem6_3, inverted: A's GC takes 1.5 s, B and C are due (0.05 s each),
    budget 0.5 s; the second sweep starts a pass over the due sessions not in a GC, so every due
    session has its GC started before the second relief (L1 before L2 in every sweep)."""
    log: List[Any] = []
    t0 = [time.time()]
    sm = _pool(monkeypatch, [1.5, 0.05, 0.05], log, t0, interval=1.0)

    async def go() -> None:
        t0[0] = time.time()
        await sm.cleanup_once()
        await sm.cleanup_once()
        await _all_passes(sm)

    asyncio.run(go())
    reliefs = [e[1] for e in log if e[0] == "relief"]
    starts = [e for e in log if e[0] == "start"]
    assert len(reliefs) == 2 and len([e for e in starts if e[2] < reliefs[1]]) == 3, log
    assert len({e[1] for e in starts}) == 3  # no session got two GCs


def test_b2_at_most_two_gc_passes_run_at_once(monkeypatch):
    log: List[Any] = []
    t0 = [time.time()]
    sm = _pool(monkeypatch, [0.8, 0.8, 0.8, 0.8], log, t0, interval=0.2)  # budget 0.1 s

    async def go() -> int:
        t0[0] = time.time()
        for _ in range(3):
            await sm.cleanup_once()
        running = len([t for t in getattr(sm, "_gc_passes", []) if not t.done()])
        await _all_passes(sm)
        return running

    running = asyncio.run(go())
    assert running <= 2
    ends = sorted([(e[2], +1) for e in log if e[0] == "start"] + [(e[2], -1) for e in log if e[0] == "end"])
    at_once = peak = 0
    for _t, step in ends:
        at_once += step
        peak = max(peak, at_once)
    assert peak <= 2, log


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
        left = [t for t in (getattr(sm, "_gc_passes", None) or [getattr(sm, "_gc_pass", None)])
                if t is not None and not t.done()]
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

