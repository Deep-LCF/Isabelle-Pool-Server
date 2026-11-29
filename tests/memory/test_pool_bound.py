"""A create never puts more sessions in the pool than ``pool_size``: the admission plan counts
the pool and the creates in flight before any prover starts, and the reservation holds until the
session is registered (``memory_plan.admit_create``, ``SessionManager._create_session``). So a
second check of the pool's size at registration is never reached, also with concurrent creates,
idle sessions the plan closes, and a pool held by leases."""

from __future__ import annotations

import asyncio
import collections
from typing import Any, List

import pytest

from server.app.errors import PoolExhausted
from server.app.sessions.session_manager import SessionManager
from tests.memory.test_external_pressure import _FakeGateway, _monitor, _snap


class _Registry(collections.OrderedDict):
    """The pool's registry, recording its largest size after each insertion."""

    largest = 0

    def __setitem__(self, key: Any, value: Any) -> None:
        super().__setitem__(key, value)
        _Registry.largest = max(_Registry.largest, len(self))


class _Thy:
    created_files: List[str] = []

    def gen_file(self, name: str, deps: Any) -> Any:
        return type("R", (), {"data": f"{name}.thy", "err": None})()


def _manager(pool_size: int, memory_on: bool) -> SessionManager:
    sm = SessionManager(pool_size=pool_size)
    sm.memory = _monitor()
    sm.memory.read = lambda: _snap(1000, 14336)  # type: ignore[method-assign]  # ample memory
    sm.memory_management_enabled = memory_on
    sm.gateway = _FakeGateway()
    sm.gateway_life.ensure = lambda: None  # type: ignore[method-assign]
    sm.thy_init = _Thy()
    sm._lru = _Registry()
    _Registry.largest = 0
    return sm


def _close_all(sm: SessionManager) -> None:
    for session in list(sm._lru.values()):
        session.close()


@pytest.mark.parametrize("memory_on", [False, True])
def test_concurrent_creates_never_overfill_the_pool(memory_on: bool) -> None:
    sm = _manager(pool_size=2, memory_on=memory_on)

    async def creates() -> List[Any]:
        return await asyncio.gather(
            *(sm._create_session(["Main"], "HOL", lease_id=f"L{i}") for i in range(6)),
            return_exceptions=True,
        )

    results = asyncio.run(creates())
    kinds = sorted(type(r).__name__ for r in results)
    assert kinds == ["MemoryAwareSession"] * 2 + ["PoolExhausted"] * 4, kinds
    assert sm.gateway.created == 2  # the refused creates started no prover
    assert _Registry.largest == 2 and len(sm._lru) == 2
    assert sm.creates_in_flight == 0
    _close_all(sm)


@pytest.mark.parametrize("memory_on", [False, True])
def test_creates_that_close_idle_sessions_never_overfill_the_pool(memory_on: bool) -> None:
    sm = _manager(pool_size=2, memory_on=memory_on)

    async def run() -> List[Any]:
        for _ in range(2):  # two idle sessions with no lease fill the pool
            await sm._create_session(["Main"], "HOL")
        return await asyncio.gather(
            *(sm._create_session(["Main"], "HOL", lease_id=f"L{i}") for i in range(4)),
            return_exceptions=True,
        )

    results = asyncio.run(run())
    created = [r for r in results if not isinstance(r, Exception)]
    assert created and all(
        isinstance(r, PoolExhausted) for r in results if isinstance(r, Exception)
    )
    assert _Registry.largest == 2 and len(sm._lru) == 2
    _close_all(sm)


def test_a_pool_held_by_leases_refuses_before_a_prover_starts() -> None:
    sm = _manager(pool_size=2, memory_on=True)

    async def run() -> List[Any]:
        for i in range(2):
            await sm._create_session(["Main"], "HOL", lease_id=f"held{i}")
        before = sm.gateway.created
        results = await asyncio.gather(
            *(sm._create_session(["Main"], "HOL", lease_id=f"L{i}") for i in range(3)),
            return_exceptions=True,
        )
        return [before, results]

    before, results = asyncio.run(run())
    assert all(isinstance(r, PoolExhausted) for r in results)
    assert sm.gateway.created == before
    assert _Registry.largest == 2
    _close_all(sm)
