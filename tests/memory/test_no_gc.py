"""The memory round (design (B), sub-decision ②, owner 2026-11-25: "accept a, remove it"): no GC
lever. The server never asks a prover or the gateway JVM to collect garbage: Poly/ML collects on
its own schedule, Isabelle prunes old document versions (``headless_prune_delay``), and the
gateway JVM keeps only its launch-time uncommit delay. ``docs/MEMORY.md``, "No GC lever"."""

from __future__ import annotations

import functools

import asyncio
import importlib
import inspect
import threading
import time
import uuid
from pathlib import Path
from typing import Any, List

import pytest

from server.app.gateway import repl_backend_gateway
from server.app.smallstep.session import SessionStatus
from tests.fakes.prover import prover_of

ROOT = Path(__file__).resolve().parents[2]


def test_there_is_no_gc_module_and_no_jvm_step():
    with pytest.raises(ImportError):
        importlib.import_module("server.app.services.memory_gc")
    with pytest.raises(ImportError):
        importlib.import_module("server.app.memory.memory_gc")
    assert not (ROOT / "server/repl/src/main/scala/repl/memory/jvm_memory.scala").exists()
    assert "jvm_memory.scala" not in (ROOT / "server/repl/etc/build.props").read_text()


def test_the_backend_offers_no_gc_call():
    """Neither a prover GC (``ML_Heap.full_gc``) nor the JVM's ``System.gc()`` is reachable."""
    stub = repl_backend_gateway.ReplBackend
    assert not hasattr(stub, "full_gc")
    proc = repl_backend_gateway.ReplBackendGatewayProcess
    assert not hasattr(proc, "jvm_memory") and not hasattr(proc, "jvm_release")
    scala = "\n".join(p.read_text() for p in (ROOT / "server/repl/src/main/scala").rglob("*.scala"))
    assert "ML_Heap.full_gc" not in scala and "System.gc()" not in scala


def test_the_launch_time_uncommit_delay_stays():
    opts = repl_backend_gateway.gateway_jvm_options(ROOT / "logs")
    assert any(o.startswith("-J-XX:ZUncommitDelay=") for o in opts)


class _Raw:
    def __init__(self, log: List[str]) -> None:
        self.log = log

    def __getattr__(self, name: str) -> Any:
        def call(*_a: Any, **_k: Any) -> Any:
            self.log.append(name)
            return ""

        return call


class _Idle:
    """An idle, unleased session that has been idle for a long time, with a large heap."""

    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)

    status = SessionStatus.ACTIVE
    leased = False
    lease_id = None
    in_use = False
    field = "HOL"
    ml_pid = None
    background_since = None
    rss_bytes = 3 << 30

    def __init__(self, log: List[str]) -> None:
        self.session_id = uuid.uuid4()
        self.last_activity = time.time() - 600
        self.backend = type("B", (), {"raw": _Raw(log)})()

    def is_idle(self, timeout: float, now: Any = None) -> bool:
        return False

    def _call_backend(self, fn: Any, timeout: Any = None) -> Any:
        return fn()


class _Gateway:
    def __init__(self, log: List[str]) -> None:
        self.log = log

    def is_alive(self) -> bool:
        return True

    def jvm_memory(self) -> Any:
        self.log.append("jvm_memory")
        return {}

    def jvm_release(self) -> Any:
        self.log.append("jvm_release")
        return {}


class _Memory:
    last_state = "warning"
    last_snapshot = None

    def read(self) -> Any:
        return None

    def can_admit(self, snap: Any = None) -> bool:
        return True


def test_the_sweep_sends_no_gc_at_any_tier():
    """At ``warning`` the old sweep sent every idle prover a full GC and asked the JVM for one;
    now it sends nothing."""
    from server.app.gateway.backend_reaper import BackendReaper  # noqa: PLC0415
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415

    log: List[str] = []
    mgr = SessionManager()
    s = _Idle(log)
    mgr._lru = {s.session_id: s}
    mgr.idle_timeout = mgr.max_lease_age = 3600.0
    mgr.cleanup_interval = 60.0
    mgr.memory_management_enabled = True
    mgr.memory = _Memory()
    mgr.gateway = _Gateway(log)
    mgr.reaper.reap_orphan_backends = lambda: []
    asyncio.run(mgr.sweep.cleanup_once())
    assert "full_gc" not in log and "jvm_release" not in log


def test_a_session_row_has_no_gc_fields():
    from server.app.api.v1.routes import memory as memory_route  # noqa: PLC0415

    assert "last_gc_at" not in memory_route._SESSION_FIELDS
    assert "gc_freed_mb" not in memory_route._SESSION_FIELDS
    src = inspect.getsource(importlib.import_module("server.app.api.v1.routes.sessions"))
    assert "held_off" not in src  # a release or a close never waits for a GC
