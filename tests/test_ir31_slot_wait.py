"""IR-31 and two nits of the round 3 review (fix round V10).

- IR-31 (a): a fill step parked for a sledgehammer slot held the session's lock while the
  session read as idle; it is ``in_use`` from the lock on now.
- IR-31 (b): the interactive slot wait (now under the session lock) had no bound; it ends at
  the request's wait with 409 and nothing run.
- IR-31 (c): the 409 text names a fill job running on the session (U11's plan).
- Nit: SRV-34's sampler re-reads the pid at check time (a reset inside the /proc scan).
- Nit: a fill step whose slot was taken but whose operation never started releases the slot.
"""

from __future__ import annotations

import functools

import asyncio
import threading
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, List

import pytest

from server.app.api.v1 import deps
from server.app.errors import SessionBusyError
from server.app.memory import memory_policy
from server.app.smallstep import session_ops
from server.app.automation.sledgehammer_slots import SledgehammerSlots
from server.app.sessions.session_manager import SessionManager

from tests.test_session_ops import _Counted, _op
from tests.prover_fakes import prover_of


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


def test_ir31_the_interactive_slot_wait_is_bounded() -> None:
    manager = SimpleNamespace(memory_management_enabled=False)
    slots = SledgehammerSlots(manager, max_slots=1)
    slots.running = 1  # every slot taken by another session
    session_manager = SimpleNamespace(slots=slots)

    async def go() -> None:
        async with deps.sledgehammer_slot(session_manager, 0.2) as take:  # type: ignore[arg-type]
            with pytest.raises(SessionBusyError, match="sledgehammer slot"):
                await take()

    asyncio.run(go())
    assert slots.running == 1  # nothing taken, nothing released


def test_srv34_nit_a_pid_that_changed_during_the_scan_is_not_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    class _S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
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


def test_nit_a_slot_taken_for_a_step_that_never_started_is_released(monkeypatch: pytest.MonkeyPatch) -> None:
    from server.app.fill import fill_sorries  # pylint: disable=import-outside-toplevel
    from tests.test_fill_job import _cmd, _JobMgr, _Session  # pylint: disable=import-outside-toplevel

    async def start_op(session: Any, fn: Any, wait_s: float, take_slot: Any = None) -> Any:
        await take_slot()  # the slot is taken ...
        raise RuntimeError("cannot schedule new futures after shutdown")  # ... nothing starts

    monkeypatch.setattr(fill_sorries.session_ops, "start_op", start_op)
    mgr = _JobMgr()

    async def go() -> None:
        job = mgr.fill.start_fill(_Session({}), text="lemma a: A sorry\n",
                             commands=[_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=12)],
                             timeout_s=20, max_total_s=600, provers="")
        await asyncio.wait({job.task}, timeout=5.0)

    asyncio.run(go())
    assert mgr.slots.running == 0  # before: the slot stayed taken
