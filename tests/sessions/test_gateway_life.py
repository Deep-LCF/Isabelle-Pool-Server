"""Bug 9 hardening tests: a wedged-but-alive gateway (Event_Timer dead) must
trigger crash recovery, and functional liveness must be cached for health
probes. No Isabelle backend needed — gateways are fakes.
"""

from __future__ import annotations

import io
import threading
from typing import Any, Dict, List

import pytest

from server.app.core.config import Timeouts
from server.app.errors import GatewayUnavailable
from server.app.gateway import repl_backend_gateway as gw_mod
from server.app.gateway.backend_reaper import BackendReaper
from server.app.memory.memory_policy import MemoryPolicy
from server.app.sessions import gateway_life
from server.app.sessions.session_manager import SessionManager


class _FakeGateway:
    def __init__(self, alive):
        self._alive = alive
        self.probe_calls = 0
        self.terminated = False
        self.death_cause, self.death_memory, self.death_killed = None, False, False

    def is_alive(self):
        self.probe_calls += 1
        return self._alive

    def terminate(self):
        self.terminated = True


def _bare_manager(gateway):
    """A SessionManager shell with only what _ensure_gateway touches."""
    mgr = SessionManager()
    mgr.gateway = gateway
    mgr._lru = {}
    mgr.thy_init = object()
    return mgr


def test_wedged_gateway_triggers_recovery(monkeypatch):
    wedged = _FakeGateway(alive=False)
    mgr = _bare_manager(wedged)
    started = []
    monkeypatch.setattr(
        gateway_life,
        "ReplBackendGatewayProcess",
        lambda **kw: started.append(1) or _FakeGateway(True),
    )
    mgr.gateway_life.ensure()
    assert started == [1], "a wedged gateway must be replaced"
    assert wedged.terminated is True
    assert mgr.thy_init is None or mgr.gateway is not wedged
    assert mgr.gateway is not wedged


def test_alive_gateway_not_recovered(monkeypatch):
    healthy = _FakeGateway(alive=True)
    mgr = _bare_manager(healthy)
    monkeypatch.setattr(
        gateway_life,
        "ReplBackendGatewayProcess",
        lambda **kw: pytest.fail("gateway must not be rebuilt"),
    )
    mgr.gateway_life.ensure()
    assert mgr.gateway is healthy
    assert healthy.terminated is False


def test_gateway_alive_probe_cached():
    healthy = _FakeGateway(alive=True)
    mgr = _bare_manager(healthy)
    first = mgr.gateway_life.alive()
    second = mgr.gateway_life.alive()
    assert first is True and second is True
    assert healthy.probe_calls == 1, "second call within the cache window must not re-probe"


# 2026-09-10 incident hardening tests (issue 5, recommendations 1-3):
#
# - Rec 1: the gateway JVM's stdout/stderr are redirected to durable log files
#   and GC logging is injected into the JVM env (unless already configured).
# - Rec 2: every Py4J connection carries a read_timeout, and the liveness probe
#   logs (not swallows) probe exceptions.
# - Rec 3: session backend creation is bounded by Timeouts.SESSION_CREATE and
#   raises GatewayUnavailable (not a 57-minute hang).
#
# No Isabelle backend needed — subprocess/Py4J/gateway are fakes.

# ---------------------------------------------------------------- Rec 1/2: gateway process


class _FakeStream:
    def __init__(self, lines):
        self._lines = list(lines)

    def readline(self):
        return self._lines.pop(0)

    def __iter__(self):
        return iter(self._lines)


class _FakePopen:
    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.stdout = _FakeStream(["37963\n", "jvm says hello\n"])
        self.stdin = io.StringIO()  # the token and settings message (REPL-34)
        self.returncode = None
        self.pid = 999_999_999  # no such process: the gateway group is not protected

    def poll(self):
        return self.returncode


class _FakeJavaGateway:
    def __init__(self, gateway_parameters):
        self.params = gateway_parameters


def test_gateway_process_wires_logging_and_read_timeout(monkeypatch, tmp_path):
    """Rec 1+2: JVM stdout/stderr are wired to a durable log; Py4J gets read_timeout."""
    popen_kwargs = {}

    def fake_popen(*args, **kwargs):
        popen_kwargs.update(kwargs)
        return _FakePopen(*args, **kwargs)

    monkeypatch.setattr(gw_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(gw_mod, "JavaGateway", _FakeJavaGateway)
    monkeypatch.setattr(gw_mod, "_gateway_log_dir", lambda: tmp_path)
    # preexec_fn=os.setsid is POSIX-only; the gateway only ever spawns in the
    # Linux container, so stub it for the Windows dev/test host.
    monkeypatch.setattr(gw_mod.os, "setsid", lambda: None, raising=False)

    proc = gw_mod.ReplBackendGatewayProcess()

    # stderr is a file handle into the log dir, not sys.stderr
    stderr_target = popen_kwargs["stderr"]
    assert getattr(stderr_target, "name", "").endswith("gateway-jvm.log")
    # Py4J read timeout is set from config
    assert proc.gateway.params.read_timeout == gw_mod.Repl.PY4J_READ_TIMEOUT
    # stdout pump copied the post-port line into the durable log
    import time as _t

    for _ in range(50):
        if (tmp_path / "gateway-jvm.log").read_text().count("jvm says hello"):
            break
        _t.sleep(0.02)
    assert "jvm says hello" in (tmp_path / "gateway-jvm.log").read_text()


# ---------------------------------------------------------------- Rec 2: probe logging


class _RaisingGateway:
    def __init__(self):
        self.probe_calls = 0

    def is_alive(self):
        self.probe_calls += 1
        raise ConnectionError("socket went away")

    def terminate(self):
        pass


def test_probe_exception_is_logged_not_swallowed(caplog):
    mgr = _bare_manager(_RaisingGateway())
    with caplog.at_level("WARNING"):
        assert mgr.gateway_life.alive() is False
    assert any("liveness probe raised" in r.message for r in caplog.records)


# ---------------------------------------------------------------- Rec 3: create timeout


def test_backend_creation_wall_timeout(monkeypatch, tmp_path):
    """A wedged gateway must turn into GatewayUnavailable within the budget."""
    import asyncio

    from server.app.gateway import thy_init

    mgr = SessionManager()
    mgr.gateway = object()
    mgr._lru = {}
    monkeypatch.setattr(thy_init, "thys_pool_dir", tmp_path)  # the default theory is written there
    mgr.thy_init = thy_init.ThyInit()
    mgr.memory_management_enabled = False
    mgr.pool_size = 24  # the pool is checked before a prover starts (the replacement round, M3)

    # Shrink the budget so the test doesn't actually wait 600 s.
    monkeypatch.setattr(Timeouts, "SESSION_CREATE", 0.2)

    async def _selective_sleep(fn, *args):
        # Only the backend-creation closure wedges; other to_thread calls
        # (e.g. _ensure_gateway) return immediately.
        if getattr(fn, "__name__", "") == "_create_backend":
            await asyncio.sleep(5)
        return None

    monkeypatch.setattr(asyncio, "to_thread", _selective_sleep)
    with pytest.raises(GatewayUnavailable):
        asyncio.run(mgr._create_session())


# The seventh round, item 10 (MEM8-4): one test per key memory line that every earlier test let
# change (the reviewer's surviving mutants K4, K7, K9, K13, K18, K19, K20, K21; ``MEM.md`` §5).


def test_k18_the_gateway_starts_with_the_uncommit_delay(tmp_path: Any) -> None:
    from server.app.core.config import Memory  # pylint: disable=import-outside-toplevel
    from server.app.gateway.repl_backend_gateway import gateway_jvm_options  # pylint: disable=import-outside-toplevel

    opts = gateway_jvm_options(tmp_path)
    assert f"-J-XX:ZUncommitDelay={max(1, int(Memory.GATEWAY_UNCOMMIT_DELAY_S))}" in opts


def test_the_liveness_answer_is_cached_for_its_window_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The liveness probe's answer is kept ``_ALIVE_PROBE_CACHE_S`` (5 s), then asked again: a
    gateway that died meanwhile is seen dead within the window's length, never cached for good."""
    clock = [100.0]
    monkeypatch.setattr(gateway_life, "time", type("T", (), {"monotonic": lambda: clock[0]}))
    gw = _FakeGateway(alive=True)
    life = _bare_manager(gw).gateway_life
    window = gateway_life.GatewayLife._ALIVE_PROBE_CACHE_S  # pylint: disable=protected-access
    assert life.alive() is True and gw.probe_calls == 1
    gw._alive = False  # pylint: disable=protected-access  # it dies
    clock[0] += window - 0.1
    assert life.alive() is True and gw.probe_calls == 1  # within the window: the cached answer
    clock[0] += 0.2
    assert life.alive() is False and gw.probe_calls == 2  # past it: asked again
