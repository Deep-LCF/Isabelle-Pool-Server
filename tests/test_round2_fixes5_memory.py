"""Fifth fix round, Part B (memory; the reviewer's MEM re-audit of the fourth fix round,
2026-11-24). Unit-level fakes only: no server, no Isabelle.

B1 (MEM6-1; owner Q4, "the common procedure"): a closed session's last RSS counts as credit only
while its prover process exists (a zombie counts as gone); once it is gone the fresh reading shows
the free, so the credit is 0. No drop is split, no base, no fold; 20 s stays an upper bound, and
the only bound where liveness cannot be read. The relief closes one idle session with no lease and
waits until its prover has exited (bounded), then reads again. Each test starts from the reviewer's
scratch test (``r6audit_MEM/snap2/tests/test_mem6_scratch.py``), inverted; the provers here have
pids, and a fake process table says which are alive.
"""
from __future__ import annotations

import asyncio
import itertools
import threading
import time
from typing import Any, Set

import pytest

from server.app.services import memory_monitor, prover_exit
from tests.test_round2_fixes2_memory import MB, _IdleSession, _create_manager

_PIDS = itertools.count(40000)


def live_table(monkeypatch: Any) -> Set[int]:
    """A fake process table for the release ledger and the relief: the pids that exist (a gone pid
    reads gone; no pid reads unknown). Also used by the earlier rounds' ledger tests."""
    table: Set[int] = set()
    monkeypatch.setattr(prover_exit, "prover_alive",
                        lambda pid, starttime=None: None if pid is None else pid in table)
    return table


def with_prover(session: Any, table: Set[int]) -> Any:
    """Give ``session`` a live prover pid in ``table``."""
    session.ml_pid, session.ml_starttime = next(_PIDS), 1
    table.add(session.ml_pid)
    return session


@pytest.fixture(name="alive")
def _alive(monkeypatch: Any) -> Set[int]:
    """The process table: the pids that exist (a gone pid reads gone; no pid reads unknown)."""
    table: Set[int] = set()
    monkeypatch.setattr(prover_exit, "prover_alive",
                        lambda pid, starttime=None: None if pid is None else pid in table)
    return table


class _Prover(_IdleSession):
    """A pool session with a prover process: it exits when the session closes (``gone_after``
    seconds later in a thread when given: a slow exit)."""

    def __init__(self, rss_mb: float, alive: Set[int], on_close: Any = lambda: None,
                 gone_after: float = 0.0) -> None:
        super().__init__(rss_mb, on_close)
        self.ml_pid, self.ml_starttime = next(_PIDS), 1
        alive.add(self.ml_pid)
        self._alive, self._after = alive, gone_after

    def close(self) -> None:
        if self._after <= 0:
            super().close()
            self._alive.discard(self.ml_pid)
            return
        self.closed = True

        def exit_later() -> None:
            time.sleep(self._after)
            self._on_close()
            self._alive.discard(self.ml_pid)

        threading.Thread(target=exit_later, daemon=True).start()


def _reads(sm: Any, reading: dict) -> None:
    from tests.test_memory_batch3 import _snap  # noqa: PLC0415

    def read() -> Any:
        s = _snap(reading["mb"], 14336)
        sm.memory.last_snapshot = s
        return s

    sm.memory.read = read  # type: ignore[method-assign]


def _credit_mb(sm: Any, used_mb: float) -> float:
    from tests.test_memory_batch3 import _snap  # noqa: PLC0415
    return sm.pending_release_bytes(_snap(used_mb, 14336)) / MB


def _prune(sm: Any, used_mb: float) -> None:
    from tests.test_memory_batch3 import _snap  # noqa: PLC0415
    sm.prune_release_ledger(_snap(used_mb, 14336))


async def _create(sm: Any) -> Any:
    try:
        return await sm._create_session(["Main"], "HOL", lease_id="L1")  # pylint: disable=protected-access
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return exc


# ---- B1 (MEM6-1) ------------------------------------------------------------------------------


def test_b1_mem6_1a_a_rise_elsewhere_changes_nothing_the_facts_and_the_create_agree(monkeypatch, alive):
    """The reviewer's test_mem6_1a, inverted: X (300 MB) ended, its prover still alive; the reading
    rises by 250 MB elsewhere; Y (idle, 300 MB) is evicted and its prover exits. Truth: X's 300 MB
    still to come: 10450 - 300 + 2048 = 12198 > 12185.6: both refuse."""
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    _reads(sm, reading)
    sm.memory.read()
    sm.note_release(_Prover(300, alive))  # X: ended, prover alive
    reading["mb"] = 10750.0  # a rise elsewhere
    sm.memory.read()
    y = _Prover(300, alive, on_close=lambda: reading.update(mb=reading["mb"] - 300))
    sm._lru[y.session_id] = y  # pylint: disable=protected-access
    said = sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]
    got = asyncio.run(_create(sm))
    if hasattr(got, "close"):
        got.close()
    assert said["admit"] is False and y.closed, said
    assert type(got).__name__ == "MemoryPressure", got  # the create agrees with the facts
    assert _credit_mb(sm, reading["mb"]) == 300  # X alone: Y's prover is gone


def test_b1_mem6_1b_an_alive_prover_keeps_its_credit_a_gone_one_has_none(alive):
    """The reviewer's test_mem6_1b, inverted: X (2000 MB) alive, B (1000 MB) gone; a rise between
    them changes nothing; a prune keeps X whole."""
    from tests.test_round2_fixes2_memory import _ledger_manager  # noqa: PLC0415
    sm, _snapf = _ledger_manager(10000)
    sm.note_release(_Prover(2000, alive))  # X
    b = _Prover(1000, alive)
    sm.note_release(b)
    alive.discard(b.ml_pid)  # B freed
    assert _credit_mb(sm, 11000) == 2000
    _prune(sm, 11000)
    assert _credit_mb(sm, 11000) == 2000


def test_b1_mem6_1c_an_expired_entry_takes_nothing_and_a_gone_one_neither(alive):
    """The reviewer's test_mem6_1c, inverted: X expired (its prover still alive: the bound ends
    the credit); B gone: no credit at all, before and after a prune."""
    from tests.test_round2_fixes2_memory import _ledger_manager  # noqa: PLC0415
    sm, _snapf = _ledger_manager(10000)
    sm.note_release(_Prover(2000, alive))  # X
    lock, ledger = sm._ledger()  # pylint: disable=protected-access
    with lock:
        ledger[0] = ledger[0][:-1] + (time.time() - 1.0,)  # X's 20 s have passed
    b = _Prover(1000, alive)
    sm.note_release(b)
    alive.discard(b.ml_pid)
    assert _credit_mb(sm, 9000) == 0
    _prune(sm, 9000)
    assert _credit_mb(sm, 9000) == 0 and ledger == []


def test_b1_mem6_1d_the_facts_and_the_create_agree(monkeypatch, alive):
    """The reviewer's test_mem6_1d, inverted: X (300) and Z (200) ended, both provers alive; Y idle
    (300) is evicted and exits. Facts: 10700 - 300 - 500 + 2048 = 11948: admit; the create: 10400 -
    500 + 2048 = 11948: admit."""
    reading = {"mb": 10900.0}
    sm = _create_manager(monkeypatch, reading)
    _reads(sm, reading)
    sm.memory.read()
    sm.note_release(_Prover(300, alive))  # X
    reading["mb"] = 10700.0
    sm.memory.read()
    sm.note_release(_Prover(200, alive))  # Z
    y = _Prover(300, alive, on_close=lambda: reading.update(mb=reading["mb"] - 300))
    sm._lru[y.session_id] = y  # pylint: disable=protected-access
    said = sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]
    got = asyncio.run(_create(sm))
    if hasattr(got, "close"):
        got.close()
    assert said["admit"] is True and y.closed, said
    assert type(got).__name__ != "MemoryPressure", got


def test_b1_mem6_1e_one_rise_hides_no_later_close(alive):
    """The reviewer's test_mem6_1e, inverted: X frees at once, a rise of 4000 MB elsewhere, three
    1000 MB closes that free at once, a prune after each: nothing is still to come."""
    from tests.test_round2_fixes2_memory import _ledger_manager  # noqa: PLC0415
    sm, _snapf = _ledger_manager(10000)
    x = _Prover(2000, alive)
    sm.note_release(x)
    alive.discard(x.ml_pid)
    used = 12000.0
    for _ in range(3):
        p = _Prover(1000, alive)
        sm.note_release(p)
        alive.discard(p.ml_pid)
        used -= 1000.0
        _prune(sm, used)
    assert _credit_mb(sm, used) == 0


def test_b1_a_prover_whose_liveness_cannot_be_read_keeps_its_credit_to_the_bound(monkeypatch, alive):
    """No pid: liveness unknown; the 20 s bound alone applies (the brief)."""
    from tests.test_round2_fixes2_memory import _ledger_manager  # noqa: PLC0415
    sm, _snapf = _ledger_manager(10000)
    sm.note_release(_IdleSession(1500, lambda: None))  # never probed: no pid
    assert _credit_mb(sm, 8000) == 1500  # a drop changes nothing either


def test_b1_the_relief_waits_for_the_evicted_prover_to_exit(monkeypatch, alive):
    """A slow exit: the evicted prover leaves 2.5 s after its close. The old fixed 2 s pause read
    too early and evicted a second session; waiting for the exit evicts one."""
    from server.app.core.config import Memory  # noqa: PLC0415
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_memory_batch3 import _monitor  # noqa: PLC0415
    monkeypatch.setattr(Memory, "EVICTION_SETTLE_S", Memory.EVICTION_SETTLE_S)  # the default bound
    reading = {"mb": 13000.0}  # above 85 %
    sm = SessionManager()
    sm.memory = _monitor()
    _reads(sm, reading)
    sm.memory_management_enabled = True
    s1 = _Prover(2000, alive, on_close=lambda: reading.update(mb=reading["mb"] - 2000), gone_after=2.5)
    s2 = _Prover(1500, alive, on_close=lambda: reading.update(mb=reading["mb"] - 1500))
    s1.last_activity, s2.last_activity = time.time() - 60, time.time() - 30  # s1 first (larger)
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s1.session_id] = s1  # pylint: disable=protected-access
        sm._lru[s2.session_id] = s2  # pylint: disable=protected-access
    sm._relieve_memory_pressure("test")  # pylint: disable=protected-access
    assert s1.closed and not s2.closed, (s1.closed, s2.closed)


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


def test_b3_a_prune_keeps_every_other_credit_unchanged(alive):
    """MEM6-4: a prune never changes the credit of the entries it keeps."""
    from tests.test_round2_fixes2_memory import _ledger_manager  # noqa: PLC0415
    sm, _snapf = _ledger_manager(10000)
    keep = [_Prover(mb, alive) for mb in (700, 1100)]
    gone = _Prover(900, alive)
    for p in (keep[0], gone, keep[1]):
        sm.note_release(p)
    alive.discard(gone.ml_pid)
    before = _credit_mb(sm, 9000)
    _prune(sm, 9000)
    assert before == _credit_mb(sm, 9000) == 1800


def test_b3_prover_alive_reads_the_process_table(tmp_path, monkeypatch):
    """The liveness check itself, on a fake /proc: a running prover is alive; a zombie, a missing
    pid or a pid reused by another start counts as gone; no pid is unknown."""
    root = tmp_path / "proc"
    for pid, state, start in ((501, "S", 100), (502, "Z", 100), (503, "R", 300)):
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "stat").write_text(
            f"{pid} (poly) {state} 1 {pid} {pid} 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {start} 0 0\n")
    monkeypatch.setattr(memory_monitor, "_PROC_ROOT", str(root))
    assert prover_exit.prover_alive(501, 100) is True
    assert prover_exit.prover_alive(502, 100) is False  # a zombie counts as gone
    assert prover_exit.prover_alive(504, 100) is False  # gone
    assert prover_exit.prover_alive(503, 100) is False  # the pid reused by another process
    assert prover_exit.prover_alive(None) is None
    assert prover_exit.wait_prover_exit(502, 100, 1.0) is True
    t0 = time.time()
    assert prover_exit.wait_prover_exit(501, 100, 0.2) is False and time.time() - t0 < 1.0
