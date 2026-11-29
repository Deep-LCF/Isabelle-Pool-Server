"""SRV-26: one operation per session at a time (``server/app/smallstep/session_ops.py``).

No Isabelle: operations are plain functions that sleep and record when they ran. The route
check uses the memory-API harness (a canned session behind the real app).
"""

from __future__ import annotations

import ast
import asyncio
import concurrent.futures
import functools
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from server.app.errors import SessionBusyError, SessionError, SessionNotFound
from server.app.memory import memory_policy
from server.app.sessions.session_manager import SessionManager
from server.app.smallstep import session_ops
from server.app.smallstep.session import _Isabelle_Session
from tests.fakes.prover import prover_of
from tests.memory.test_memory_api import LEASE, SID, _Manager, _session, api

ROUTES = Path(__file__).resolve().parents[2] / "server/app/api/v1/routes"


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
            session_ops.run_op(s, _op(log, "b", 0.0), wait_s=5),
        )

    assert asyncio.run(go()) == ["a", "b"]
    events = [(n, e) for n, e, _ in log]
    assert events == [("a", "start"), ("a", "end"), ("b", "start"), ("b", "end")]


def test_two_sessions_do_not_wait_for_each_other():
    s1, s2, log = _Counted(), _Counted(), []

    async def go():
        await asyncio.gather(
            session_ops.run_op(s1, _op(log, "a", 0.3), wait_s=5),
            session_ops.run_op(s2, _op(log, "b", 0.0), wait_s=5),
        )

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
    api,
    monkeypatch,  # noqa: F811
):
    sess = _session()
    ran: List[str] = []
    sess.execute_command = lambda *a, **k: ran.append("ran")  # type: ignore[method-assign]
    from server.app.api.v1.routes import execution  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(execution, "op_wait_s", lambda *a, **k: 0.05)
    lock = session_ops.op_lock(sess)
    lock._locked = True  # held by "another operation"; no loop is involved in holding it
    try:
        r = api(_Manager(sess)).post(
            f"/api/v1/sessions/{SID}/commands", json={"command": "by simp"}, headers=LEASE
        )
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
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("to_thread", "run_in_executor")
        ):
            names = {n.id for a in node.args for n in ast.walk(a) if isinstance(n, ast.Name)}
            if "session" in names:
                first = node.args[0]
                label = first.id if isinstance(first, ast.Name) else ast.unparse(first)[:40]
                out.append((node.lineno, label))
    return out


ALLOWED = {
    ("execution.py", "discard_state_unknown"),  # a close path, not an operation
    ("sessions.py", "discard_state_unknown"),  # release of a poisoned session (IR-29)
    # Poly/ML's out-of-store lines: a list read in the JVM off the worker, bounded as the
    # phase read; no prover operation, and it must work after the prover died (F2)
    ("execution.py", "prover_records.read_store"),
}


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
        bad += [
            f"{name}:{line} {label}"
            for line, label in _calls_with_session(tree)
            if label not in FILL_CLOSE_PATHS
        ]
    assert not bad, "use session_ops.start_op / run_op: " + ", ".join(bad)


# IR-31 and two nits of the round 3 review (fix round V10).
#
# - IR-31 (a): a fill step parked for a sledgehammer slot held the session's lock while the
#   session read as idle; it is ``in_use`` from the lock on now.
# - IR-31 (b): the interactive slot wait (now under the session lock) had no bound; it ends at
#   the request's wait with 409 and nothing run.
# - IR-31 (c): the 409 text names a fill job running on the session (U11's plan).
# - Nit: SRV-34's sampler re-reads the pid at check time (a reset inside the /proc scan).
# - Nit: a fill step whose slot was taken but whose operation never started releases the slot.


def test_ir31_a_session_is_in_use_while_its_operation_waits_for_a_slot() -> None:
    s, log, seen = _Counted(), [], []
    gate = asyncio.Event()

    async def take_slot() -> None:
        seen.append(s.n)  # the claim is held while the slot is awaited
        await gate.wait()

    async def go() -> None:
        task = asyncio.ensure_future(session_ops.run_op(s, _op(log, "a", 0.0), 5, take_slot))
        await asyncio.sleep(0.05)
        assert s.n == 1 and session_ops.busy(s)
        gate.set()
        await task

    asyncio.run(go())
    assert seen == [1] and s.n == 0 and not session_ops.busy(s)


def test_ir31_a_slot_wait_that_fails_releases_the_claim_and_the_lock() -> None:
    s = _Counted()

    async def refuse() -> None:
        raise RuntimeError("refused")

    with pytest.raises(RuntimeError):
        asyncio.run(session_ops.run_op(s, lambda: None, 5, refuse))
    assert s.n == 0 and not session_ops.busy(s)


def test_ir31_the_busy_answer_names_a_running_fill_job() -> None:
    s, log = _Counted(), []
    s.fill_job_active = True  # type: ignore[attr-defined]

    async def go() -> None:
        first = asyncio.ensure_future(session_ops.run_op(s, _op(log, "a", 0.3), wait_s=5))
        await asyncio.sleep(0.05)
        with pytest.raises(SessionBusyError, match="fill_sorries job"):
            await session_ops.run_op(s, _op(log, "b", 0.0), wait_s=0.05)
        await first

    asyncio.run(go())


def test_srv34_nit_a_pid_that_changed_during_the_scan_is_not_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)
        in_use = False
        ml_pid: Any = 111

        def prover_alive(self) -> bool:
            return True

        def prover_running(self) -> bool:
            return True

    sess = _S()

    def scan(pids: Any) -> dict:
        assert pids == {111}
        sess.prover.ml_pid = 222  # a reset swaps the prover while /proc is scanned
        return {}  # 111 is gone

    mgr = SessionManager()  # the pool the death scan runs on
    mgr._lru = OrderedDict({"s": sess})  # pylint: disable=protected-access
    discarded: List[str] = []
    mgr.discard_dead = lambda sid, idle_only=False: discarded.append(sid) or True  # type: ignore[assignment]
    monkeypatch.setattr(memory_policy, "rss_tree", scan)
    mgr.memory_policy.sample_sessions_rss()
    assert discarded == []


def test_nit_a_slot_taken_for_a_step_that_never_started_is_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from server.app.fill import fill_sorries  # pylint: disable=import-outside-toplevel
    from tests.fill.test_fill_job import _cmd, _JobMgr, _Session  # pylint: disable=import-outside-toplevel

    async def start_op(session: Any, fn: Any, wait_s: float, take_slot: Any = None) -> Any:
        await take_slot()  # the slot is taken ...
        raise RuntimeError("cannot schedule new futures after shutdown")  # ... nothing starts

    monkeypatch.setattr(fill_sorries.session_ops, "start_op", start_op)
    mgr = _JobMgr()

    async def go() -> None:
        job = mgr.fill.start_fill(
            _Session({}),
            text="lemma a: A sorry\n",
            commands=[_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=12)],
            timeout_s=20,
            max_total_s=600,
            provers="",
        )
        await asyncio.wait({job.task}, timeout=5.0)

    asyncio.run(go())
    assert mgr.slots.running == 0  # before: the slot stayed taken


# Tests for the Phase 2/3 audit fixes (server code audit, internal working notes).
#
# Covers the pieces testable without a running Isabelle backend:
# - A3: base SessionError handler preserves the error detail (HTTP 500 + message)
# - A6: MemoryMonitor subtracts reclaimable inactive_file page cache
# - A7: a concurrently-closed backend surfaces as SessionNotFound (404), not a 500
# - A8: empty verify_chunk chunks are rejected at the schema (422)
# - B2: MCP pool keys connection state by the session object, weakly

# ------------------------------------------------- A7: concurrent close -> 404


class _ClosedBackendStub:
    """Mimics ThreadedBackend after close(): every submit is rejected."""

    def submit(self, fn):
        fut: concurrent.futures.Future = concurrent.futures.Future()
        fut.set_exception(RuntimeError("Backend test is shutting down"))
        return fut


def _make_session(backend) -> _Isabelle_Session:
    return _Isabelle_Session(
        session_id=uuid.uuid4(),
        session_theories=[],
        session_field="HOL",
        backend=backend,
    )


def test_call_backend_translates_concurrent_close_to_session_not_found():
    session = _make_session(_ClosedBackendStub())
    with pytest.raises(SessionNotFound):
        session._call_backend(lambda: None, timeout=1)


def test_execute_command_propagates_session_not_found():
    session = _make_session(_ClosedBackendStub())
    with pytest.raises(SessionNotFound):
        session.execute_command("lemma x: True", timeout=1)
