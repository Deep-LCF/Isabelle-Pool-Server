"""Round 3 fix-round review IR-43 (reviewer L's ``l3``): a fill step parked for a sledgehammer
slot holds the session's ``in_use`` claim (V10, IR-31), and the sweep's dead-prover check
skipped every ``in_use`` session, so a prover that died while its step was parked stayed in
the pool and its job ran on until ``max_total_s``. The real ``start_op``, slot counter and
sweep; only the /proc scan is stubbed (the prover's pid is gone)."""

from __future__ import annotations

import functools

import asyncio
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, List

import pytest

from server.app.memory import memory_policy
from server.app.smallstep import session_ops
from server.app.automation.sledgehammer_slots import SledgehammerSlots
from server.app.memory.prover_records import ProverEndState
from server.app.sessions.session_manager import SessionManager
from tests.prover_fakes import prover_of


class _Sess:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
    def __init__(self) -> None:
        self.session_id, self.ml_pid, self.n = "s1", 4242, 0
        self.waiting_for_slot = False  # an operation parked for a slot sets it (session_ops)
        self._l = threading.Lock()
        self.prover_end_state = ProverEndState()  # the prover's end state, as a session keeps it

    @property
    def in_use(self) -> bool:
        with self._l:
            return self.n > 0

    def _acquire_request(self) -> None:
        with self._l:
            self.n += 1

    def _release_request(self) -> None:
        with self._l:
            self.n -= 1

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass

    def prover_alive(self) -> bool:
        return False

    def prover_running(self) -> bool:
        return False

    def close(self) -> None:
        pass

    def set_rss(self, *_a: Any) -> None:
        pass


def _manager(sess: _Sess) -> Any:
    """The pool holding the one session; the end of its fill job is recorded in ``cancelled``."""
    mgr = SessionManager()
    mgr._lru = OrderedDict({sess.session_id: sess})  # pylint: disable=protected-access
    mgr.cancelled: List[str] = []
    mgr.fill.cancel_job_nowait = mgr.cancelled.append
    mgr.fill.forget_job = lambda sid: None
    return mgr


@pytest.fixture(autouse=True)
def _no_prover(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_policy, "rss_tree", lambda pids: {})  # the pid is gone


def test_a_dead_prover_under_a_parked_step_is_discarded() -> None:
    async def go() -> None:
        sess = _Sess()
        mgr = _manager(sess)
        critical = SimpleNamespace(memory_management_enabled=True,
                                   memory=SimpleNamespace(read=lambda: None,
                                                          state_for=lambda _s: "critical"))
        slots = SledgehammerSlots(critical, max_slots=2)  # critical: the step parks

        async def take_slot() -> None:
            await slots.acquire(parkable=True, deadline=time.time() + 1.0)

        step = asyncio.ensure_future(session_ops.start_op(sess, lambda: None, 5.0, take_slot))
        await asyncio.sleep(0.2)
        assert sess.in_use  # the claim stays (IR-31)
        assert mgr.memory_policy.sample_sessions_rss()["dead"] == 1
        assert "s1" not in mgr._lru and mgr.cancelled == ["s1"]  # pylint: disable=protected-access
        assert session_ops.mid_operation(sess) is False
        step.cancel()  # what cancelling the job does to its parked step
        with pytest.raises(asyncio.CancelledError):
            await step
        assert not sess.in_use and not sess.waiting_for_slot
        assert not session_ops.op_lock(sess).locked()

    asyncio.run(go())


def test_a_running_operation_is_still_left_to_its_request() -> None:
    sess = _Sess()
    sess._acquire_request()  # pylint: disable=protected-access  (an operation runs: SRV-34)
    mgr = _manager(sess)
    assert session_ops.mid_operation(sess) is True
    assert mgr.memory_policy.sample_sessions_rss()["dead"] == 0 and "s1" in mgr._lru  # pylint: disable=protected-access
