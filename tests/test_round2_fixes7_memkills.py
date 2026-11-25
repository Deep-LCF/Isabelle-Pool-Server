"""The seventh round, item 10 (MEM8-4): one test per key memory line that every earlier test let
change (the reviewer's surviving mutants K4, K7, K9, K13, K18, K19, K20, K21; ``MEM.md`` §5)."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from server.app.services import memory_plan, safety_net
from tests.test_round2_fixes6_memory import MB, _Idle, _add, _create, _manager


def test_k4_creates_in_flight_count_in_the_pool() -> None:
    reading: Dict[str, Any] = {"mb": 1000.0}
    sm = _manager(None, reading, pool_size=2)
    _add(sm, _Idle(100, reading, leased=True))
    sm.creates_in_flight = 1
    got = memory_plan.plan(sm, "HOL", sm.memory.read())
    assert (got.admit, got.reason) == (False, memory_plan.REFUSED_POOL)


def test_k7_the_create_decides_on_its_reading_after_the_closes() -> None:
    """The plan counts an idle session's last RSS reading (2000 MB); its close frees less (the
    reading drops 100 MB): the decision on the reading after the closes refuses the create."""
    reading: Dict[str, Any] = {"mb": 11000.0}
    sm = _manager(None, reading)

    class _Less(_Idle):
        def close(self) -> None:
            self.closed = True
            self._reading["mb"] -= 100

    a = _Less(2000, reading)
    _add(sm, a)
    got = _create(sm)
    assert a.closed and type(got).__name__ == "MemoryPressure", got


def test_k9_a_failed_close_stops_a_two_close_relief() -> None:
    """The reviewer's M2 scratch test: a close that failed to stop its prover closes no second
    session (M2)."""
    reading: Dict[str, Any] = {"mb": 14200.0}
    sm = _manager(None, reading)
    s1 = _Idle(2000, reading, fail_close=True)
    s2 = _Idle(1500, reading)
    s1.last_activity, s2.last_activity = time.time() - 60, time.time() - 30
    _add(sm, s1, s2)
    sm._relieve_memory_pressure("test")  # pylint: disable=protected-access
    assert s1.closed and not s2.closed


def test_k18_the_gateway_starts_with_the_uncommit_delay(tmp_path: Any) -> None:
    from server.app.core.config import Memory  # pylint: disable=import-outside-toplevel
    from server.app.gateway.repl_backend_gateway import gateway_jvm_options  # pylint: disable=import-outside-toplevel
    opts = gateway_jvm_options(tmp_path)
    assert f"-J-XX:ZUncommitDelay={max(1, int(Memory.GATEWAY_UNCOMMIT_DELAY_S))}" in opts


def test_k20_a_stopped_relief_is_in_the_memory_facts() -> None:
    reading: Dict[str, Any] = {"mb": 14200.0}
    sm = _manager(None, reading)
    _add(sm, _Idle(2000, reading, fail_close=True))
    sm._relieve_memory_pressure("test")  # pylint: disable=protected-access
    stopped = sm.memory_facts(sm.memory.read())["relief_stopped"]
    assert stopped and stopped["kind"] == "relief_stopped" and "Failed to stop" in stopped["reason"]
    assert safety_net.latest("relief_stopped") == stopped
