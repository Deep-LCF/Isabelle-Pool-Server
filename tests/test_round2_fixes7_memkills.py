"""The seventh round, item 10 (MEM8-4): one test per key memory line that every earlier test let
change (the reviewer's surviving mutants K4, K7, K9, K13, K18, K19, K20, K21; ``MEM.md`` §5)."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from server.app.services import memory_gc, memory_plan, safety_net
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


def test_k13_a_settled_gc_reads_the_sessions_rss_again(monkeypatch: Any) -> None:
    from server.app.services import memory_monitor  # pylint: disable=import-outside-toplevel
    monkeypatch.setattr(memory_monitor, "rss_tree", lambda pids: {p: 321 * MB for p in pids})

    class _S:
        mem_probe_error = None
        ml_pid = 4242
        rss_bytes = 999 * MB

        def maybe_probe_mem(self, **_k: Any) -> bool:
            return True

        def set_rss(self, rss: int) -> None:
            self.rss_bytes = rss

    s = _S()
    assert memory_gc._settle(s) is True and s.rss_bytes == 321 * MB  # pylint: disable=protected-access


def test_k18_the_gateway_starts_with_the_uncommit_delay(tmp_path: Any) -> None:
    from server.app.core.config import Memory  # pylint: disable=import-outside-toplevel
    from server.repl.src.python.repl_backend_gateway import gateway_jvm_options  # pylint: disable=import-outside-toplevel
    opts = gateway_jvm_options(tmp_path)
    assert f"-J-XX:ZUncommitDelay={max(1, int(Memory.GATEWAY_UNCOMMIT_DELAY_S))}" in opts


def test_k19_the_sweep_runs_the_jvm_step(monkeypatch: Any) -> None:
    from server.app.services.session_manager import SessionManager  # pylint: disable=import-outside-toplevel
    from tests.test_round2_fixes3_memory import _Tier  # pylint: disable=import-outside-toplevel
    seen: List[Any] = []

    async def step(manager: Any) -> None:
        seen.append(manager)

    monkeypatch.setattr(memory_gc, "jvm_step", step)
    sm = SessionManager()
    sm.memory_management_enabled = True
    sm.memory = _Tier("ok", [], "ok")
    sm.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    sm.gateway = None
    asyncio.run(sm.cleanup_once())
    assert seen == [sm]


def test_k20_a_stopped_relief_is_in_the_memory_facts() -> None:
    reading: Dict[str, Any] = {"mb": 14200.0}
    sm = _manager(None, reading)
    _add(sm, _Idle(2000, reading, fail_close=True))
    sm._relieve_memory_pressure("test")  # pylint: disable=protected-access
    stopped = sm.memory_facts(sm.memory.read())["relief_stopped"]
    assert stopped and stopped["kind"] == "relief_stopped" and "Failed to stop" in stopped["reason"]
    assert safety_net.latest("relief_stopped") == stopped


def test_k21_a_call_into_the_jvm_is_bounded(monkeypatch: Any) -> None:
    monkeypatch.setattr(memory_gc, "JVM_CALL_S", 0.2)

    class _Gw:
        def jvm_memory(self) -> Dict[str, Any]:
            time.sleep(2.0)
            return {}

    class _M:
        gateway = _Gw()

    async def go() -> Any:
        t0 = time.time()
        got = await memory_gc._jvm_call(_M(), "jvm_memory")  # pylint: disable=protected-access
        return got, time.time() - t0

    got, took = asyncio.run(go())
    assert got is None and took < 1.0
