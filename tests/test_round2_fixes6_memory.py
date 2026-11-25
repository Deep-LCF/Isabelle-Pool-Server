"""The replacement round, Part B (memory research M1-M5; owner, 2026-11-24): tests written first,
from the new design (B0). Each is ``xfail(strict=True)`` until the item that makes it pass, which
removes the mark (``BUILDER_BRIEF_ROUND2_FIXES6.md`` §3).

- (1) A create right after a completed close admits on the fresh reading, with no credit anywhere
  (M1: a close returns after its prover's exit, so the reading already shows the free). The
  reviewer's MEM7-1 scratch test, inverted: a reset session's close credits nothing.
- (2) The memory facts and a real create agree, on many sequences (fakes: closes, GCs, a memory
  rise elsewhere, the host floor; concurrent creates aside) (M3: one plan function).
- (3) The host floor: idle sessions are closed only if their counted memory would lift it.
- (4) A full pool is refused before any prover starts (M3).
- (5) Never more than one GC running in provers: the reviewer's MEM7-2 scratch test, inverted (M4).
- (6) The JVM step returns free heap, and the facts show the JVM's share (M5).
- MEM7-3, inverted (M2): a close that fails to stop its prover means no second close in that sweep;
  a close that returns is waited for, with no separate exit wait.
"""
from __future__ import annotations

import asyncio
import random
import time
import uuid
from typing import Any, Dict, List, Optional

import pytest

from server.app.services import memory_monitor as mm
from tests.test_memory_batch3 import _FakeGateway, _FakeRaw, _monitor

MB = 1024 * 1024
LIMIT_MB = 14336  # 85 %: 12185.6 MB; the floor 512 MB


class _NoWaitGateway(_FakeGateway):
    """The fake gateway without its 0.3 s creation delay; counts prover starts."""

    def get_repl_backend_with_initial_theories(self, **kw: Any) -> Any:
        self.created += 1
        return _FakeRaw()


class _Idle:
    """An idle pool session whose close returns after its prover's exit: the reading has dropped
    by its RSS when ``close`` returns (measured, MEASURE.md; M1)."""

    def __init__(self, rss_mb: float, reading: Dict[str, float], *, leased: bool = False,
                 in_use: bool = False, fail_close: bool = False) -> None:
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
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    sm = SessionManager()
    sm.memory = _monitor()

    def read() -> Any:
        host = reading.get("host")
        snap = mm.MemorySnapshot(used_bytes=int(reading["mb"] * MB), limit_bytes=LIMIT_MB * MB,
                                 host_available_bytes=None if host is None else int(host * MB))
        sm.memory.last_snapshot = snap
        return snap

    sm.memory.read = read  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    sm.pool_size = pool_size
    sm.gateway = _NoWaitGateway()
    sm._ensure_gateway = lambda: None  # type: ignore[method-assign]  # pylint: disable=protected-access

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
    return sm.memory_facts(sm.memory.read())["admission"]["sessions"][field]


# --- (1) M1: no credit anywhere; a completed close is already in the reading ---------------------


def test_b0_1_a_create_right_after_a_completed_close_decides_on_the_fresh_reading(monkeypatch):
    """The reviewer's MEM7-1 (a reset session's close credited the gone prover's RSS for 20 s),
    inverted. Others hold 11000 MB; S's prover (2500 MB) was replaced at a reset by one of
    1000 MB; the client closes S, and the reading shows 11000. A HOL create needs 11000 + 2048 =
    13048 > 12185.6 (85 %): refused, and the facts say so, on the fresh reading alone."""
    reading: Dict[str, Any] = {"mb": 12000.0}
    sm = _manager(monkeypatch, reading)
    s = _Idle(2500, reading, leased=True)  # rss_bytes kept from before the reset (MEM7-1)
    s.rss_bytes = 2500 * MB
    _add(sm, s)
    reading["mb"] = 12000.0  # the old prover left at the reset; the new one holds 1000 MB
    with sm._lock:  # pylint: disable=protected-access
        sm.pop_ended_locked(s.session_id, "closed by its client")
    reading["mb"] = 11000.0  # the close returned after the prover's exit
    said = _said(sm)
    got = _create(sm)
    assert said["admit"] is False and not _admitted(got), (said, got)
    assert type(got).__name__ == "MemoryPressure"
    assert not hasattr(sm, "pending_release_bytes") and not hasattr(sm, "note_release")


# --- (2) M3: the facts and a real create agree --------------------------------------------------


def _sequence(seed: int) -> List[Any]:
    rnd = random.Random(seed)
    ops: List[Any] = []
    for _ in range(rnd.randint(3, 7)):
        ops.append(rnd.choice([("rise", rnd.choice([-800, -300, 300, 900])),
                               ("gc", rnd.randint(0, 2), rnd.choice([100, 400])),
                               ("close", rnd.randint(0, 2)),
                               ("create", rnd.choice(["HOL", "HOL-Library"]))]))
    ops.append(("create", "HOL"))
    return ops


def _run_sequence(monkeypatch: Any, seed: int) -> List[Any]:
    """One sequence; returns the creates where the facts and the create disagreed."""
    rnd = random.Random(1000 + seed)
    host = rnd.choice([None, None, 3000.0, 700.0, 300.0])
    reading: Dict[str, Any] = {"mb": float(rnd.choice([8000, 9500, 10500, 11500])), "host": host}
    sm = _manager(monkeypatch, reading, pool_size=rnd.choice([3, 4, 24]))
    pool = [_Idle(rnd.choice([600, 1200, 2500]), reading, leased=rnd.random() < 0.3)
            for _ in range(3)]
    _add(sm, *pool)
    wrong: List[Any] = []
    for op in _sequence(seed):
        if op[0] == "rise":
            reading["mb"] = max(1000.0, reading["mb"] + op[1])
        elif op[0] == "gc":
            s = pool[op[1]]
            if not s.closed:
                freed = min(op[2] * MB, s.rss_bytes)
                s.rss_bytes -= freed
                reading["mb"] -= freed / MB
        elif op[0] == "close":
            s = pool[op[1]]
            if not s.closed:
                with sm._lock:  # pylint: disable=protected-access
                    if s.session_id in sm._lru:  # pylint: disable=protected-access
                        sm.pop_ended_locked(s.session_id, "closed by its client")
                s.close()
        else:
            said = _said(sm, op[1])
            got = _create(sm, op[1])
            if said["admit"] is not _admitted(got):
                wrong.append((seed, op, said, type(got).__name__, dict(reading)))
            if _admitted(got):
                reading["mb"] += 1000.0  # the new session's prover
    return wrong


def test_b0_2_the_facts_and_a_real_create_agree_on_every_sequence(monkeypatch):
    wrong = [w for seed in range(40) for w in _run_sequence(monkeypatch, seed)]
    assert not wrong, wrong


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
    """200 MB available; one idle session counts 900 MB: closing it lifts the floor (1100 MB): the
    facts admit, and the create closes it and is admitted."""
    reading: Dict[str, Any] = {"mb": 5000.0, "host": 200.0}
    sm = _manager(monkeypatch, reading)
    a = _Idle(900, reading)
    _add(sm, a)
    said = _said(sm)
    got = _create(sm)
    assert said["admit"] is True and _admitted(got) and a.closed, (said, got)


# --- (4) a full pool, refused before any prover starts ------------------------------------------


def test_b0_4_a_full_pool_is_refused_before_any_prover_starts(monkeypatch):
    reading: Dict[str, Any] = {"mb": 2000.0}
    sm = _manager(monkeypatch, reading, pool_size=2)
    _add(sm, _Idle(500, reading, leased=True), _Idle(500, reading, leased=True))
    said = _said(sm)
    got = _create(sm)
    assert type(got).__name__ == "PoolExhausted" and said["admit"] is False
    assert sm.gateway.created == 0  # no prover was started and closed again


# --- (5) M4: never more than one GC running in provers ------------------------------------------


def test_b0_5_never_more_than_one_gc_runs_in_provers(monkeypatch):
    """The reviewer's MEM7-2, inverted: a prover GC takes 1.0 s while a probe's budget is 0.1 s;
    four due sessions, one sweep with a 2 s pass budget. The GC operation ends only when the
    prover's GC ends (a fresh post-GC heap probe), so the GCs never overlap."""
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests import test_isolation_round as tir  # noqa: PLC0415
    from tests.test_round2_fixes3_memory import _Tier  # noqa: PLC0415
    spans: List[List[float]] = []
    t0 = [time.time()]
    sm = SessionManager()
    sm.memory_management_enabled = True
    sm.memory = _Tier("critical", [], "critical")

    def wire(sess: Any) -> None:
        state = {"until": 0.0}

        def full_gc(_self: Any) -> None:
            now = time.time() - t0[0]
            state["until"] = now + 1.0
            spans.append([now, now + 1.0])

        def probe(*_a: Any, **_k: Any) -> bool:  # a fresh heap sample only after the GC
            left = state["until"] - (time.time() - t0[0])
            if left > 0:  # the overlay waits behind the GC and hits its budget, as the real one
                time.sleep(min(left, 0.1))
                sess.mem_probe_error = "budget"
                return False
            sess.ml_heap = {"size_heap": 500 * MB}
            return True

        monkeypatch.setattr(type(sess.backend.raw), "full_gc", full_gc, raising=False)
        sess.maybe_probe_mem = probe  # type: ignore[method-assign]

    for _ in range(4):
        s = tir._session(sm)  # pylint: disable=protected-access
        s.last_activity = time.time() - 5
        wire(s)
    sm.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    sm._relieve_memory_pressure = lambda *_a, **_k: None  # type: ignore[method-assign]  # pylint: disable=protected-access
    sm.gateway = None
    sm.sweep_interval = lambda: 4.0  # type: ignore[method-assign]  # a 2 s pass budget

    async def go() -> None:
        t0[0] = time.time()
        await sm.cleanup_once()
        task = getattr(sm, "_gc_pass", None)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    edges = sorted([(a, 1) for a, _b in spans] + [(b, -1) for _a, b in spans])
    now = peak = 0
    for _t, step in edges:
        now += step
        peak = max(peak, now)
    assert spans and peak == 1, spans


# --- (6) M5: the JVM step -----------------------------------------------------------------------


class _Jvm:
    """The gateway JVM's memory, as IPS's Scala reports it (MemoryMXBean): a release returns the
    free heap (a GC, then the uncommit)."""

    def __init__(self) -> None:
        self.used, self.committed, self.releases = 300 * MB, 3000 * MB, 0

    def jvm_memory(self) -> Dict[str, int]:
        return {"heap_used_bytes": self.used, "heap_committed_bytes": self.committed,
                "nonheap_committed_bytes": 200 * MB}

    def jvm_release(self) -> Dict[str, int]:
        self.releases += 1
        self.committed = 600 * MB
        return self.jvm_memory()


def test_b0_6_the_jvm_step_runs_under_pressure_and_the_facts_show_the_jvms_share(monkeypatch):
    from server.app.services import memory_gc  # noqa: PLC0415
    reading: Dict[str, Any] = {"mb": 10500.0}  # 73 %: warning
    sm = _manager(monkeypatch, reading)
    jvm = _Jvm()
    sm.gateway.jvm_memory, sm.gateway.jvm_release = jvm.jvm_memory, jvm.jvm_release
    sm.memory.read()
    sm.memory.last_state = "warning"
    asyncio.run(memory_gc.jvm_step(sm))
    facts = sm.memory_facts(sm.memory.read())
    assert jvm.releases == 1
    assert facts["jvm"]["heap_committed_mb"] == 600 and facts["jvm"]["heap_used_mb"] == 300
    sm.memory.last_state = "ok"
    asyncio.run(memory_gc.jvm_step(sm))
    assert jvm.releases == 1  # only under pressure (warning or critical)


# --- MEM7-3, inverted (M2): the relief waits for the close; a failed close stops it -------------


def test_b2_mem7_3_a_close_that_fails_to_stop_its_prover_means_no_second_close(monkeypatch):
    reading: Dict[str, Any] = {"mb": 13000.0}
    sm = _manager(monkeypatch, reading)
    s1 = _Idle(2000, reading, fail_close=True)
    s2 = _Idle(1500, reading)
    s1.last_activity, s2.last_activity = time.time() - 60, time.time() - 30
    _add(sm, s1, s2)
    sm._relieve_memory_pressure("test")  # pylint: disable=protected-access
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
    sm._relieve_memory_pressure("test")  # pylint: disable=protected-access
    assert s1.closed and not s2.closed  # 11000 MB after s1: admitted (85 % is 12185.6)
    assert importlib.util.find_spec("server.app.services.prover_exit") is None


# --- B4, the settle's two other answers ---------------------------------------------------------


def test_b4_a_probe_with_nothing_to_host_it_ends_the_settle_at_once():
    """A session with no theory begun answers the heap probe with nothing and no error: the GC's
    end cannot be seen there, so the settle does not wait (it used to spin to its bound). Since
    the seventh round (MEM8-3) it says so (None) and marks the session: the pass ends there."""
    from server.app.services import memory_gc  # noqa: PLC0415

    class _S:
        mem_probe_error = None

        def maybe_probe_mem(self, **_k: Any) -> bool:
            return False

    t0 = time.time()
    blind = _S()
    assert memory_gc._settle(blind) is None  # pylint: disable=protected-access
    assert time.time() - t0 < 0.5 and vars(blind).get(memory_gc.UNSETTLED)


def test_b4_a_gc_unsettled_at_its_bound_holds_the_next_pass(monkeypatch):
    """A GC whose prover still collects at the settle bound marks its session; the next pass
    waits for it first and starts no other GC while it waits. Since the seventh round (MEM8-3)
    that wait is one bound: its end still not seen, the pass goes on, so one probe that cannot
    answer (a kept run) never stops L1 for every session."""
    from server.app.services import memory_gc  # noqa: PLC0415
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests import test_isolation_round as tir  # noqa: PLC0415
    from tests.test_round2_fixes3_memory import _Tier  # noqa: PLC0415
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.2)
    sm = SessionManager()
    sm.memory_management_enabled = True
    sm.memory = _Tier("critical", [], "critical")
    busy, other = tir._session(sm), tir._session(sm)  # pylint: disable=protected-access
    gcs: List[Any] = []

    def still_collecting(*_a: Any, **_k: Any) -> bool:
        busy.mem_probe_error = "budget"
        return False

    busy.maybe_probe_mem = still_collecting  # type: ignore[method-assign]
    for s in (busy, other):
        s.last_activity = time.time() - 5
        monkeypatch.setattr(type(s.backend.raw), "full_gc", lambda _self: gcs.append(1), raising=False)
    assert memory_gc._settle(busy) is False and vars(busy).get("gc_unsettled")  # pylint: disable=protected-access
    vars(busy)["last_gc_at"] = time.time()  # its own GC was this one
    t0 = time.time()
    other.maybe_probe_mem = lambda *a, **k: True  # type: ignore[method-assign]
    assert asyncio.run(memory_gc.sweep(sm, 5.0)) == 1 and gcs == [1]
    assert time.time() - t0 >= 0.2  # it waited one bound for busy's GC first
    assert not vars(busy).get("gc_unsettled")
