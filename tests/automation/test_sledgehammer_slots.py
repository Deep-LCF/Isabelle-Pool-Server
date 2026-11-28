"""The server-wide Sledgehammer slots (``automation/sledgehammer_slots.py``): a fixed count, the waits
and their deadlines."""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator, List

import pytest

from server.app.api.v1 import deps
from server.app.automation.sledgehammer_results import SH_PROVED
from server.app.automation.sledgehammer_slots import SledgehammerSlots
from server.app.errors import SessionBusyError
from server.app.fill import fill_sorries as fs
from server.app.smallstep import session_ops

from tests.prover_fakes import prover_of


# Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), waits and snapshots:
#
# - IR-52: a lookup that met an outdated snapshot reached the client as 500 on six routes
#   (reviewer L's ``l1``); it is now 409 ``snapshot_outdated`` with ``Retry-After``.

def test_ir55_the_slot_wait_shares_the_requests_deadline() -> None:
    """The lock wait used part of the budget: the slot wait gets only the rest, and its 409
    names the slot shortage, not the session."""
    import asyncio
    import time
    from types import SimpleNamespace

    from server.app.api.v1 import deps
    from server.app.errors import SlotsBusyError
    from server.app.automation.sledgehammer_slots import SledgehammerSlots

    slots = SledgehammerSlots(SimpleNamespace(memory_management_enabled=False), max_slots=1)
    slots.running = 1  # every slot taken elsewhere

    async def go() -> float:
        async with deps.sledgehammer_slot(SimpleNamespace(slots=slots), 0.4) as take:  # type: ignore[arg-type]
            await asyncio.sleep(0.3)  # the lock wait
            t0 = time.time()
            with pytest.raises(SlotsBusyError) as exc:
                await take()
            assert exc.value.error_word == "sledgehammer_slots_busy"
            return time.time() - t0

    assert asyncio.run(go()) < 0.25  # the rest of 0.4 s, not a second 0.4 s


# IR-31 and two nits of the round 3 review (fix round V10).
#
# - IR-31 (a): a fill step parked for a sledgehammer slot held the session's lock while the
#   session read as idle; it is ``in_use`` from the lock on now.
# - IR-31 (b): the interactive slot wait (now under the session lock) had no bound; it ends at
#   the request's wait with 409 and nothing run.
# - IR-31 (c): the 409 text names a fill job running on the session (U11's plan).
# - Nit: SRV-34's sampler re-reads the pid at check time (a reset inside the /proc scan).
# - Nit: a fill step whose slot was taken but whose operation never started releases the slot.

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


# FILL-4 (round 3, U11; IR-12, owner O4): a fill step and the interactive sledgehammer take
# the session's operation lock first, then the sledgehammer slot. Before, both took the slot
# first: a call waiting for its session held a global slot, and at tier warning (one slot) a
# fill step (lock then slot, after S18) and `/sledgehammer` (slot then lock) on one session
# stalled each other until the interactive wait ran out. No Isabelle: fakes only.

class _Slots:
    """A one-slot counter with the SledgehammerSlots surface the callers use."""

    def __init__(self, capacity: int = 1) -> None:
        self.capacity, self.running, self.log = capacity, 0, []  # type: ignore[var-annotated]
        self._cond = asyncio.Condition()

    async def acquire(self, parkable: bool = True, on_wait: Any = None,
                      deadline: Any = None) -> int:
        async with self._cond:
            while self.running >= self.capacity:
                await self._cond.wait()
            self.running += 1
            self.log.append("acquire")
            return 1

    async def release(self) -> None:
        async with self._cond:
            self.running -= 1
            self.log.append("release")
            self._cond.notify_all()


# what session_ops counts on a session: its request count and the hook of an operation's start
# and end (nothing to count or rank here), and no fill job on it
_OPS = dict(_acquire_request=lambda: None, _release_request=lambda: None,
            in_use_changed=lambda: None, fill_job_active=False)


def _session() -> Any:
    s = SimpleNamespace(session_id="s1", **_OPS, sledgehammer_at_command=lambda *a, **k: {
        "subgoals": 1, "results": ["Try this: by simp (1 ms)", "outcome=some", "method=by simp"]})
    s.fill_queries = s  # the session and its fill queries, in one fake
    s.prover = prover_of(s)  # its prover's memory (tests/prover_fakes.py)
    return s


def _mixin(monkeypatch: pytest.MonkeyPatch) -> Any:
    @contextlib.asynccontextmanager
    async def _no_track(_s: Any) -> AsyncIterator[None]:
        yield

    # the registry over a pool whose ATP attribution tracks nothing
    m = fs.FillJobs(SimpleNamespace(atp=SimpleNamespace(track_sledgehammer=_no_track)))
    monkeypatch.setattr(fs, "run_with_memory_hooks", lambda fn, s, mgr: (fn(), None))
    return m


def _job() -> Any:
    return fs.FillJob(session_id="s1", text='lemma a: "True"\n  sorry\n', timeout_s=1,
                      max_total_s=600.0, provers="", targets=[])


def _target() -> Any:
    return fs.SorryTarget(index=1, host_index=0, line=2, node_line=2, col=3, end_col=8,
                          host_kind="lemma")


def test_a_step_waiting_for_its_sessions_lock_holds_no_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    m, sess, slots = _mixin(monkeypatch), _session(), None

    async def go() -> Any:
        nonlocal slots
        slots = _Slots()
        lock = session_ops.op_lock(sess)
        await lock.acquire()  # another operation holds the session
        task = asyncio.ensure_future(m._run_step(_job(), _target(), 1, sess, slots))  # pylint: disable=protected-access
        await asyncio.sleep(0.2)
        waiting_without_slot = slots.running == 0 and not slots.log
        lock.release()
        return waiting_without_slot, await task

    held_none, step = asyncio.run(go())
    assert held_none
    assert step.outcome == SH_PROVED and slots.log == ["acquire", "release"]  # type: ignore[union-attr]


def test_a_busy_session_skips_only_that_step(monkeypatch: pytest.MonkeyPatch) -> None:
    m, sess = _mixin(monkeypatch), _session()
    monkeypatch.setattr(fs, "http_wait_at_s", lambda t: 0.05)

    async def go() -> Any:
        slots = _Slots()
        await session_ops.op_lock(sess).acquire()  # held for the whole step
        step = await m._run_step(_job(), _target(), 1, sess, slots)  # pylint: disable=protected-access
        return step, slots

    step, slots = asyncio.run(go())
    assert step.outcome == fs.OUTCOME_SKIPPED and "session busy" in (step.reason or "")
    assert slots.log == []


def test_the_route_and_a_fill_step_on_one_session_do_not_stall() -> None:
    """Both take the lock, then the one slot: they run one after the other."""
    sess = SimpleNamespace(session_id="s1", **_OPS)
    order: List[str] = []

    def work(name: str) -> Any:
        def fn() -> str:
            order.append(name)
            time.sleep(0.1)
            return name
        return fn

    async def go() -> float:
        slots = _Slots(capacity=1)

        async def one(name: str) -> None:
            try:
                await session_ops.run_op(sess, work(name), 5.0, slots.acquire)
            finally:
                await slots.release()

        t0 = time.monotonic()
        await asyncio.wait_for(asyncio.gather(one("fill"), one("interactive")), timeout=3.0)
        return time.monotonic() - t0

    assert asyncio.run(go()) < 2.0 and sorted(order) == ["fill", "interactive"]


def test_a_failed_slot_releases_the_lock_and_runs_nothing() -> None:
    sess, ran = SimpleNamespace(session_id="s1", **_OPS), []

    async def refuse() -> None:
        raise RuntimeError("memory critical")

    async def go() -> bool:
        with pytest.raises(RuntimeError):
            await session_ops.run_op(sess, lambda: ran.append(1), 5.0, refuse)
        return session_ops.busy(sess)

    assert asyncio.run(go()) is False and ran == []


def test_the_route_slot_is_taken_only_when_asked_and_released_once() -> None:
    slots = _Slots()
    manager = SimpleNamespace(slots=slots)

    async def go() -> None:
        async with deps.sledgehammer_slot(manager) as take:  # never taken: nothing released
            assert slots.log == []
        async with deps.sledgehammer_slot(manager) as take:
            await take()
            assert slots.running == 1

    asyncio.run(go())
    assert slots.log == ["acquire", "release"] and slots.running == 0
