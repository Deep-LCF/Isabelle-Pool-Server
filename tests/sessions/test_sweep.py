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

from server.app.core import procfs
from server.app.fill.fill_sorries import FillJobs
from server.app.gateway.backend_reaper import BackendReaper
from server.app.memory import memory_plan
from server.app.sessions.session_manager import SessionManager
from server.app.smallstep.session import SessionStatus

from tests.psutil_fake import install
from tests.test_session_memory import _manager_with, _session, _stats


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
    monkeypatch.setattr(memory_plan, "relieve_unless_running",  # the sweep's relief
                        lambda pool, where, purpose: relief_thread.append(threading.current_thread()))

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

def test_the_sweep_skips_a_session_in_use_and_still_discards_an_idle_dead_one(tmp_path, monkeypatch):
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
