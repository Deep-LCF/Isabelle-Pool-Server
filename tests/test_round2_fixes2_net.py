"""Second fix round, Part F (the safety net; the reviewer's NET re-audit, 2026-11-23).

F1 (NET3-2): release and close wait for the server's own GC on the session (bounded by the GC's
own bound) instead of answering 409; the GC settles by reading the next memory probe, which
Isabelle2026 runs after the GC (the protocol loop runs one command at a time), not by a sleep.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from server.app.api.v1.routes import sessions as session_routes
from server.app.services import memory_gc
from server.app.services.session_manager import SessionManager
from tests import test_isolation_round as tir


def _gc_takes(monkeypatch: Any, sess: Any, seconds: float, log: List[str]) -> None:
    """The fake prover's GC takes ``seconds`` (the protocol command, then the prover's work)."""
    def full_gc(_self: Any) -> None:
        time.sleep(seconds)
        log.append("full_gc")
    monkeypatch.setattr(type(sess.backend.raw), "full_gc", full_gc, raising=False)


def _manager() -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = False
    return sm, tir._session(sm)  # pylint: disable=protected-access


# ---- F1 (NET3-2) ---------------------------------------------------------------------------


def test_f1_release_and_close_wait_for_the_servers_gc(monkeypatch):
    """The reviewer's test_net3_2, inverted: both calls succeed once the GC has ended."""
    log: List[str] = []

    async def go() -> List[str]:
        sm, sess = _manager()
        _gc_takes(monkeypatch, sess, 0.4, log)
        _s, _reused, lease = await sm.acquire_session(theories=["Main"], field="HOL")
        gc = asyncio.create_task(memory_gc.gc_session(sess))
        await asyncio.sleep(0.1)  # the GC holds the session: the client releases, then closes
        out = [str((await session_routes.release_session(str(sess.session_id), sm, lease))["success"])]
        assert log == ["full_gc"]  # the release waited for the GC
        _s2, _r2, lease2 = await sm.acquire_session(theories=["Main"], field="HOL")
        gc2 = asyncio.create_task(memory_gc.gc_session(sess))
        await asyncio.sleep(0.1)
        out.append(str((await session_routes.close_session(
            str(sess.session_id), x_lease_id=lease2, x_admin_token=None, session_manager=sm))["success"]))
        await asyncio.gather(gc, gc2)
        return out

    assert asyncio.run(go()) == ["True", "True"]


def test_f1_no_gc_starts_while_a_release_waits(monkeypatch):
    """A release or close that waits holds the GC off: no second GC takes the session first."""
    log: List[str] = []

    async def go() -> Any:
        sm, sess = _manager()
        _gc_takes(monkeypatch, sess, 0.0, log)
        async with memory_gc.held_off(sess):
            return await memory_gc.gc_session(sess)

    assert asyncio.run(go()) is None and log == []


class _Raw:
    def __init__(self, order: List[str]) -> None:
        self.order = order

    def full_gc(self) -> None:
        self.order.append("full_gc")


class _S:
    """A 3 GB heap: the old settle slept about 3 s; the probe after the GC is the settle now."""

    def __init__(self, order: List[str]) -> None:
        self.session_id, self.status, self.in_use = "big", "active", False
        self.last_activity = time.time() - 120
        self.heap_mb, self.order = 3072.0, order
        self.backend = type("B", (), {"raw": _Raw(order)})()

    def _call_backend(self, fn: Any, timeout: float = 0.0) -> Any:
        return fn()

    def maybe_probe_mem(self, min_interval: float = 0.0) -> bool:
        self.order.append("probe")
        if "full_gc" in self.order:
            self.heap_mb = 1024.0
        return True


def test_f1_the_gc_settles_by_the_next_probe_not_a_sleep():
    order: List[str] = []
    s = _S(order)
    t0 = time.time()
    facts = asyncio.run(memory_gc.gc_session(s))
    assert facts is not None and facts["freed_mb"] == 2048.0
    assert order == ["probe", "full_gc", "probe"]
    assert time.time() - t0 < 1.0  # no sleep of about 1 s per GB of heap


def test_f1_the_wait_is_bounded_by_the_gcs_own_bound():
    from server.app.core.config import Repl, Timeouts  # noqa: PLC0415
    probe = Repl.MEM_TIMEOUT_S + Timeouts.BACKEND_GRACE_S
    assert memory_gc.gc_bound_s() == memory_gc.CALL_S + 2 * probe


# ---- F2 (NET3-3) ---------------------------------------------------------------------------


class _Critical:
    last_state = "critical"

    def can_admit(self) -> bool:
        return False

    def status_dict(self) -> dict:
        return {}


def _six_idle(monkeypatch: Any, order: List[str], gc_s: float) -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = True
    sm.memory = _Critical()
    for _ in range(6):
        s = tir._session(sm)  # pylint: disable=protected-access
        s.last_activity = time.time() - 5  # idle 5 s: due at warning and above
        _gc_takes(monkeypatch, s, gc_s, order)
    sm.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    sm._relieve_memory_pressure = lambda *_a, **_k: order.append("relief")  # type: ignore
    sm.gateway = None
    return sm


def test_f2_the_relief_runs_before_the_gc_pass(monkeypatch):
    """The reviewer's test_net3_3, inverted: the relief does not wait for six GCs."""
    order: List[str] = []
    sm = _six_idle(monkeypatch, order, 0.0)
    asyncio.run(sm.cleanup_once())
    assert order[0] == "relief" and order.count("full_gc") == 6  # the sweep calls the GC pass


def test_f2_the_gc_pass_keeps_a_time_bound_per_sweep(monkeypatch):
    """Half the sweep interval: at 1 s, GCs of 0.25 s stop after about two; the rest wait for
    the next sweep (the largest heap first, as before)."""
    order: List[str] = []
    sm = _six_idle(monkeypatch, order, 0.25)
    sm.sweep_interval = lambda: 1.0  # type: ignore[method-assign]
    t0 = time.time()
    asyncio.run(sm.cleanup_once())
    assert 1 <= order.count("full_gc") <= 3 and time.time() - t0 < 1.2
    assert memory_gc.pass_budget_s(10.0) == 5.0


# ---- F3 (NET3-1) ---------------------------------------------------------------------------


def test_f3_a_session_that_owes_a_reset_is_not_collected(monkeypatch):
    """The reviewer's test_net3_1, inverted: the GC never runs a new lease's owed reset."""
    from server.app.services import clean_start  # noqa: PLC0415
    log: List[str] = []

    async def go() -> Any:
        sm, sess = _manager()
        _gc_takes(monkeypatch, sess, 0.0, log)
        sess.command_history.append({"type": "step"})  # used by an earlier holder
        await sm.acquire_session(theories=["Main"], field="HOL")
        assert clean_start.owed(sess)
        before = sess.backend.resets
        sess.last_activity = time.time() - 120  # idle: due at ok
        due = memory_gc.candidates([sess], "ok")
        return sess, before, due, await memory_gc.gc_session(sess)

    sess, before, due, facts = asyncio.run(go())
    assert due == [] and facts is None and log == []
    assert sess.backend.resets == before and clean_start.owed(sess)  # the holder's first call resets
