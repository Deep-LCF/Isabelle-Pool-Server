"""Bug 16 / audit SRV-1: the idle-cleanup sweep must never block the event loop.

Before the fix ``cleanup_idle_sessions`` called the synchronous ``close_session``
(up to the backend exit/join timeouts per session), the relief (``memory_plan``)
(a loop with ``time.sleep`` settles) and the Py4J liveness probe inline, freezing
every endpoint — ``/healthz`` included — for as long as they took. Now each of
those runs in ``asyncio.to_thread``. No Isabelle backend needed: the manager is a
bare shell and the blocking calls are stand-ins that sleep.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any, List, Tuple  # noqa: E402

import pytest  # noqa: E402

from server.app.core import procfs
from server.app.core.config import Memory
from server.app.fill.fill_sorries import FillJobs
from server.app.gateway.backend_reaper import BackendReaper
from server.app.memory import memory_plan
from server.app.sessions.session_manager import SessionManager  # noqa: E402
from server.app.smallstep.session import SessionStatus

from tests.fill import test_fill_isolation as tir  # noqa: E402
from tests.fakes.processes import install
from tests.memory.test_memory_api import api  # noqa: E402,F401  (fixture)
from tests.memory.test_session_memory import _manager_with, _session, _stats


class _IdleSession:
    """Just what the sweep reads: status, leased, is_idle, last_activity, field."""

    status = SessionStatus.ACTIVE
    leased = False
    lease_id = None
    field = "HOL"
    in_use = False
    waiting_for_slot = False

    def __init__(self):
        self.last_activity = 0.0  # idle since the epoch

    def is_idle(self, timeout, now=None):
        return True


class _AdmitsMemory:
    def can_admit(self, snap=None):
        return True


def _bare_manager(n_sessions: int, close_seconds: float):
    mgr = SessionManager()
    mgr._lru = {uuid.uuid4(): _IdleSession() for _ in range(n_sessions)}
    mgr.idle_timeout = 1.0
    mgr.max_lease_age = 1.0
    mgr.memory_management_enabled = True
    mgr.memory = _AdmitsMemory()
    mgr.gateway = None  # skip the gateway-recovery branch
    closed = []

    def slow_close(sid, *, require_lease=True, reason="", **_):  # stands in for the blocking close
        time.sleep(close_seconds)
        closed.append(sid)
        mgr._lru.pop(sid, None)
        return True  # closed, as the real close says (fifth fix round C1)
        return True

    mgr.close_session = slow_close
    return mgr, closed


async def _ticker(stop: asyncio.Event, gaps: list):
    """Records the largest gap between consecutive loop iterations — a blocked
    loop shows up as one gap the size of the blocking call."""
    last = time.monotonic()
    while not stop.is_set():
        await asyncio.sleep(0.01)
        now = time.monotonic()
        gaps.append(now - last)
        last = now


def test_cleanup_sweep_keeps_event_loop_responsive():
    asyncio.run(_run_responsive())


async def _run_responsive():
    mgr, closed = _bare_manager(n_sessions=3, close_seconds=0.3)
    stop = asyncio.Event()
    gaps: list = []
    ticker = asyncio.create_task(_ticker(stop, gaps))

    t0 = time.monotonic()
    result = await mgr.sweep.cleanup_once()
    elapsed = time.monotonic() - t0
    stop.set()
    await ticker

    assert len(closed) == 3 and sorted(result) == sorted(closed)
    assert elapsed >= 0.9  # the three closes really did block ~0.3 s each ...
    # ... but never the loop: with the closes inline the ticker would have seen one
    # ~0.3 s gap per close; off-loop it keeps ticking at ~10 ms.
    assert max(gaps) < 0.15, f"event loop stalled for {max(gaps):.3f}s during cleanup"


def test_cleanup_sweep_survives_a_failing_close(caplog):
    asyncio.run(_run_failing_close(caplog))


async def _run_failing_close(caplog):
    mgr, closed = _bare_manager(n_sessions=2, close_seconds=0.0)

    def boom(sid, *, require_lease=True, reason="", **_):
        raise RuntimeError("backend gone")

    mgr.close_session = boom
    result = await mgr.sweep.cleanup_once()
    assert result == [] and closed == []
    assert any("failed to close idle session" in r.message for r in caplog.records)


def test_memory_relief_and_probe_run_off_loop(monkeypatch):
    asyncio.run(_run_off_loop(monkeypatch))


async def _run_off_loop(monkeypatch):
    mgr, _ = _bare_manager(n_sessions=0, close_seconds=0.0)

    class _Pressured:
        def can_admit(self, snap=None):
            return False

    mgr.memory = _Pressured()
    relief_thread = []
    monkeypatch.setattr(
        memory_plan,
        "relieve_unless_running",  # the sweep's relief
        lambda pool, where, purpose: relief_thread.append(threading.current_thread()),
    )

    class _Gateway:
        pass

    mgr.gateway = _Gateway()
    probe_thread = []

    def alive():
        probe_thread.append(threading.current_thread())
        return True

    mgr.gateway_life.alive = alive
    await mgr.sweep.cleanup_once()
    main = threading.main_thread()
    assert relief_thread and relief_thread[0] is not main
    assert probe_thread and probe_thread[0] is not main


def test_a_full_pools_close_of_an_idle_session_does_not_block_the_event_loop():
    """A create at a full pool closes an idle session with no lease to make room (the pool rule,
    ``memory_plan``), before its own prover starts. That close waits for the backend's exit (the
    prover's kill), so it must run off the event loop: the loop keeps ticking while the idle
    session's backend takes a second to exit, and the create is then admitted."""
    from tests.gateway.test_prover_reaping import _SlowExitGateway, _manager  # noqa: PLC0415

    gw = _SlowExitGateway(delay=0.0)  # every backend's exit takes 1 s
    sm = _manager(gw)
    sm.pool_size = 1

    async def run():
        first = await sm._create_session(["Main"], "HOL")  # idle, no lease
        gaps, stop = [], asyncio.Event()

        async def ticker():
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.02)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        t = asyncio.create_task(ticker())
        second = await sm._create_session(["Main"], "HOL")
        stop.set()
        await t
        return first, second, gaps

    first, second, gaps = asyncio.run(run())
    assert gw.raws[0].exited.is_set()  # the idle session was closed for the create
    assert first.session_id not in sm._lru and second.session_id in sm._lru
    assert max(gaps) < 0.5, max(gaps)


# SRV-34 (PENDING §2 6b; owner 2026-11-16: "Fix it now"): the memory sweep leaves a session
# alone while an operation runs on it. A reset (a document load) starts a new prover, so the
# old pid is gone mid-operation; the sweep used to take that for a dead prover and close the
# session under the in-flight request, which then hung. No Isabelle: /proc and the process table
# are faked.


def test_the_sweep_skips_a_session_in_use_and_still_discards_an_idle_dead_one(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc"))  # no pid exists
    install(monkeypatch, {})
    busy, idle = _session(), _session()
    _stats(busy, "300")
    _stats(idle, "400")
    sm = _manager_with([busy, idle])
    busy._acquire_request()  # pylint: disable=protected-access  # an operation runs (mid-reset)
    try:
        out = sm.memory_policy.sample_sessions_rss(now=1.0)
    finally:
        busy._release_request()  # pylint: disable=protected-access
    assert busy.session_id in sm._lru  # pylint: disable=protected-access
    assert idle.session_id not in sm._lru  # pylint: disable=protected-access
    assert out["dead"] == 1


def test_idle_only_refuses_a_session_that_became_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc"))
    s = _session()
    sm = _manager_with([s])
    s._acquire_request()  # pylint: disable=protected-access  # a request began after the check
    try:
        assert sm.discard_dead(s.session_id, idle_only=True) is False
        assert s.session_id in sm._lru  # pylint: disable=protected-access
        assert sm.discard_dead(s.session_id) is True  # the request path's own discard still works
    finally:
        s._release_request()  # pylint: disable=protected-access


# Batch 3 — server robustness (plan §2 batch 3):
# budget admission (static per-field estimates + reservations), size-aware
# eviction of UNLEASED sessions only, tiered sweep interval, sledgehammer
# refused at critical (never at warning), external pressure from the host/VM.
# No Isabelle: fake cgroup / meminfo files, stub sessions and managers.

# ------------------------------------------------------------ tiered sweep


def test_sweep_interval_tiers():
    sm = SessionManager(cleanup_interval=60.0)
    sm.memory.last_state = "ok"
    assert sm.sweep.interval() == 60.0
    sm.memory.last_state = "warning"
    assert sm.sweep.interval() == Memory.WARNING_SWEEP_INTERVAL_S
    sm.memory.last_state = "critical"
    assert sm.sweep.interval() == Memory.WARNING_SWEEP_INTERVAL_S
    sm2 = SessionManager(cleanup_interval=5.0)
    sm2.memory.last_state = "critical"
    assert sm2.sweep.interval() == 5.0  # never slower than the configured interval


# Kept memory rules whose only tests went with removed mechanisms.
#
# - Shutdown cancels the background sweep: a server stop does not wait for the sweep's loop.
# - A closed session's prover is not read: a memory answer for a discarded session does not wait on
#   a closed backend (``session_memory.read_memory``).
# - A session leased between the relief's choice and its close is kept: ``memory_plan.close_one``
#   checks the lease and the operation again under the pool's lock, where ``acquire`` leases, so a
#   leased session is never closed for memory.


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


# Third fix round, Part B (memory and the safety net; the reviewer's MEM and NET re-audit of the
# second fix round, 2026-11-23). Unit-level fakes only: no server, no Isabelle.
#
# B1's tests (the release ledger's read) went with the ledger (the replacement round, M1), and the
# GC pass's (B2, B4 N3/N4) with the GC pass (the memory round, sub-decision ②); the sweep's tier read
# stays.


class _Tier:
    """A memory monitor whose reading says ``state``; counts its reads and its relief checks."""

    def __init__(self, state: str, order: List[str], cached: str = "ok") -> None:
        self.last_state, self.state, self.order = cached, state, order

    def read(self) -> Any:
        self.order.append("read")
        self.last_state = self.state
        return object()

    def can_admit(self, *_a: Any, **_k: Any) -> bool:
        self.order.append("can_admit")
        return self.state != "critical"

    def status_dict(self) -> dict:
        return {}

    def state_for(self, _snap: Any) -> str:
        return self.state


def _idle_pool(
    monkeypatch: Any,
    order: List[str],
    state: str,
    gc_s: float = 0.0,
    managed: bool = True,
    cached: str = "ok",
) -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = managed
    sm.memory = _Tier(state, order, cached)
    for _ in range(3):
        s = tir._session(sm)  # pylint: disable=protected-access
        s.last_activity = time.time() - 5  # idle 5 s
    sm.memory_policy.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(
        memory_plan,
        "relieve_unless_running",  # the sweep's relief
        lambda *_a, **_k: order.append("relief"),
    )
    sm.gateway = None
    return sm


@pytest.mark.parametrize("managed", [True, False], ids=["on", "off"])
def test_b3_the_sweep_reads_the_tier_whatever_the_flag(monkeypatch, managed):
    """The reviewer's test_mem4_9 / test_net4_2, inverted: with management off the sweep reads
    the tier too (its interval follows it); only the relief depends on management."""
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "warning", managed=managed)
    asyncio.run(sm.sweep.cleanup_once())
    assert order.count("read") == 1 and sm.memory.last_state == "warning", order
    assert sm.sweep.interval() < sm.cleanup_interval or sm.cleanup_interval <= 10
    assert "relief" not in order  # warning: the relief's rule admits; with it off, never


# Fourth fix round, Part B (memory; the reviewer's MEM re-audit of the third fix round,
# 2026-11-23). Unit-level fakes only: no server, no Isabelle. Each test starts from the reviewer's
# scratch test for its finding (``r5audit_MEM/snap2/tests/test_mem5_scratch.py``), inverted.

# ---- B3 (MEM5-2; owner Q3 (a)): the relief waits for the GC pass at most its budget -------------


# ---- B6 (MEM5-7): the named survivors and records --------------------------------------------------


def test_b6_r3c_a_tier_read_that_raises_does_not_stop_the_sweep(monkeypatch):
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", cached="critical")

    def broken() -> Any:
        order.append("read")
        raise OSError("cgroup file gone")

    sm.memory.read = broken  # type: ignore[method-assign]
    asyncio.run(sm.sweep.cleanup_once())
    assert order[0] == "read" and order[-1] == "relief", order  # the relief still runs


# Fifth fix round, Part B: the sweep's tier read (R3c); its GC test (MEM6-2) went with the GC pass.
# Unit-level fakes only: no server, no Isabelle. (Its release-ledger tests went with the ledger in
# the replacement round, M1.)

# ---- B3 (MEM6-4): value tests of the new rule; R3c with another type than OSError ----------------


def test_b3_r3c_a_tier_read_that_raises_any_error_does_not_stop_the_sweep(monkeypatch):
    """MEM6-4: the fourth round's test raised OSError only (mutant R3c narrowed to it survived)."""
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", cached="critical")

    def broken() -> Any:
        order.append("read")
        raise RuntimeError("the monitor's file parser broke")

    sm.memory.read = broken  # type: ignore[method-assign]
    asyncio.run(sm.sweep.cleanup_once())
    assert order[0] == "read" and order[-1] == "relief", order  # the relief still runs
