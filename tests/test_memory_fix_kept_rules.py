"""Kept memory rules whose only tests went with removed mechanisms.

- Shutdown cancels the background sweep: a server stop does not wait for the sweep's loop.
- A closed session's prover is not read: a memory answer for a discarded session does not wait on
  a closed backend (``session_memory.read_memory``).
- A session leased between the relief's choice and its close is kept: ``memory_plan.close_one``
  checks the lease and the operation again under the pool's lock, where ``acquire`` leases, so a
  leased session is never closed for memory.
"""
from __future__ import annotations

import asyncio
from typing import Any, List, Tuple

from server.app.memory import memory_plan
from server.app.sessions.session_manager import SessionManager
from server.app.smallstep.session import SessionStatus

from tests.test_memory_round_admission import LIMIT_MB, _Idle, _add, _manager
from tests.test_memory_round_heap import _Raw, _session


def test_shutdown_cancels_the_sweep() -> None:
    sm = SessionManager()

    async def go() -> Tuple["asyncio.Task[None]", float, bool]:
        started = asyncio.Event()

        async def sweep_forever() -> None:
            started.set()
            while True:
                await asyncio.sleep(0.05)

        sm.sweep._task = asyncio.create_task(sweep_forever())  # pylint: disable=protected-access
        await started.wait()
        task = sm.sweep._task  # pylint: disable=protected-access
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        done, _ = await asyncio.wait({asyncio.ensure_future(sm.shutdown())}, timeout=2.0)
        return task, loop.time() - t0, bool(done)

    task, took, finished = asyncio.run(go())
    assert finished and took < 1.0, (finished, took)
    assert task.cancelled()


def test_a_closed_sessions_prover_is_not_read() -> None:
    raw = _Raw()
    s = _session(raw)
    s.status = SessionStatus.CLOSED
    assert s.prover.read_memory() is False
    assert raw.calls == []


def test_a_session_leased_between_the_choice_and_its_close_is_kept(monkeypatch) -> None:
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big, small = _Idle(3000, reading, log), _Idle(2000, reading, log)
    _add(sm, big, small)
    real = memory_plan.close_one
    seen: List[Any] = []

    def close_one(manager: Any, sid: Any, why: str, kind: str) -> Any:
        if not seen:  # a client leases the chosen session just before its close
            with manager._lock:  # pylint: disable=protected-access
                big.leased = True
        seen.append(sid)
        return real(manager, sid, why, kind)

    monkeypatch.setattr(memory_plan, "close_one", close_one)
    memory_plan.relieve(sm, "create", "create")
    assert not big.closed and big.session_id in sm._lru, log  # pylint: disable=protected-access


def test_a_session_in_an_operation_between_the_choice_and_its_close_is_kept(monkeypatch) -> None:
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    big, small = _Idle(3000, reading, log), _Idle(2000, reading, log)
    _add(sm, big, small)
    real = memory_plan.close_one
    seen: List[Any] = []

    def close_one(manager: Any, sid: Any, why: str, kind: str) -> Any:
        if not seen:  # an operation starts on the chosen session just before its close
            with manager._lock:  # pylint: disable=protected-access
                big.in_use = True
        seen.append(sid)
        return real(manager, sid, why, kind)

    monkeypatch.setattr(memory_plan, "close_one", close_one)
    memory_plan.relieve(sm, "create", "create")
    assert not big.closed and big.session_id in sm._lru, log  # pylint: disable=protected-access
