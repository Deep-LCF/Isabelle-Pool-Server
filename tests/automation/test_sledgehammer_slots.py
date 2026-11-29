"""The server-wide Sledgehammer slots (``automation/sledgehammer_slots.py``): a fixed count, the waits
and their deadlines."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import inspect
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator, List

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1 import deps
from server.app.api.v1.deps import get_session_manager
from server.app.automation import sledgehammer_slots as ss
from server.app.automation.sledgehammer_results import SH_PROVED
from server.app.automation.sledgehammer_slots import SledgehammerSlots
from server.app.errors import MemoryPressure, SessionBusyError
from server.app.fill import fill_sorries as fs
from server.app.main import app
from server.app.memory import memory_monitor as mm
from server.app.smallstep import session_ops

from tests.fakes.hosts import FakePool
from tests.fakes.prover import prover_of
from tests.sessions.test_sweep import _idle_pool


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

    slots = SledgehammerSlots(FakePool(memory_management_enabled=False), max_slots=1)
    slots.running = 1  # every slot taken elsewhere

    async def go() -> float:
        async with deps.sledgehammer_slot(FakePool(slots=slots), 0.4) as take:  # type: ignore[arg-type]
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

    async def acquire(
        self, parkable: bool = True, on_wait: Any = None, deadline: Any = None
    ) -> int:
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
_OPS = dict(
    _acquire_request=lambda: None,
    _release_request=lambda: None,
    in_use_changed=lambda: None,
    fill_job_active=False,
)


def _session() -> Any:
    s = SimpleNamespace(
        session_id="s1",
        **_OPS,
        sledgehammer_at_command=lambda *a, **k: {
            "subgoals": 1,
            "results": ["Try this: by simp (1 ms)", "outcome=some", "method=by simp"],
        },
    )
    s.fill_queries = s  # the session and its fill queries, in one fake
    s.prover = prover_of(s)  # its prover's memory (tests/fakes/prover.py)
    return s


def _mixin(monkeypatch: pytest.MonkeyPatch) -> Any:
    @contextlib.asynccontextmanager
    async def _no_track(_s: Any) -> AsyncIterator[None]:
        yield

    # the registry over a pool whose ATP attribution tracks nothing
    m = fs.FillJobs(FakePool(atp=SimpleNamespace(track_sledgehammer=_no_track)))
    monkeypatch.setattr(fs, "run_with_memory_hooks", lambda fn, s, mgr: (fn(), None))
    return m


def _job() -> Any:
    return fs.FillJob(
        session_id="s1",
        text='lemma a: "True"\n  sorry\n',
        timeout_s=1,
        max_total_s=600.0,
        provers="",
        targets=[],
    )


def _target() -> Any:
    return fs.SorryTarget(
        index=1, host_index=0, line=2, node_line=2, col=3, end_col=8, host_kind="lemma"
    )


def test_a_step_waiting_for_its_sessions_lock_holds_no_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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


# Batch 3 — server robustness (plan §2 batch 3):
# budget admission (static per-field estimates + reservations), size-aware
# eviction of UNLEASED sessions only, tiered sweep interval, sledgehammer
# refused at critical (never at warning), external pressure from the host/VM.
# No Isabelle: fake cgroup / meminfo files, stub sessions and managers.

# -------------------------------------------- heavy work refused at critical (in the slots)


def test_sledgehammer_route_refused_at_critical():
    class _Session:
        session_id = "11111111-1111-1111-1111-111111111111"
        field = "HOL"
        leased = True

        def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
            pass

        def _release_request(self) -> None:
            pass

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        def sledgehammer(self, timeout_s):
            raise AssertionError("must not run at critical")

    from server.app.automation.sledgehammer_slots import SledgehammerSlots  # noqa: PLC0415

    class _Manager:
        memory_policy = property(lambda self: self)  # the pool and its memory policy, in one fake
        memory = type(
            "M", (), {"read": lambda self: None, "state_for": lambda self, snap: "critical"}
        )()
        memory_management_enabled = True

        def __init__(self):
            self.slots = SledgehammerSlots(self, 2)
            self.atp = SimpleNamespace(
                track_sledgehammer=lambda _s: contextlib.nullcontext()
            )  # no solver to attribute

        def get_session(self, sid, lease_id=None, require_lease=True):
            return _Session()

        def memory_facts(self, snap=None):
            return {"state": "critical"}

    app.dependency_overrides[get_session_manager] = lambda: _Manager()
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(
            f"/api/v1/sessions/{_Session.session_id}/sledgehammer",
            json={"timeout_s": 5},
            headers={"X-Lease-Id": "L"},
        )
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    assert resp.status_code == 503 and resp.json()["error"] == "memory_pressure"


# Fourth fix round, Part B (memory; the reviewer's MEM re-audit of the third fix round,
# 2026-11-23). Unit-level fakes only: no server, no Isabelle. Each test starts from the reviewer's
# scratch test for its finding (``r5audit_MEM/snap2/tests/test_mem5_scratch.py``), inverted.

# ---- B2 (MEM5-3): with management off a wait for a slot is a queue, never a park -----------------


def test_b2_mem5_3_management_off_a_queued_step_is_not_parked(monkeypatch):
    """The reviewer's test_mem5_3, inverted: with management off the slots read no tier, and
    parked_reason says nothing; the step only queues."""
    from server.app.automation.sledgehammer_slots import SledgehammerSlots, SlotWaitExpired  # noqa: PLC0415

    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", managed=False, cached="unknown")

    asyncio.run(sm.sweep.cleanup_once())  # the sweep reads the tier whatever the setting (B3)
    assert sm.memory.last_state == "critical"
    slots = SledgehammerSlots(sm, max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=True)  # another job's step holds the one slot
        seen: List[Any] = []
        try:
            await slots.acquire(
                parkable=True, on_wait=lambda p, r: seen.append((p, r)), deadline=time.time() + 0.3
            )
        except SlotWaitExpired as exc:
            return seen, exc.parked_reason
        return seen, "acquired"

    seen, why = asyncio.run(go())
    assert slots.max_slots == 1 and seen and seen[0][1] is None, seen
    assert why is None and slots.parked_reason() is None  # queued, never parked


def test_b2_with_management_on_critical_still_parks(monkeypatch):
    """The control: with management on a fresh critical reading parks a real step (it waits,
    says ``critical`` while parked, and takes no slot)."""
    from server.app.automation import sledgehammer_slots as ss  # noqa: PLC0415

    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", managed=True, cached="critical")
    slots = ss.SledgehammerSlots(sm, max_slots=1)

    async def go() -> Any:
        seen: List[Any] = []
        step = asyncio.create_task(
            slots.acquire(parkable=True, on_wait=lambda p, r: seen.append(r))
        )
        await asyncio.sleep(0.2)
        try:
            return slots.parked_reason(), seen, step.done(), slots.running
        finally:
            step.cancel()

    reason, seen, done, running = asyncio.run(go())
    assert reason == "critical" and "critical" in seen and not done and running == 0, (reason, seen)
    assert order.count("read") >= 2  # it read again while parked


# The memory round (design (B)): the Sledgehammer solvers are bounded by a fixed slot count
# (``ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER``), with no shrinking by tier, and no new solver starts
# while a fresh reading says critical, decided in one place (``SledgehammerSlots.acquire``): an
# interactive call is refused (503 ``memory_pressure``, nothing ran), a fill step waits (parks) and
# re-reads. With memory management off a wait for a slot is a queue only. ``docs/MEMORY.md``,
# "Solvers".

MB = 1024 * 1024


class _Monitor:
    """``read`` gives the reading ``tier`` says; ``last_state`` is the cached tier (stale)."""

    def __init__(self, tier: str, cached: str = "ok") -> None:
        self.tier, self.last_state, self.reads = tier, cached, 0
        self.last_snapshot = None

    def read(self) -> Any:
        self.reads += 1
        used = {"ok": 2000, "warning": 10500, "critical": 13500}[self.tier]
        snap = mm.MemorySnapshot(used_bytes=used * MB, limit_bytes=14336 * MB)
        self.last_snapshot, self.last_state = snap, self.tier
        return snap

    def state_for(self, snap: Any) -> str:
        return self.tier


class _Mgr:
    memory_policy = property(lambda self: self)  # the pool and its memory policy, in one fake

    def __init__(self, tier: str, cached: str = "ok", managed: bool = True) -> None:
        self.memory = _Monitor(tier, cached)
        self.memory_management_enabled = managed

    def memory_facts(self, snap: Any = None) -> Any:
        return {"state": self.memory.tier}


def test_the_slot_count_does_not_shrink_with_the_tier():
    assert not hasattr(ss, "STATE_CAPACITY")
    slots = ss.SledgehammerSlots(_Mgr("warning", "warning"), max_slots=3)

    async def go() -> int:
        for _ in range(3):
            await slots.acquire(parkable=False)
        return slots.running

    assert asyncio.run(go()) == 3  # at warning the old capacity was 1


def test_no_new_solver_at_critical_reads_fresh():
    """The cached tier says ok (the last reading was a minute ago); the fresh reading says
    critical: the interactive call is refused and nothing runs."""
    mgr = _Mgr("critical", cached="ok")
    slots = ss.SledgehammerSlots(mgr, max_slots=2)
    with pytest.raises(MemoryPressure):
        asyncio.run(slots.acquire(parkable=False))
    assert slots.running == 0 and mgr.memory.reads >= 1


def test_a_fill_step_parks_at_critical_and_runs_once_the_reading_drops(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    mgr = _Mgr("critical")
    slots = ss.SledgehammerSlots(mgr, max_slots=2)
    seen: List[Any] = []

    async def go() -> Any:
        task = asyncio.create_task(
            slots.acquire(parkable=True, on_wait=lambda p, r: seen.append(r))
        )
        await asyncio.sleep(0.2)
        parked = not task.done()
        mgr.memory.tier = "ok"
        await asyncio.wait_for(task, 2.0)
        return parked

    assert asyncio.run(go()) and slots.running == 1
    assert "critical" in seen


def test_a_parked_step_whose_deadline_passes_says_critical(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)
    with pytest.raises(ss.SlotWaitExpired) as exc:
        asyncio.run(slots.acquire(parkable=True, deadline=time.time() + 0.2))
    assert exc.value.parked_reason == "critical"


def test_management_off_a_wait_is_a_queue_only():
    slots = ss.SledgehammerSlots(_Mgr("critical", managed=False), max_slots=1)
    asyncio.run(slots.acquire(parkable=False))
    assert slots.running == 1 and slots.parked_reason() is None


def test_the_critical_refusal_is_in_one_place():
    from server.app.api.v1 import deps  # noqa: PLC0415
    from server.app.memory.memory_policy import MemoryPolicy  # noqa: PLC0415

    assert not hasattr(MemoryPolicy, "refuse_heavy_if_critical")
    assert "refuse_heavy_if_critical" not in inspect.getsource(deps)


# An interactive Sledgehammer at critical is refused at once, wherever it would wait
# (``docs/MEMORY.md``, "Solvers").
#
# An interactive call (``acquire(parkable=False)``) reads the memory on arrival, before it joins the
# queue: at critical it answers 503 ``memory_pressure`` at once (nothing ran), also behind a parked
# fill step or with every slot running. It reads again at the head with a free slot (as before) and
# when its wait ends with no slot (at critical the memory answer, not "slots busy"). With memory
# management off no reading runs at all. The parked reason is a fact about the queue: ``critical``
# while a fill step is parked because its reading said so, else None. The 503 carries the reading
# that refused.


def test_interactive_behind_a_parked_step_at_critical_is_refused_at_once(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)

    async def go() -> Any:
        parked = asyncio.create_task(slots.acquire(parkable=True))
        await asyncio.sleep(0.1)
        t0 = time.time()
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 2.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc, time.time() - t0
        finally:
            parked.cancel()
        return None, 0.0

    got, took = asyncio.run(go())
    assert isinstance(got, MemoryPressure) and took < 0.5, (got, took)


def test_interactive_at_critical_with_every_slot_running_is_refused_at_once():
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        slots._manager.memory.tier = "critical"
        t0 = time.time()
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 2.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc, time.time() - t0
        return None, 0.0

    got, took = asyncio.run(go())
    assert isinstance(got, MemoryPressure) and took < 0.5, (got, took)


def test_interactive_queued_at_ok_is_refused_when_a_slot_frees_at_critical(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 2.0))
        await asyncio.sleep(0.1)
        slots._manager.memory.tier = "critical"
        await slots.release()
        try:
            await asyncio.wait_for(waiter, 1.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    assert isinstance(asyncio.run(go()), MemoryPressure)


def test_interactive_whose_wait_ends_at_critical_gets_the_memory_answer(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 0.4))
        await asyncio.sleep(0.1)
        slots._manager.memory.tier = "critical"
        try:
            await asyncio.wait_for(waiter, 2.0)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    assert isinstance(asyncio.run(go()), MemoryPressure)


def test_interactive_whose_wait_ends_at_ok_gets_slots_busy(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 0.3)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    got = asyncio.run(go())
    assert isinstance(got, ss.SlotWaitExpired) and got.parked_reason is None, got


def test_interactive_queued_at_ok_takes_the_slot_when_it_frees():
    slots = ss.SledgehammerSlots(_Mgr("ok"), max_slots=1)

    async def go() -> int:
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 2.0))
        await asyncio.sleep(0.1)
        await slots.release()
        await asyncio.wait_for(waiter, 1.0)
        return slots.running

    assert asyncio.run(go()) == 1


def test_an_interactive_refusal_does_not_set_the_parked_reason():
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)
    with pytest.raises(MemoryPressure):
        asyncio.run(slots.acquire(parkable=False))
    assert slots.parked_reason() is None


def test_the_refusal_carries_the_reading_that_refused():
    """The 503's facts are built from the snapshot that refused, not from a second reading."""
    got: List[Any] = []

    class _Facts(_Mgr):
        def memory_facts(self, snap: Any = None) -> Any:
            got.append(snap)
            return {"state": "critical"}

    mgr = _Facts("critical")
    slots = ss.SledgehammerSlots(mgr, max_slots=2)
    with pytest.raises(MemoryPressure):
        asyncio.run(slots.acquire(parkable=False))
    assert got and got[0] is not None and got[0] is mgr.memory.last_snapshot, got
    assert mgr.memory.reads == 1, mgr.memory.reads


def test_a_cancelled_parked_step_leaves_no_parked_reason(monkeypatch):
    """A step only queued behind a running one never reads as parked at critical."""
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    mgr = _Mgr("critical")
    slots = ss.SledgehammerSlots(mgr, max_slots=1)

    async def go() -> Any:
        a = asyncio.create_task(slots.acquire(parkable=True))
        await asyncio.sleep(0.1)
        during = slots.parked_reason()
        a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await a
        mgr.memory.tier = "ok"
        await slots.acquire(parkable=False)
        seen: List[Any] = []
        with pytest.raises(ss.SlotWaitExpired) as exc:
            await slots.acquire(
                parkable=True, on_wait=lambda p, r: seen.append(r), deadline=time.time() + 0.3
            )
        return during, seen, exc.value.parked_reason, slots.snapshot()["sledgehammer_parked_reason"]

    during, seen, why, snap = asyncio.run(go())
    assert during == "critical"
    assert set(seen) == {None} and why is None and snap is None, (seen, why, snap)


def test_a_parked_step_says_critical_while_parked(monkeypatch):
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("critical"), max_slots=2)

    async def go() -> Any:
        a = asyncio.create_task(slots.acquire(parkable=True))
        await asyncio.sleep(0.1)
        try:
            return slots.parked_reason(), slots.snapshot()["sledgehammer_parked_reason"]
        finally:
            a.cancel()

    assert asyncio.run(go()) == ("critical", "critical")


def _release_latency(monkeypatch: Any, managed: bool) -> float:
    monkeypatch.setattr(ss.Memory, "FILL_PARK_POLL_S", 0.05)
    slots = ss.SledgehammerSlots(_Mgr("ok", managed=managed), max_slots=1)

    async def go() -> float:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=1))
        await slots.acquire(parkable=False)
        waiter = asyncio.create_task(slots.acquire(parkable=False, deadline=time.time() + 5))
        await asyncio.sleep(0.05)
        blocker = loop.run_in_executor(None, time.sleep, 1.0)
        await asyncio.sleep(0.12)
        t0 = time.time()
        await slots.release()
        took = time.time() - t0
        await blocker
        await asyncio.wait_for(waiter, 3.0)
        return took

    return asyncio.run(go())


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "unmanaged"])
def test_release_does_not_wait_for_a_queued_callers_reading(monkeypatch, managed):
    """A queued call's reading is never taken under the queue's lock on every wake: a busy
    thread pool does not hold up ``release()``."""
    assert _release_latency(monkeypatch, managed) < 0.1


def test_with_memory_management_off_no_reading_runs():
    mgr = _Mgr("critical", managed=False)
    slots = ss.SledgehammerSlots(mgr, max_slots=1)

    async def go() -> Any:
        await slots.acquire(parkable=False)
        try:
            await slots.acquire(parkable=False, deadline=time.time() + 0.2)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc
        return None

    got = asyncio.run(go())
    assert isinstance(got, ss.SlotWaitExpired) and mgr.memory.reads == 0, (got, mgr.memory.reads)
