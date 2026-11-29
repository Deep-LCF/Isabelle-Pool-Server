"""The replacement round, Part B (memory research M1-M5; owner, 2026-11-24), as the memory round
(design (B), 2026-11-25) keeps it: a create decides on the fresh reading alone, with no credit and
no estimate; the host floor; a full pool refused before any prover starts; a close that fails to
stop its prover stops the relief, and a close that returns is waited for. (The plan-agreement,
GC and JVM-step tests went with the plan's counted closes, L1 and the JVM step.)
"""

from __future__ import annotations

import asyncio
import functools
import time
import uuid
from typing import Any, Dict, List, Optional

import pytest

from server.app.memory import memory_monitor as mm
from server.app.memory import memory_plan, safety_net
from tests.fakes.prover import prover_of
from tests.memory.test_external_pressure import _FakeGateway, _FakeRaw, _monitor

MB = 1024 * 1024


LIMIT_MB = 14336  # 85 %: 12185.6 MB; the floor 512 MB


class _NoWaitGateway(_FakeGateway):
    """The fake gateway without its 0.3 s creation delay; counts prover starts."""

    def _new_backend(self, **kw: Any) -> Any:
        self.created += 1
        return _FakeRaw()


class _Idle:
    """An idle pool session whose close returns after its prover's exit: the reading has dropped
    by its RSS when ``close`` returns (measured, MEASURE.md; M1)."""

    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)

    def __init__(
        self,
        rss_mb: float,
        reading: Dict[str, float],
        *,
        leased: bool = False,
        in_use: bool = False,
        fail_close: bool = False,
    ) -> None:
        self.session_id = uuid.uuid4()
        self.in_use, self.leased = in_use, leased
        self.rss_bytes = int(rss_mb * MB)
        self.field, self.lease_id, self.label, self.task_group = "HOL", None, None, None
        self.last_activity = time.time() - 30
        self.background_since = None
        self.closed = False
        self.close_failure: Optional[str] = None
        self._reading, self._fail = reading, fail_close

    def close(self) -> None:
        self.closed = True
        if self._fail:  # the JVM's stop failed: the prover may still run, nothing dropped
            self.close_failure = "Failed to stop session(s) s; their provers may still run"
            return
        self._reading["mb"] -= self.rss_bytes / MB
        if self._reading.get("host") is not None:
            self._reading["host"] += self.rss_bytes / MB


def _manager(monkeypatch: Any, reading: Dict[str, Any], pool_size: int = 24) -> Any:
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415

    sm = SessionManager()
    sm.memory = _monitor()

    def read() -> Any:
        host = reading.get("host")
        snap = mm.MemorySnapshot(
            used_bytes=int(reading["mb"] * MB),
            limit_bytes=LIMIT_MB * MB,
            host_available_bytes=None if host is None else int(host * MB),
        )
        sm.memory.last_snapshot = snap
        return snap

    sm.memory.read = read  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    sm.pool_size = pool_size
    sm.gateway = _NoWaitGateway()
    sm.gateway_life.ensure = lambda: None  # type: ignore[method-assign]  # pylint: disable=protected-access

    class _Thy:
        created_files: list = []

        def gen_file(self, name: str, deps: Any) -> Any:
            return type("R", (), {"data": f"{name}.thy", "err": None})()

    sm.thy_init = _Thy()
    return sm


def _add(sm: Any, *sessions: Any) -> None:
    with sm._lock:  # pylint: disable=protected-access
        for s in sessions:
            sm._lru[s.session_id] = s  # pylint: disable=protected-access


def _create(sm: Any, field: str = "HOL") -> Any:
    async def go() -> Any:
        try:
            return await sm._create_session(["Main"], field, lease_id=f"L-{uuid.uuid4()}")  # pylint: disable=protected-access
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    return asyncio.run(go())


def _admitted(got: Any) -> bool:
    return type(got).__name__ == "MemoryAwareSession"


def _said(sm: Any, field: str = "HOL") -> Dict[str, Any]:
    return sm.memory_policy.memory_facts(sm.memory.read())["admission"]["sessions"][field]


# --- (1) M1: no credit anywhere; a completed close is already in the reading ---------------------


def test_b0_1_a_create_right_after_a_completed_close_decides_on_the_fresh_reading(monkeypatch):
    """The reviewer's MEM7-1 (a reset session's close credited the gone prover's RSS for 20 s),
    inverted. S's prover (2500 MB) was replaced at a reset by one of 1000 MB; the client closes S,
    and the reading shows 12500 MB > 12185.6 (85 %): refused, and the facts say so, on the fresh
    reading alone (no credit, no estimate)."""
    reading: Dict[str, Any] = {"mb": 12000.0}
    sm = _manager(monkeypatch, reading)
    s = _Idle(2500, reading, leased=True)  # rss_bytes kept from before the reset (MEM7-1)
    s.prover.rss_bytes = 2500 * MB
    _add(sm, s)
    reading["mb"] = 12000.0  # the old prover left at the reset; the new one holds 1000 MB
    with sm._lock:  # pylint: disable=protected-access
        sm.pop_ended_locked(s.session_id, "closed by its client")
    reading["mb"] = 12500.0  # the close returned after the prover's exit
    said = _said(sm)
    got = _create(sm)
    assert said["admit"] is False and not _admitted(got), (said, got)
    assert type(got).__name__ == "MemoryPressure"
    assert not hasattr(sm, "pending_release_bytes") and not hasattr(sm, "note_release")


# --- (3) the host floor -------------------------------------------------------------------------


def test_b0_3_the_host_floor_closes_nothing_it_cannot_lift(monkeypatch):
    """Other users hold the host: 200 MB available, under the 512 MB floor. IPS's idle sessions
    count 250 MB: closing them cannot lift the floor, so the create is refused at once and no
    session of IPS is closed for memory others hold; the facts say the same."""
    reading: Dict[str, Any] = {"mb": 5000.0, "host": 200.0}
    sm = _manager(monkeypatch, reading)
    a, b = _Idle(100, reading), _Idle(150, reading)
    _add(sm, a, b)
    said = _said(sm)
    got = _create(sm)
    assert said["admit"] is False and not _admitted(got)
    assert not a.closed and not b.closed


def test_b0_3b_the_host_floor_lifted_by_counted_memory_admits_after_the_closes(monkeypatch):
    """200 MB available; one idle session counts 900 MB: closing it lifts the floor (1100 MB). The
    facts read the reading alone (it refuses: ``memory``); the create runs the relief, closes it
    and is admitted."""
    reading: Dict[str, Any] = {"mb": 5000.0, "host": 200.0}
    sm = _manager(monkeypatch, reading)
    a = _Idle(900, reading)
    _add(sm, a)
    said = _said(sm)
    got = _create(sm)
    assert said == {"admit": False, "reason": "memory"} and _admitted(got) and a.closed, (said, got)


# --- (4) a full pool, refused before any prover starts ------------------------------------------


def test_b0_4_a_full_pool_is_refused_before_any_prover_starts(monkeypatch):
    reading: Dict[str, Any] = {"mb": 2000.0}
    sm = _manager(monkeypatch, reading, pool_size=2)
    _add(sm, _Idle(500, reading, leased=True), _Idle(500, reading, leased=True))
    said = _said(sm)
    got = _create(sm)
    assert type(got).__name__ == "PoolExhausted" and said["admit"] is False
    assert sm.gateway.created == 0  # no prover was started and closed again


# --- MEM7-3, inverted (M2): the relief waits for the close; a failed close stops it -------------


def test_b2_mem7_3_a_close_that_fails_to_stop_its_prover_means_no_second_close(monkeypatch):
    reading: Dict[str, Any] = {"mb": 13000.0}
    sm = _manager(monkeypatch, reading)
    s1 = _Idle(2000, reading, fail_close=True)
    s2 = _Idle(1500, reading)
    s1.last_activity, s2.last_activity = time.time() - 60, time.time() - 30
    _add(sm, s1, s2)
    memory_plan.relieve_unless_running(sm, "test", "sweep")  # pylint: disable=protected-access
    assert s1.closed and not s2.closed


def test_b2_the_relief_waits_for_the_close_and_reads_once_after_it(monkeypatch):
    """A close returns after its prover's exit; the relief reads after it and closes a second
    session only when the reading still refuses. No separate exit wait (``prover_exit`` gone)."""
    import importlib.util  # noqa: PLC0415

    reading: Dict[str, Any] = {"mb": 13000.0}
    sm = _manager(monkeypatch, reading)
    s1, s2 = _Idle(2000, reading), _Idle(1500, reading)
    s1.last_activity, s2.last_activity = time.time() - 60, time.time() - 30
    _add(sm, s1, s2)
    memory_plan.relieve_unless_running(sm, "test", "sweep")  # pylint: disable=protected-access
    assert s1.closed and not s2.closed  # 11000 MB after s1: admitted (85 % is 12185.6)
    assert (
        importlib.util.find_spec("server.app.services") is None  # the package went too
        or importlib.util.find_spec("server.app.services.prover_exit") is None
    )


# The seventh round, item 10 (MEM8-4): one test per key memory line that every earlier test let
# change (the reviewer's surviving mutants K4, K7, K9, K13, K18, K19, K20, K21; ``MEM.md`` §5).


def test_k4_creates_in_flight_count_in_the_pool() -> None:
    reading: Dict[str, Any] = {"mb": 1000.0}
    sm = _manager(None, reading, pool_size=2)
    _add(sm, _Idle(100, reading, leased=True))
    sm.creates_in_flight = 1
    assert memory_plan.refusal_reason(sm, sm.memory.read()) == memory_plan.REFUSED_POOL


def test_k9_a_failed_close_stops_a_two_close_relief() -> None:
    """The reviewer's M2 scratch test: a close that failed to stop its prover closes no second
    session (M2)."""
    reading: Dict[str, Any] = {"mb": 14200.0}
    sm = _manager(None, reading)
    s1 = _Idle(2000, reading, fail_close=True)
    s2 = _Idle(1500, reading)
    s1.last_activity, s2.last_activity = time.time() - 60, time.time() - 30
    _add(sm, s1, s2)
    memory_plan.relieve_unless_running(sm, "test", "sweep")  # pylint: disable=protected-access
    assert s1.closed and not s2.closed


def test_k20_a_stopped_relief_is_in_the_memory_facts() -> None:
    reading: Dict[str, Any] = {"mb": 14200.0}
    sm = _manager(None, reading)
    _add(sm, _Idle(2000, reading, fail_close=True))
    memory_plan.relieve_unless_running(sm, "test", "sweep")  # pylint: disable=protected-access
    stopped = sm.memory_policy.memory_facts(sm.memory.read())["relief_stopped"]
    assert stopped and stopped["kind"] == "relief_stopped" and "Failed to stop" in stopped["reason"]
    assert safety_net.latest("relief_stopped") == stopped
