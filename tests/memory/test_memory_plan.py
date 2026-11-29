"""The admission and the relief (``memory/memory_plan.py``, design (B)): a create or a build
admitted on a fresh reading alone, no size estimate, one create at a time, the pool by count; the
relief closes idle unleased sessions one at a time, the largest first, never for memory others hold;
a cancelled create's prover is closed."""

from __future__ import annotations

import asyncio
import functools
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import pytest

from server.app.core.config import Memory
from server.app.errors import BigStepTimeCut, MemoryPressure, PoolExhausted, Retry, failure_body
from server.app.memory import memory_monitor as mm
from server.app.memory import memory_plan, safety_net
from tests.fakes.prover import prover_of

# The memory round (design (B), sub-decision ③, owner 2026-11-25: "a"): no size estimates.
#
# - A create or a build is admitted on a fresh reading alone: under the threshold and above the
#   floor (and the host above its floor), nothing added for the new work.
# - Creates run one at a time, so each create's reading includes the previous create's prover.
# - Builds keep their slot count; a build never closes a session.
# - The pool size is by count, before any prover starts: a full pool closes idle sessions with no
#   lease, the largest first, or answers 503 ``pool_full``.
# - One relief procedure for a create the reading refuses and for the sweep at critical: idle
#   sessions with no lease are closed one at a time, the largest RSS first, with a fresh reading
#   after each, until the reading admits; a close that failed to stop its prover stops it; never
#   against the host floor's rule (IPS never closes its sessions for memory others hold).
# - The facts: ``admission.sessions.<field>`` and ``admission.build`` carry ``admit`` and
#   ``reason`` only (no ``headroom_mb``, ``closes``, ``unknown``), and no ``reserved_mb``.
#
# ``docs/MEMORY.md``, "Admission" and "Relief".

MB = 1024 * 1024


LIMIT_MB = 14336  # 85 %: 12185.6 MB; the floor 512 MB


class _Raw:
    def exit(self) -> None:
        return None


class _Gateway:
    """Enough of ReplBackendGatewayProcess for ``_create_session``; ``log`` records each prover
    start and its end, and the reading grows by ``grow_mb`` once the prover runs."""

    class _JVM:
        class java:  # noqa: N801
            class util:  # noqa: N801
                @staticmethod
                def ArrayList() -> Any:  # noqa: N802
                    class _L(list):  # type: ignore[type-arg]
                        def add(self, x: Any) -> None:
                            self.append(x)

                    return _L()

    def __init__(
        self, reading: Dict[str, Any], log: List[str], grow_mb: float = 0.0, delay_s: float = 0.0
    ) -> None:
        self.gateway = type("G", (), {"jvm": self._JVM()})()
        self.created = 0
        self._reading, self._log, self._grow, self._delay = reading, log, grow_mb, delay_s

    def get_repl_backend_tagged(self, tag: str, *args: Any) -> Any:
        self._log.append("start")
        time.sleep(self._delay)
        self._reading["mb"] += self._grow  # the new prover's memory is in the next reading
        self.created += 1
        self._log.append("started")
        return _Raw()


class _Idle:
    """An idle pool session whose close returns after its prover's exit: the reading has dropped
    by its RSS when ``close`` returns."""

    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)

    def __init__(
        self,
        rss_mb: float,
        reading: Dict[str, Any],
        log: Optional[List[str]] = None,
        *,
        leased: bool = False,
        in_use: bool = False,
        fail_close: bool = False,
    ) -> None:
        self.session_id = uuid.uuid4()
        self.in_use, self.leased = in_use, leased
        self.rss_bytes: Optional[int] = int(rss_mb * MB)
        self.heap_bytes: Optional[int] = None
        self.ml_pid = None
        self.field, self.lease_id, self.label, self.task_group = "HOL", None, None, None
        self.last_activity = time.time() - 30
        self.background_since = None
        self.closed = False
        self.close_failure: Optional[str] = None
        self._reading, self._fail, self._log = reading, fail_close, log

    def close(self) -> None:
        self.closed = True
        if self._log is not None:
            self._log.append(f"close {self.rss_bytes // MB if self.rss_bytes else 0}")
        if self._fail:  # the JVM's stop failed: the prover may still run, nothing dropped
            self.close_failure = "Failed to stop session(s) s; their provers may still run"
            return
        self._reading["mb"] -= (self.rss_bytes or 0) / MB
        if self._reading.get("host") is not None:
            self._reading["host"] += (self.rss_bytes or 0) / MB


def _monitor() -> Any:
    m = mm.MemoryMonitor()
    m.pressure_threshold, m.warning_threshold, m.min_available_bytes = 85.0, 70.0, 512 * MB
    return m


def _manager(
    reading: Dict[str, Any],
    log: Optional[List[str]] = None,
    pool_size: int = 24,
    grow_mb: float = 0.0,
    delay_s: float = 0.0,
) -> Any:
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415

    log = [] if log is None else log
    sm = SessionManager()
    sm.memory = _monitor()

    def read() -> Any:
        log.append(f"read {reading['mb']:.0f}")
        host = reading.get("host")
        snap = mm.MemorySnapshot(
            used_bytes=int(reading["mb"] * MB),
            limit_bytes=LIMIT_MB * MB,
            host_available_bytes=None if host is None else int(host * MB),
        )
        sm.memory.last_snapshot = snap
        sm.memory.last_state = sm.memory.state_for(snap)
        return snap

    sm.memory.read = read  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    sm.pool_size = pool_size
    sm.gateway = _Gateway(reading, log, grow_mb, delay_s)
    sm.gateway_life.ensure = lambda: None  # type: ignore[method-assign]  # pylint: disable=protected-access
    sm.memory_policy.sample_sessions_rss = lambda now=None: {"sampled": 0, "dead": 0}  # type: ignore[method-assign]

    class _Thy:
        created_files: list = []  # type: ignore[type-arg]

        def gen_file(self, name: str, deps: Any) -> Any:
            return type("R", (), {"data": f"{name}.thy", "err": None})()

    sm.thy_init = _Thy()
    return sm


def _add(sm: Any, *sessions: Any) -> None:
    with sm._lock:  # pylint: disable=protected-access
        for s in sessions:
            sm._lru[s.session_id] = s  # pylint: disable=protected-access


async def _one(sm: Any) -> Any:
    try:
        return await sm._create_session(["Main"], "HOL", lease_id=f"L-{uuid.uuid4()}")  # pylint: disable=protected-access
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return exc


def _create(sm: Any) -> Any:
    return asyncio.run(_one(sm))


def _admitted(got: Any) -> bool:
    return type(got).__name__ == "MemoryAwareSession"


# --- no estimates ---------------------------------------------------------------------------------


def test_there_are_no_size_estimates():
    for name in ("SESSION_ESTIMATES", "SESSION_ESTIMATE_MB", "BUILD_ESTIMATE_MB", "JVM_HEAP_MB"):
        assert not hasattr(Memory, name), name
    from server.app.memory import memory_policy  # noqa: PLC0415

    for name in ("estimate_session_mb", "SESSION_ESTIMATES_MB", "_parse_estimates"):
        assert not hasattr(memory_policy, name), name
    for name in ("reserved_bytes", "session_budget_bytes", "admits_session"):
        assert not hasattr(memory_policy.MemoryPolicy, name), name
    assert not hasattr(mm.MemoryMonitor, "headroom_bytes")


def test_a_create_is_admitted_on_the_fresh_reading_alone():
    """80 % used: the old rule added 2048 MB for a HOL session (94 %) and refused; the reading
    alone is under the 85 % threshold, so the create starts its prover."""
    reading = {"mb": 0.80 * LIMIT_MB}
    sm = _manager(reading)
    assert _admitted(_create(sm))


def test_a_create_the_reading_refuses_with_nothing_idle_is_503_memory_pressure():
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading)
    sm.gateway.created = 0
    got = _create(sm)
    assert type(got).__name__ == "MemoryPressure" and sm.gateway.created == 0, got
    assert got.retry.value == "unknown" and got.state.value == "unchanged"


def test_a_build_is_admitted_on_the_fresh_reading_alone():
    reading = {"mb": 0.80 * LIMIT_MB}
    sm = _manager(reading)
    sm.memory_policy.require_memory_for_build("bigstep")  # the old rule added 4096 MB and refused
    reading["mb"] = 0.90 * LIMIT_MB
    with pytest.raises(Exception) as exc:
        sm.memory_policy.require_memory_for_build("bigstep")
    assert type(exc.value).__name__ == "MemoryPressure"


def test_a_build_never_closes_a_session():
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading)
    idle = _Idle(3000, reading)
    _add(sm, idle)
    with pytest.raises(Exception):
        sm.memory_policy.require_memory_for_build("bigstep")
    assert idle.closed is False


# --- creates one at a time ------------------------------------------------------------------------


def test_creates_run_one_at_a_time_so_each_reading_sees_the_last_prover():
    """Two creates at once: the second reads the memory only after the first's prover runs, so
    its reading includes it (80 % + 6 % > 85 %: refused). The old code read both at 80 %."""
    log: List[str] = []
    reading = {"mb": 0.80 * LIMIT_MB}
    sm = _manager(reading, log, grow_mb=0.06 * LIMIT_MB, delay_s=0.2)

    async def go() -> Any:
        return await asyncio.gather(_one(sm), _one(sm))

    first, second = asyncio.run(go())
    assert _admitted(first) and type(second).__name__ == "MemoryPressure", (first, second, log)
    reads = [i for i, e in enumerate(log) if e.startswith("read")]
    started = log.index("started")
    assert reads[0] < log.index("start") < started < reads[1], log
    assert log.count("start") == 1


# --- the pool, by count ---------------------------------------------------------------------------


def test_a_full_pool_closes_the_largest_idle_session_before_any_prover_starts():
    log: List[str] = []
    reading = {"mb": 4000.0}
    sm = _manager(reading, log, pool_size=2)
    small, big = _Idle(500, reading, log), _Idle(1500, reading, log)
    _add(sm, small, big)
    got = _create(sm)
    assert _admitted(got) and big.closed and not small.closed, log
    assert log.index("close 1500") < log.index("start"), log


def test_a_full_pool_with_nothing_idle_is_pool_full_and_starts_no_prover():
    reading = {"mb": 4000.0}
    sm = _manager(reading, pool_size=1)
    _add(sm, _Idle(800, reading, leased=True))
    got = _create(sm)
    assert type(got).__name__ == "PoolExhausted" and sm.gateway.created == 0, got


# --- the one relief procedure ---------------------------------------------------------------------


def test_a_create_the_reading_refuses_runs_the_relief_one_close_and_one_reading_at_a_time():
    """90 % used; idle sessions of 1000, 3000 and 2000 MB. The relief closes the largest first,
    reads after each close and stops once the reading admits (after 3000 MB: 69 %)."""
    log: List[str] = []
    reading = {"mb": 0.90 * LIMIT_MB}
    sm = _manager(reading, log)
    a, b, c = _Idle(1000, reading, log), _Idle(3000, reading, log), _Idle(2000, reading, log)
    _add(sm, a, b, c)
    got = _create(sm)
    assert _admitted(got), (got, log)
    seq = [e.split()[0] for e in log if e.startswith(("read", "close"))]
    first_close = seq.index("close")
    assert seq[first_close - 1] == "read" and seq[first_close + 1] == "read", (
        log
    )  # a reading after it
    assert b.closed and not a.closed and not c.closed, log
    assert [e for e in log if e.startswith("close")] == ["close 3000"]


def test_the_relief_closes_one_at_a_time_until_the_reading_admits():
    log: List[str] = []
    reading = {"mb": 0.99 * LIMIT_MB}  # 14193 MB: 2008 MB over the threshold
    sm = _manager(reading, log)
    a, b, c = _Idle(1000, reading, log), _Idle(1500, reading, log), _Idle(700, reading, log)
    _add(sm, a, b, c)
    assert _admitted(_create(sm)), log
    closes = [e for e in log if e.startswith("close")]
    assert closes == ["close 1500", "close 1000"], log  # largest first; stops when admitted
    seq = [e.split()[0] for e in log if e.startswith(("read", "close"))]
    assert seq[:5] == ["read", "close", "read", "close", "read"], seq
    acts = [x for x in safety_net.actions() if x["kind"] == "relief"]
    assert acts and all("pid" not in x for x in acts)


def test_the_relief_never_closes_a_leased_or_busy_session():
    reading = {"mb": 0.99 * LIMIT_MB}
    sm = _manager(reading)
    leased, busy = _Idle(5000, reading, leased=True), _Idle(5000, reading, in_use=True)
    _add(sm, leased, busy)
    got = _create(sm)
    assert type(got).__name__ == "MemoryPressure" and not leased.closed and not busy.closed


def test_a_close_that_failed_to_stop_its_prover_stops_the_relief():
    log: List[str] = []
    reading = {"mb": 0.99 * LIMIT_MB}
    sm = _manager(reading, log)
    bad, other = _Idle(3000, reading, log, fail_close=True), _Idle(2000, reading, log)
    _add(sm, bad, other)
    got = _create(sm)
    assert type(got).__name__ == "MemoryPressure" and bad.closed and not other.closed, log
    assert sm.memory_policy.memory_facts(sm.memory.read())["relief_stopped"]["reason"]


def test_the_relief_closes_nothing_for_memory_others_hold():
    """The host itself is under the floor (other users' memory) and the idle sessions' memory
    cannot lift it: no IPS session is closed for it."""
    reading = {"mb": 3000.0, "host": 200.0}
    sm = _manager(reading)
    idle = _Idle(100, reading)
    _add(sm, idle)
    got = _create(sm)
    assert type(got).__name__ == "MemoryPressure" and not idle.closed, got


def test_the_sweep_runs_the_same_relief_at_critical():
    log: List[str] = []
    reading = {"mb": 0.99 * LIMIT_MB}
    sm = _manager(reading, log)
    sm.gateway = None
    a, b = _Idle(1000, reading, log), _Idle(1500, reading, log)
    _add(sm, a, b)
    for s in (a, b):
        s.status = type("S", (), {"value": "active"})()
        s.is_idle = lambda timeout, now=None: False  # type: ignore[attr-defined]
        s.poisoned = False
    asyncio.run(sm.sweep.cleanup_once())
    assert [e for e in log if e.startswith("close")] == ["close 1500", "close 1000"], log


# --- the facts ------------------------------------------------------------------------------------


def test_the_admission_facts_carry_admit_and_reason_only():
    reading = {"mb": 0.80 * LIMIT_MB}
    sm = _manager(reading)
    facts = sm.memory_policy.memory_facts(sm.memory.read(), field="HOL-Number_Theory")
    adm = facts["admission"]
    assert set(adm["sessions"]) >= {"HOL", "HOL-Number_Theory"}
    for row in adm["sessions"].values():
        assert set(row) == {"admit", "reason"} and row == {"admit": True, "reason": None}, row
    assert adm["build"] == {"admit": True, "reason": None}
    assert "reserved_mb" not in facts
    reading["mb"] = 0.90 * LIMIT_MB
    adm = sm.memory_policy.memory_facts(sm.memory.read())["admission"]
    assert adm["sessions"]["HOL"] == {"admit": False, "reason": "memory"}
    assert adm["build"] == {"admit": False, "reason": "memory"}


def test_the_admission_facts_say_pool_full_by_count():
    reading = {"mb": 2000.0}
    sm = _manager(reading, pool_size=1)
    _add(sm, _Idle(800, reading, leased=True))
    adm = sm.memory_policy.memory_facts(sm.memory.read())["admission"]
    assert adm["sessions"]["HOL"] == {"admit": False, "reason": "pool_full"}


def test_the_startup_check_has_no_estimate_arithmetic():
    sm = _manager({"mb": 1000.0}, pool_size=24)
    warnings = sm.memory_policy.log_capacity_warnings(
        mm.MemorySnapshot(
            used_bytes=1000 * MB, limit_bytes=LIMIT_MB * MB, source=mm.SOURCE_CGROUP_V2
        )
    )
    assert not any("per session" in w or "gateway JVM" in w for w in warnings), warnings


def test_creates_wait_for_each_other_on_one_lock_per_event_loop():
    """The create turn is an asyncio lock bound to the running loop (tests run several)."""
    sm = _manager({"mb": 1000.0})
    seen = []

    async def go() -> None:
        async with memory_plan.create_turn(sm):
            seen.append(threading.get_ident())

    asyncio.run(go())
    asyncio.run(go())
    assert len(seen) == 2


# A create cancelled after its prover started leaves no prover running (``docs/MEMORY.md``,
# "Admission").
#
# Between the prover's start and the session's registration a create reads the prover's pid, heap
# and RSS. A cancel there (a fill job's DELETE, release, close or reap while it creates a helper
# session) hands the unregistered session to a closing thread with no await: the cancel returns at
# once and is never replaced by the close's own error, the prover is closed, and the backend's tag
# stays "a creation in flight" until that close returns, so the orphan reaper leaves it to the
# close.


@pytest.mark.parametrize("slow", ["refresh_memory", "read_rss"])
def test_a_create_cancelled_after_its_prover_started_leaves_no_prover(monkeypatch, slow):
    from server.app.sessions import session_class  # noqa: PLC0415
    from server.app.sessions import session_manager as smod  # noqa: PLC0415

    exits: List[str] = []

    class _Raw:
        def exit(self) -> None:
            exits.append("exit")

    sm = _manager({"mb": 0.50 * LIMIT_MB})
    sm.gateway.get_repl_backend_tagged = lambda tag, *a: _Raw()  # type: ignore[assignment]

    def slow_fn(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.5)
        return None

    if slow == "refresh_memory":
        monkeypatch.setattr(smod, "refresh_memory", slow_fn)
    else:
        monkeypatch.setattr(session_class.ProverMemory, "read_rss", slow_fn)

    async def go() -> None:
        task = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="L"))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.8)

    asyncio.run(go())
    assert len(sm._lru) == 0
    assert exits, "the prover was left running"
    assert not sm._creating_tags, sm._creating_tags


def test_a_cancelled_create_returns_at_once_and_its_prover_is_closed(monkeypatch):
    """The cancel does not wait for the close (a wedged JVM's close takes up to ~125 s)."""
    from server.app.sessions import session_manager as smod  # noqa: PLC0415

    log: List[str] = []

    class _SlowExit:
        def exit(self) -> None:
            time.sleep(1.0)
            log.append("exit")

    sm = _manager({"mb": 0.50 * LIMIT_MB})
    sm.gateway.get_repl_backend_tagged = lambda tag, *a: _SlowExit()  # type: ignore[assignment]

    def slow(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.5)
        return False

    monkeypatch.setattr(smod, "refresh_memory", slow)

    async def go() -> float:
        a = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="A"))
        await asyncio.sleep(0.2)
        a.cancel()
        t0 = time.time()
        with pytest.raises(asyncio.CancelledError):
            await a
        took = time.time() - t0
        await asyncio.sleep(1.6)
        return took

    took = asyncio.run(go())
    assert took < 0.7, took  # the refresh thread ends; the close is not awaited
    assert log == ["exit"] and not sm._creating_tags and not sm._lru, (log, sm._creating_tags)


def test_a_raising_close_keeps_the_cancel(monkeypatch):
    """A close that raises never replaces the ``CancelledError`` (a fill job reads any other
    exception from a helper's create as "no helper" and would go on), and the tag is dropped."""
    from server.app.sessions import session_class  # noqa: PLC0415
    from server.app.sessions import session_manager as smod  # noqa: PLC0415

    sm = _manager({"mb": 0.50 * LIMIT_MB})

    def slow(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.5)
        return False

    def bad_close(self: Any) -> None:
        raise RuntimeError("close failed")

    monkeypatch.setattr(smod, "refresh_memory", slow)
    monkeypatch.setattr(session_class.MemoryAwareSession, "close", bad_close)

    async def go() -> Any:
        a = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="A"))
        await asyncio.sleep(0.2)
        a.cancel()
        try:
            await a
        except BaseException as exc:  # pylint: disable=broad-exception-caught
            await asyncio.sleep(0.6)
            return exc
        return None

    got = asyncio.run(go())
    assert isinstance(got, asyncio.CancelledError), got
    assert not sm._creating_tags


def test_a_create_whose_reads_succeed_registers_as_before():
    sm = _manager({"mb": 0.50 * LIMIT_MB})
    got = asyncio.run(_one(sm))
    assert type(got).__name__ == "MemoryAwareSession" and len(sm._lru) == 1
    assert not sm._creating_tags


# One admission or relief at a time (``docs/MEMORY.md``, "Relief").
#
# A create's admission and the relief run under ``manager.relief_lock``, held by the worker thread
# that runs them, so each reads after the other's closes: two reliefs never close two idle sessions
# where one close admits. The sweep's relief does not wait for the lock: while another admission or
# relief runs it skips this pass (that one reads after each close and stops at the same reading).
# After a skipped candidate (closed by another path, leased or busy) the relief reads again and
# stops if the reading admits. A create cancelled while its admission thread waits for the lock
# does nothing once its thread holds it. Lock order: ``relief_lock``, then the pool's lock.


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


# Kept memory rules whose only tests went with removed mechanisms.
#
# - Shutdown cancels the background sweep: a server stop does not wait for the sweep's loop.
# - A closed session's prover is not read: a memory answer for a discarded session does not wait on
#   a closed backend (``session_memory.read_memory``).
# - A session leased between the relief's choice and its close is kept: ``memory_plan.close_one``
#   checks the lease and the operation again under the pool's lock, where ``acquire`` leases, so a
#   leased session is never closed for memory.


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


# The owner's decisions on isolation round 2's open items (2026-11-20), server side.
#
# R3 (item 3): "it is up to the caller whether to retry, so no automatic retry should be allowed".
# The memory answers (503 ``memory_pressure``, 503 ``pool_full``, 503 ``bigstep_time_cut``) say
# ``retry: unknown`` (a new word: the server cannot tell whether a retry helps; the caller decides
# from the facts) with no ``retry_after_s`` and no ``Retry-After``; the server's own memory re-reads
# before a refusal are gone.
#
# R2 (item 2 (b)): a big-step build that timed out was cut short (503 ``bigstep_time_cut``) only
# when its waits took more than max(1 s, 5 % of the timeout).


def test_r3_a_refused_create_reads_memory_once_and_never_waits(monkeypatch):
    """The server's own re-reads before refusing a create are gone (decision 3): one relief
    (evict idle sessions, read again) decides; a refusal comes at once, with no sleep."""
    import asyncio  # noqa: PLC0415

    from server.app.memory import memory_monitor as mm  # noqa: PLC0415
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415
    from tests.memory.test_external_pressure import _FakeGateway, _monitor, _snap  # noqa: PLC0415

    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.read = lambda: _snap(13900, 14336)  # type: ignore[method-assign]  # 97 %: no room
    sm.gateway = _FakeGateway()
    sm.gateway_life.ensure = lambda: None  # type: ignore[method-assign]
    reads: list[int] = []
    real_read = sm.memory.read

    def read() -> Any:
        reads.append(1)
        return real_read()

    sm.memory.read = read  # type: ignore[method-assign]
    slept: list[float] = []
    real_sleep = asyncio.sleep

    async def no_sleep(s: float, *a: Any, **k: Any) -> Any:
        slept.append(s)
        return await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    assert mm  # the monitor module is the one the manager reads through

    async def create() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id="L1")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(create())
    assert type(got).__name__ == "MemoryPressure", got
    assert len(reads) == 1, reads  # the plan refuses on one fresh reading, closing nothing (M3)
    assert not [s for s in slept if s >= 1.0], slept
    assert sm.gateway.created == 0
