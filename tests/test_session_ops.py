"""SRV-26: one operation per session at a time (``server/app/smallstep/session_ops.py``).

No Isabelle: operations are plain functions that sleep and record when they ran. The route
check uses the memory-API harness (a canned session behind the real app).
"""
from __future__ import annotations

import ast
import asyncio
import threading
import time
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from server.app.errors import SessionBusyError
from server.app.smallstep import session_ops

from tests.test_memory_api import LEASE, SID, _Manager, _session  # noqa: F401  (harness + fixture)
from tests.test_memory_api import api  # noqa: F401  pylint: disable=unused-import

ROUTES = Path(__file__).resolve().parents[1] / "server/app/api/v1/routes"


class _Counted:
    """Just the request count a session has."""

    def __init__(self) -> None:
        self.n = 0
        self.seen: List[int] = []
        self._l = threading.Lock()
        self.fill_job_active = False  # no fill job on it (session_ops.busy_text)

    def _acquire_request(self) -> None:
        with self._l:
            self.n += 1

    def _release_request(self) -> None:
        with self._l:
            self.n -= 1

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass


def _op(log: List[Tuple[str, str, float]], name: str, secs: float, s: Any = None):
    def fn() -> str:
        log.append((name, "start", time.monotonic()))
        if s is not None:
            s.seen.append(s.n)
        time.sleep(secs)
        log.append((name, "end", time.monotonic()))
        return name
    return fn


def test_two_operations_on_one_session_run_one_after_the_other():
    s, log = _Counted(), []

    async def go():
        return await asyncio.gather(
            session_ops.run_op(s, _op(log, "a", 0.2), wait_s=5),
            session_ops.run_op(s, _op(log, "b", 0.0), wait_s=5))

    assert asyncio.run(go()) == ["a", "b"]
    events = [(n, e) for n, e, _ in log]
    assert events == [("a", "start"), ("a", "end"), ("b", "start"), ("b", "end")]


def test_two_sessions_do_not_wait_for_each_other():
    s1, s2, log = _Counted(), _Counted(), []

    async def go():
        await asyncio.gather(session_ops.run_op(s1, _op(log, "a", 0.3), wait_s=5),
                             session_ops.run_op(s2, _op(log, "b", 0.0), wait_s=5))

    asyncio.run(go())
    order = [n for n, e, _ in log if e == "end"]
    assert order == ["b", "a"]


def test_an_expired_wait_is_busy_and_runs_nothing():
    s, log = _Counted(), []

    async def go():
        first = asyncio.ensure_future(session_ops.run_op(s, _op(log, "a", 0.4), wait_s=5))
        await asyncio.sleep(0.05)
        with pytest.raises(SessionBusyError):
            await session_ops.run_op(s, _op(log, "b", 0.0), wait_s=0.1)
        await first

    asyncio.run(go())
    assert [n for n, _, _ in log] == ["a", "a"]


def test_the_session_counts_as_in_use_while_held_and_not_after():
    s, log = _Counted(), []
    asyncio.run(session_ops.run_op(s, _op(log, "a", 0.0, s), wait_s=5))
    assert s.seen == [1] and s.n == 0
    assert not session_ops.busy(s)


def test_a_cancelled_request_keeps_the_lock_until_its_thread_ends():
    s, log = _Counted(), []

    async def go():
        task = asyncio.ensure_future(session_ops.run_op(s, _op(log, "a", 0.3), wait_s=5))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0.05)
        held_while_running = session_ops.busy(s) and s.n == 1
        await asyncio.sleep(0.4)
        return held_while_running

    assert asyncio.run(go()) is True
    assert not session_ops.busy(s) and s.n == 0 and log[-1][:2] == ("a", "end")


def test_a_failing_operation_releases_the_lock():
    s = _Counted()

    def boom() -> None:
        raise RuntimeError("x")

    async def go():
        with pytest.raises(RuntimeError):
            await session_ops.run_op(s, boom, wait_s=5)
        return session_ops.busy(s), s.n

    assert asyncio.run(go()) == (False, 0)


def test_a_route_answers_409_session_busy_while_another_operation_holds_the_session(
        api, monkeypatch):  # noqa: F811
    sess = _session()
    ran: List[str] = []
    sess.execute_command = lambda *a, **k: ran.append("ran")  # type: ignore[method-assign]
    from server.app.api.v1.routes import execution  # pylint: disable=import-outside-toplevel
    monkeypatch.setattr(execution, "op_wait_s", lambda *a, **k: 0.05)
    lock = session_ops.op_lock(sess)
    lock._locked = True  # held by "another operation"; no loop is involved in holding it
    try:
        r = api(_Manager(sess)).post(f"/api/v1/sessions/{SID}/commands",
                                     json={"command": "by simp"}, headers=LEASE)
    finally:
        lock._locked = False
    assert r.status_code == 409, r.text
    assert r.json()["error"] == "session_busy" and r.headers.get("Retry-After") == "5"
    assert ran == []


def _calls_with_session(tree: ast.AST) -> List[Tuple[int, str]]:
    """``asyncio.to_thread`` / ``run_in_executor`` calls whose arguments use the name
    ``session`` (a session method or the session itself)."""
    out = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("to_thread", "run_in_executor")):
            names = {n.id for a in node.args for n in ast.walk(a) if isinstance(n, ast.Name)}
            if "session" in names:
                first = node.args[0]
                label = first.id if isinstance(first, ast.Name) else ast.unparse(first)[:40]
                out.append((node.lineno, label))
    return out


ALLOWED = {("execution.py", "discard_state_unknown"),  # a close path, not an operation
           ("sessions.py", "discard_state_unknown"),  # release of a poisoned session (IR-29)
           # Poly/ML's out-of-store lines: a list read in the JVM off the worker, bounded as the
           # phase read; no prover operation, and it must work after the prover died (F2)
           ("execution.py", "prover_records.read_store")}
# The fill job discards a poisoned session itself (SRV-28): a close path too.
FILL_CLOSE_PATHS = {"backend_waits.discard_if_poisoned", "discard_if_poisoned"}


def test_no_session_route_reaches_the_backend_without_the_lock():
    bad = []
    for path in sorted(ROUTES.rglob("*.py")):
        for line, label in _calls_with_session(ast.parse(path.read_text(encoding="utf-8"))):
            if (path.name, label) not in ALLOWED:
                bad.append(f"{path.name}:{line} {label}")
    assert not bad, "use session_ops.run_op: " + ", ".join(bad)


def test_the_fill_job_reaches_the_session_only_through_the_lock():
    fill = ROUTES.parents[2] / "fill"
    bad = []
    for name in ("fill_sorries.py", "fill_stages.py"):
        tree = ast.parse((fill / name).read_text(encoding="utf-8"))
        bad += [f"{name}:{line} {label}" for line, label in _calls_with_session(tree)
                if label not in FILL_CLOSE_PATHS]
    assert not bad, "use session_ops.start_op / run_op: " + ", ".join(bad)
