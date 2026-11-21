"""Round 2 fixes F1 (decision 8's safety net, L1): a full GC in sessions with no operation, by
the PIDE protocol command ``ML_Heap.full_gc``; once per idle period; at warning and above in
every such session, the largest heap first; never while an operation holds the session."""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from server.app.services import safety_net, session_ops

try:
    from server.app.services import memory_gc
except ImportError:  # before F1: each test fails on its own assertion
    memory_gc = None  # type: ignore[assignment]


class _Raw:
    def __init__(self, log: List[str], name: str) -> None:
        self.log, self.name = log, name

    def full_gc(self) -> None:
        self.log.append(self.name)


class _S:
    """A session with no operation: a heap that the GC halves."""

    def __init__(self, name: str, heap_mb: float, idle_s: float, log: List[str]) -> None:
        self.session_id, self.status, self.in_use = name, "active", False
        self.last_activity = time.time() - idle_s
        self.heap_mb, self._after = heap_mb, heap_mb / 2
        self.backend = type("B", (), {"raw": _Raw(log, name)})()

    def _call_backend(self, fn: Any, timeout: float = 0.0) -> Any:
        out = fn()
        self.heap_mb = self._after
        return out

    def maybe_probe_mem(self, min_interval: float = 0.0) -> bool:
        return True


class _Mgr:
    def __init__(self, tier: str, *sessions: Any) -> None:
        import threading  # noqa: PLC0415
        self.memory = type("M", (), {"last_state": tier})()
        self._lock = threading.Lock()
        self._lru = {s.session_id: s for s in sessions}


def _sweep(mgr: Any, monkeypatch: Any) -> int:
    monkeypatch.setattr(memory_gc, "SETTLE_MIN_S", 0.0)
    monkeypatch.setattr(memory_gc, "SETTLE_S_PER_GB", 0.0)
    return asyncio.run(memory_gc.sweep(mgr))


def test_f1_an_idle_session_gets_one_gc_per_idle_period(monkeypatch):
    log: List[str] = []
    s = _S("a", 2048, idle_s=120, log=log)
    mgr = _Mgr("ok", s)
    assert _sweep(mgr, monkeypatch) == 1 and log == ["a"]
    assert s.gc_freed_mb == 1024.0 and s.last_gc_at >= s.last_activity
    assert _sweep(mgr, monkeypatch) == 0 and log == ["a"]  # the same idle period: once
    s.last_activity = time.time() + 1  # new work, then idle again
    s.heap_mb, s._after = 2048, 1024
    monkeypatch.setattr(time, "time", lambda: s.last_activity + 61)
    assert _sweep(mgr, monkeypatch) == 1 and log == ["a", "a"]


def test_f1_a_session_used_recently_waits_at_ok(monkeypatch):
    log: List[str] = []
    mgr = _Mgr("ok", _S("a", 2048, idle_s=10, log=log))
    assert _sweep(mgr, monkeypatch) == 0 and log == []


def test_f1_at_warning_every_session_with_no_operation_largest_first(monkeypatch):
    log: List[str] = []
    mgr = _Mgr("warning", _S("small", 500, 5, log), _S("big", 3000, 5, log),
               _S("mid", 1200, 5, log))
    assert _sweep(mgr, monkeypatch) == 3
    assert log == ["big", "mid", "small"]


def test_f1_never_while_an_operation_holds_the_session(monkeypatch):
    log: List[str] = []
    s = _S("a", 2048, idle_s=120, log=log)
    mgr = _Mgr("ok", s)
    monkeypatch.setattr(memory_gc, "LOCK_WAIT_S", 0.05)

    async def run() -> int:
        lock = session_ops.op_lock(s)
        await lock.acquire()  # an operation holds the session
        try:
            return await memory_gc.sweep(mgr)
        finally:
            lock.release()

    monkeypatch.setattr(memory_gc, "SETTLE_MIN_S", 0.0)
    assert asyncio.run(run()) == 0 and log == []
    s.in_use = True
    assert _sweep(mgr, monkeypatch) == 0 and log == []  # in use: not a candidate


def test_f1_the_gc_is_recorded_in_the_safety_nets_facts(monkeypatch):
    log: List[str] = []
    s = _S("rec", 4096, idle_s=120, log=log)
    _sweep(_Mgr("ok", s), monkeypatch)
    gcs = [a for a in safety_net.snapshot()["actions"] if a["kind"] == "gc" and a.get("session_id") == "rec"]
    assert gcs and gcs[0]["freed_mb"] == 2048.0 and gcs[0]["heap_before_mb"] == 4096, gcs


def test_f1_a_sessions_row_shows_its_last_gc():
    from server.app.api.v1.routes.memory import _SESSION_FIELDS  # noqa: PLC0415
    assert "last_gc_at" in _SESSION_FIELDS and "gc_freed_mb" in _SESSION_FIELDS
