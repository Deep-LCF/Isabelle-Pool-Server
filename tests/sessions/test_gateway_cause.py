"""A replaced gateway tells each ended session why (``docs/MEMORY.md``, "A prover's death").

The server knows why it judged the gateway dead (``ReplBackendGatewayProcess.is_alive``): the
JVM ran out of memory (its own ``fatal_error`` line: a thread died of an ``OutOfMemoryError``),
it did not answer the liveness probe, it answered the probe false with no fatal error (its
``Event_Timer`` wedged), or its process exited with a code (killed by signal 9 is said as such).
That cause, not "out of memory or unresponsive", goes into every ended session's ``why`` (the
next call's 404 ``session_gone``) and a fill job's 404 record.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

import pytest

from server.app.gateway.repl_backend_gateway import ReplBackendGatewayProcess
from server.app.sessions import gateway_life
from server.app.sessions.session_manager import SessionManager


class _Proc:
    def __init__(self, rc: Optional[int]) -> None:
        self.returncode = rc

    def poll(self) -> Optional[int]:
        return self.returncode


class _Entry:
    def __init__(self, alive: Any, fatal: str = "") -> None:
        self._alive, self._fatal = alive, fatal

    def alive(self) -> bool:
        if isinstance(self._alive, Exception):
            raise self._alive
        if self._alive == "hang":
            time.sleep(1.0)
        return bool(self._alive)

    def fatal_error(self) -> str:
        return self._fatal


def _gateway(rc: Optional[int] = None, alive: Any = True, fatal: str = "") -> Any:
    gw = ReplBackendGatewayProcess.__new__(ReplBackendGatewayProcess)
    gw.process = _Proc(rc)
    gw.death_cause = None
    entry = _Entry(alive, fatal)
    type(gw).entry = property(lambda self: self._test_entry)  # type: ignore[assignment]
    gw._test_entry = entry  # pylint: disable=protected-access
    return gw


@pytest.fixture(autouse=True)
def _restore_entry():
    saved = ReplBackendGatewayProcess.__dict__["entry"]
    yield
    ReplBackendGatewayProcess.entry = saved  # type: ignore[misc]


def test_out_of_memory_names_the_jvms_line():
    gw = _gateway(
        alive=False,
        fatal='thread "Session.manager" died: java.lang.OutOfMemoryError: Java heap space',
    )
    assert gw.is_alive() is False
    assert gw.death_cause == (
        'the gateway JVM ran out of memory (thread "Session.manager" died: '
        "java.lang.OutOfMemoryError: Java heap space)"
    ), gw.death_cause


def test_a_false_probe_with_no_fatal_error_is_the_wedged_timer():
    gw = _gateway(alive=False)
    assert gw.is_alive() is False
    assert "answered its liveness probe false" in gw.death_cause, gw.death_cause


def test_no_answer_to_the_probe(monkeypatch):
    monkeypatch.setattr(ReplBackendGatewayProcess, "PROBE_TIMEOUT", 0.2)
    gw = _gateway(alive="hang")
    assert gw.is_alive() is False
    assert "did not answer its liveness probe" in gw.death_cause, gw.death_cause


@pytest.mark.parametrize(
    "rc, words",
    [
        (3, "the gateway JVM exited with code 3"),
        (-9, "the gateway JVM was killed by signal 9"),  # no sender: the kill rule's count says
        (137, "the gateway JVM exited with code 137 (killed by signal 9)"),
        (-15, "the gateway JVM was killed by signal 15"),
    ],
)
def test_an_exited_jvm_names_its_code(rc, words):
    gw = _gateway(rc=rc)
    assert gw.is_alive() is False
    assert gw.death_cause == words, gw.death_cause


def test_an_alive_gateway_has_no_cause():
    gw = _gateway(alive=True)
    assert gw.is_alive() is True and gw.death_cause is None


class _Dead:
    """A gateway the server judges dead, with the cause it knows."""

    def __init__(self, cause: str) -> None:
        self.death_cause, self.terminated = cause, False
        self.death_memory, self.death_killed = False, False

    def is_alive(self) -> bool:
        return False

    def terminate(self) -> None:
        self.terminated = True


def test_the_cause_reaches_every_ended_sessions_why(monkeypatch):
    from tests.fill import test_fill_isolation as tir  # noqa: PLC0415

    sm = SessionManager()
    s = tir._session(sm)  # pylint: disable=protected-access
    cause = 'the gateway JVM ran out of memory (thread "x" died: java.lang.OutOfMemoryError)'
    sm.gateway = _Dead(cause)
    monkeypatch.setattr(gateway_life, "ReplBackendGatewayProcess", lambda **kw: _Dead("new"))
    sm.gateway_life.ensure()  # pylint: disable=protected-access
    why = str(sm.missing(s.session_id))
    assert f"the server restarted its gateway ({cause})" in why, why
    assert "out of memory or unresponsive" not in why


def test_the_cause_reaches_a_fill_jobs_record():
    from tests.fill import test_fill_routes as tfr  # noqa: PLC0415

    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access

    async def go() -> None:
        sm.fill.start_fill(
            sess,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
        await asyncio.sleep(0.05)
        sm.gateway = None
        sm.gateway_life.recover_locked("the gateway JVM exited with code 3")  # pylint: disable=protected-access
        await asyncio.sleep(0.5)

    asyncio.run(go())
    record = sm.missing(sess.session_id, "lease-1").extra()["fill_job"]
    assert (
        "the server restarted its gateway (the gateway JVM exited with code 3)" in record["error"]
    ), record
    assert record["stopped_by"] == "session_lost", record
