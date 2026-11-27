"""One admission or relief at a time (``docs/MEMORY.md``, "Relief").

A create's admission and the relief run under ``manager.relief_lock``, held by the worker thread
that runs them, so each reads after the other's closes: two reliefs never close two idle sessions
where one close admits. The sweep's relief does not wait for the lock: while another admission or
relief runs it skips this pass (that one reads after each close and stops at the same reading).
After a skipped candidate (closed by another path, leased or busy) the relief reads again and
stops if the reading admits. A create cancelled while its admission thread waits for the lock
does nothing once its thread holds it. Lock order: ``relief_lock``, then the pool's lock.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, List

import pytest

from server.app.memory import memory_plan

from tests.test_memory_round_admission import LIMIT_MB, _Idle, _add, _manager, _one


def _slow(sess: Any, seconds: float) -> None:
    orig = sess.close

    def slow_close() -> None:
        time.sleep(seconds)
        orig()

    sess.close = slow_close  # type: ignore[method-assign]


def test_two_reliefs_at_once_close_one_session_where_one_is_enough():
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big, small = _Idle(3000, reading, log), _Idle(2000, reading, log)
    _slow(big, 0.3)
    _add(sm, big, small)
    t1 = threading.Thread(target=memory_plan.relieve, args=(sm, "sweep", "sweep"))
    t1.start()
    time.sleep(0.1)
    memory_plan.relieve(sm, "create", "create")
    t1.join()
    assert big.closed and not small.closed, log


def test_a_vanished_candidate_is_followed_by_a_new_reading(monkeypatch):
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big, small = _Idle(3000, reading, log), _Idle(2000, reading, log)
    _add(sm, big, small)
    real = memory_plan.close_one
    calls: List[Any] = []

    def close_one(manager: Any, sid: Any, why: str, kind: str) -> Any:
        if not calls:  # another path closed the chosen session meanwhile
            with manager._lock:
                manager._lru.pop(big.session_id)
            big.close()
        calls.append(sid)
        return real(manager, sid, why, kind)

    monkeypatch.setattr(memory_plan, "close_one", close_one)
    _snap, admitted = memory_plan.relieve(sm, "create", "create")
    assert admitted and not small.closed, log


def test_a_cancelled_creates_admission_holds_the_lock_until_its_closes_end():
    """The first create's relief is closing (slowly) when its task is cancelled; the next
    create's admission reads only after that close, which admits it: it closes nothing more."""
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big, small = _Idle(3000, reading, log), _Idle(2000, reading, log)
    _slow(big, 0.4)
    _add(sm, big, small)

    async def go() -> Any:
        first = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="A"))
        await asyncio.sleep(0.1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        return await _one(sm)

    got = asyncio.run(go())
    assert type(got).__name__ == "MemoryAwareSession", got
    assert big.closed and not small.closed, log


def test_the_sweeps_relief_skips_while_a_create_relieves():
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big, small = _Idle(3000, reading, log), _Idle(2000, reading, log)
    _slow(big, 0.3)
    _add(sm, big, small)
    t1 = threading.Thread(target=memory_plan.relieve, args=(sm, "create", "create"))
    t1.start()
    time.sleep(0.1)
    t0 = time.time()
    got = memory_plan.relieve_unless_running(sm, "sweep", "sweep")
    took = time.time() - t0
    t1.join()
    assert got is None and took < 0.1 and big.closed and not small.closed, (got, took, log)


def test_the_sweeps_relief_runs_when_nothing_else_does():
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big, small = _Idle(3000, reading, log), _Idle(2000, reading, log)
    _add(sm, big, small)
    got = memory_plan.relieve_unless_running(sm, "sweep", "sweep")
    assert got is not None and big.closed and not small.closed, log
    assert not sm.memory_policy.relief_lock._is_owned()  # released after the pass


def test_a_create_cancelled_before_the_lock_was_free_does_nothing_once_it_has_it():
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big = _Idle(3000, reading, log)
    _add(sm, big)

    async def go() -> None:
        sm.memory_policy.relief_lock.acquire()  # another admission or relief holds it
        a = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="A"))
        await asyncio.sleep(0.2)
        a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await a
        sm.memory_policy.relief_lock.release()
        await asyncio.sleep(0.3)  # the cancelled create's thread gets the lock now

    asyncio.run(go())
    assert not big.closed and not [e for e in log if e.startswith("read")], log


def test_the_relief_lock_is_a_public_reentrant_lock_of_the_manager():
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415
    sm = SessionManager()
    lock = sm.memory_policy.relief_lock
    assert lock.acquire(blocking=False)
    try:
        assert lock.acquire(blocking=False)  # reentrant: the admission's relief takes it again
        lock.release()
    finally:
        lock.release()
