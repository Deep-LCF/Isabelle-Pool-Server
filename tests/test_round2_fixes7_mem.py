"""The seventh round, item 7 (MEM8-1, MEM8-2; owner D1, 2026-11-24): eviction at critical.

- The sweep's relief (L2) at critical closes idle sessions with no lease one at a time, with a
  reading after each, while the tier is critical, whatever the plan says (L2a: the idle sessions'
  counted memory cannot end the pressure; L2b: the idle sessions have no RSS reading).
- A create keeps "a refused plan closes nothing", but an idle session with no RSS reading is
  unknown, not 0: a create may close it, then decides on one fresh reading (C1).
- The host-floor rule stays as the owner stated it (counted memory only).

The reviewer's scratch tests (``SP/rv8_tests/test_mem8_scratch.py``), which asserted the
behaviour before the replacement round and failed on ``ca3927d``, are kept as they stood.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, Optional

from server.app.services import memory_monitor as mm
from tests.test_memory_batch3 import _FakeGateway, _FakeRaw, _monitor

MB = 1024 * 1024
LIMIT_MB = 14336  # 85 %: 12185.6 MB; floor 512 MB


class _NoWaitGateway(_FakeGateway):
    def get_repl_backend_with_initial_theories(self, **kw: Any) -> Any:
        self.created += 1
        return _FakeRaw()


class _Idle:
    """An idle unleased pool session. ``rss_mb``: its counted RSS (None: never sampled).
    ``frees_mb``: what its close really frees (the prover's exit; the reading drops at once)."""

    def __init__(self, rss_mb: Optional[float], frees_mb: float, reading: Dict[str, float]) -> None:
        self.session_id = uuid.uuid4()
        self.in_use, self.leased = False, False
        self.rss_bytes = None if rss_mb is None else int(rss_mb * MB)
        self.field, self.lease_id, self.label, self.task_group = "HOL", None, None, None
        self.last_activity = time.time() - 30
        self.background_since = None
        self.closed = False
        self.close_failure = None
        self._reading, self._frees = reading, frees_mb

    def close(self) -> None:
        self.closed = True
        self._reading["mb"] -= self._frees


def _manager(reading: Dict[str, Any], pool_size: int = 24) -> Any:
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    sm = SessionManager()
    sm.memory = _monitor()

    def read() -> Any:
        snap = mm.MemorySnapshot(used_bytes=int(reading["mb"] * MB), limit_bytes=LIMIT_MB * MB)
        sm.memory.last_snapshot = snap
        return snap

    sm.memory.read = read  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    sm.pool_size = pool_size
    sm.gateway = _NoWaitGateway()
    sm._ensure_gateway = lambda: None  # type: ignore[method-assign]

    class _Thy:
        created_files: list = []

        def gen_file(self, name: str, deps: Any) -> Any:
            return type("R", (), {"data": f"{name}.thy", "err": None})()

    sm.thy_init = _Thy()
    return sm


def _add(sm: Any, *sessions: Any) -> None:
    with sm._lock:
        for s in sessions:
            sm._lru[s.session_id] = s


def test_l2a_critical_sweep_relief_closes_idle_sessions_even_when_not_enough():
    """13500 MB used of 14336 (94 %: critical); two idle unleased sessions of 500 MB each
    (the rest is leased work). Closing both gives 12500 MB, still above 12185.6."""
    reading: Dict[str, Any] = {"mb": 13500.0}
    sm = _manager(reading)
    a, b = _Idle(500, 500, reading), _Idle(500, 500, reading)
    _add(sm, a, b)
    assert sm.memory.state_for(sm.memory.read()) == "critical"
    sm._relieve_memory_pressure("scratch")
    print("L2a closed:", a.closed, b.closed, "reading now", reading["mb"])
    assert a.closed and b.closed, "the relief closed no idle session at critical"


def test_l2b_critical_sweep_relief_closes_unsized_idle_sessions():
    """13000 MB used (critical); two idle unleased sessions never sampled (no pid: no theory
    begun), each freeing 900 MB at its close. One close gives 12100 MB: below 85 %."""
    reading: Dict[str, Any] = {"mb": 13000.0}
    sm = _manager(reading)
    a, b = _Idle(None, 900, reading), _Idle(None, 900, reading)
    _add(sm, a, b)
    sm._relieve_memory_pressure("scratch")
    print("L2b closed:", a.closed, b.closed, "reading now", reading["mb"],
          "state", sm.memory.state_for(sm.memory.read()))
    assert a.closed or b.closed, "the relief closed no unsized idle session at critical"
    assert sm.memory.state_for(sm.memory.read()) != "critical"


def test_c1_create_admitted_after_closing_an_unsized_idle_session():
    """11000 MB used; a HOL create needs 11000 + 2048 = 13048 > 12185.6. One idle unleased
    session with no RSS reading frees 900 MB at its close: 10100 + 2048 = 12148 < 12185.6."""
    reading: Dict[str, Any] = {"mb": 11000.0}
    sm = _manager(reading)
    a = _Idle(None, 900, reading)
    _add(sm, a)

    async def go() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id=f"L-{uuid.uuid4()}")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(go())
    print("C1 create:", type(got).__name__, "closed:", a.closed, "reading", reading["mb"])
    assert type(got).__name__ == "MemoryAwareSession" and a.closed


# --- the rules that stay (owner D1): a create refused on counted memory closes nothing; the host floor


def test_a_create_refused_on_counted_memory_closes_nothing():
    """11000 MB used; the HOL create needs 2048 more. The one idle session has an RSS reading of
    300 MB: counted closed, the rule still refuses, so the plan refuses at once and closes nothing
    (only an unsized session is unknown)."""
    reading: Dict[str, Any] = {"mb": 11000.0}
    sm = _manager(reading)
    a = _Idle(300, 300, reading)
    _add(sm, a)

    async def go() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id=f"L-{uuid.uuid4()}")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(go())
    assert type(got).__name__ == "MemoryPressure" and not a.closed


def test_the_relief_keeps_the_host_floor_rule():
    """The host is under the available floor (other users' memory) and the idle sessions'
    counted memory cannot lift it: the relief closes no IPS session (owner, M3)."""
    reading: Dict[str, Any] = {"mb": 4000.0}
    sm = _manager(reading)
    floor = int(sm.memory.min_available_bytes)

    def read() -> Any:
        snap = mm.MemorySnapshot(used_bytes=int(reading["mb"] * MB), limit_bytes=LIMIT_MB * MB,
                                 host_available_bytes=floor - 400 * MB)
        sm.memory.last_snapshot = snap
        return snap

    sm.memory.read = read  # type: ignore[method-assign]
    a = _Idle(100, 100, reading)
    _add(sm, a)
    assert not sm.memory.can_admit(sm.memory.read())
    sm._relieve_memory_pressure("scratch")
    assert not a.closed


def test_the_facts_say_when_a_create_would_close_unsized_sessions():
    """The dry run is the create's own plan: with an unsized idle session that a create would
    close, `admit` is false and `unknown` true (what it frees is not known before its close)."""
    reading: Dict[str, Any] = {"mb": 11000.0}
    sm = _manager(reading)
    _add(sm, _Idle(None, 900, reading))
    row = sm.admission_facts(sm.memory.read())["sessions"]["HOL"]
    assert (row["admit"], row["unknown"], row["closes"], row["reason"]) == (False, True, 1, "memory")


def test_the_mcp_words_an_unknown_admission_as_unknown():
    from mcp_servers.common import memory_facts  # pylint: disable=import-outside-toplevel
    facts = {"admission": {"sessions": {
        "HOL": {"admit": False, "unknown": True, "closes": 1, "headroom_mb": -40.0, "reason": "memory"},
        "HOL-Library": {"admit": False, "unknown": False, "closes": 0, "headroom_mb": -900.0,
                        "reason": "memory"}}}}
    (line,) = memory_facts.admission_lines(facts)
    assert "might admit, after closing idle sessions whose memory is not known yet, a new session for HOL (headroom -40 MB)" in line
    assert "would not admit a new session for HOL-Library" in line
    assert "would not admit a new session for HOL (" not in line


# --- item 9, END8-3 (owner D5): every call under a lease counts as use for the reaper ------------

def _leased_session_with_old_activity() -> Any:
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests import test_isolation_round as tir  # noqa: PLC0415
    sm = SessionManager()
    s = tir._session(sm)  # pylint: disable=protected-access
    s.acquire_lease("L1")
    s.last_activity = time.time() - 7000
    return sm, s


def test_a_read_under_a_lease_moves_the_activity_time_the_reaper_reads() -> None:
    """Any call under the lease (here: its lease check, as every session route does) moves the
    session's activity time, so a holder that only reads (goals, hover, source, facts), rolls back
    or deletes a fill job keeps its session; the reaper's "no use for ISABELLE_MAX_LEASE_AGE"
    counts it (one place: deps)."""
    from server.app.api.v1 import deps  # noqa: PLC0415
    sm, s = _leased_session_with_old_activity()
    assert deps.leased_session(str(s.session_id), "L1", sm) is s
    assert time.time() - s.last_activity < 60


def test_a_call_with_a_wrong_lease_moves_nothing() -> None:
    from server.app.api.v1 import deps  # noqa: PLC0415
    sm, s = _leased_session_with_old_activity()
    old = s.last_activity
    try:
        deps.leased_session(str(s.session_id), "not-the-lease", sm)
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    else:
        raise AssertionError("a wrong lease was accepted")
    assert s.last_activity == old


# --- owner decision 3 (2026-11-25: "b"): an unknown plan closes one at a time, a reading after each


def test_d3_an_unknown_create_closes_one_session_at_a_time_and_stops_when_admitted():
    """MEM's S2: 11000 MB used; four pre-warmed idle sessions with no RSS reading, each freeing
    900 MB; one close (10100 + 2048 < 12185.6) admits. The create closes one, reads, and stops."""
    reading: Dict[str, Any] = {"mb": 11000.0}
    sm = _manager(reading)
    idle = [_Idle(None, 900, reading) for _ in range(4)]
    _add(sm, *idle)

    async def go() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id=f"L-{uuid.uuid4()}")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(go())
    assert type(got).__name__ == "MemoryAwareSession", got
    assert sum(1 for s in idle if s.closed) == 1


def test_d3_an_unknown_create_that_no_close_admits_is_refused_after_the_planned_closes():
    """Each unsized session frees 100 MB: no number of closes admits; the create closes the
    planned sessions one at a time, then answers 503 memory_pressure (no session beyond the plan)."""
    reading: Dict[str, Any] = {"mb": 12000.0}
    sm = _manager(reading)
    idle = [_Idle(None, 100, reading) for _ in range(3)]
    leased = _Idle(None, 900, reading)
    leased.leased = True
    _add(sm, *idle, leased)

    async def go() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id=f"L-{uuid.uuid4()}")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(go())
    assert type(got).__name__ == "MemoryPressure"
    assert all(s.closed for s in idle) and not leased.closed
