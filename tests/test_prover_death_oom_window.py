"""The kill rule's window (``docs/MEMORY.md``, "A prover's death"; owner, 2026-11-26, decision
1): a kill by signal 9 is a memory death only when the cgroup's OOM-kill count rose since the
prover was last seen alive. The count of each sighting is kept on the session's prover state: at
the session's start, at each hooked call's start and end, and at each sweep. So a kernel kill
between calls (the usual victim: the ``oom_score_adj`` ranking puts idle sessions first) is told
as memory, and an OOM kill of another process while this prover lived is not this prover's."""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests import prover_world as W
from tests.test_memory_api import FACTS, api  # noqa: F401  (fixture)

OK = SmallStepExecuteResult(success=True, output="", subgoals=[], execution_time=0.1)


def _setup(monkeypatch: Any) -> Any:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    return world, sm, s


def _step(client: Any) -> Any:
    return client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)


def test_a_kernel_kill_between_calls_is_the_containers_memory(api: Any, monkeypatch: Any) -> None:
    world, sm, _s = _setup(monkeypatch)
    client = api(sm)
    assert _step(client).json()["success"] is True  # the prover is seen alive at the call's end
    world.cur.die(137, oom=True)  # between calls: the kernel's OOM killer (the count rises)
    r = _step(client)
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "discarded" and body["memory_scope"] == "container", body
    assert body["memory_cause"] == "kernel_oom_kill" and body["call_ran"] is False, body
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert nxt["memory_cause"] == "kernel_oom_kill" and "OOM-kill count" in nxt["detail"], nxt


def test_a_bare_kill_between_calls_is_a_death_whose_sender_is_unknown(api: Any,
                                                                     monkeypatch: Any) -> None:
    world, sm, _s = _setup(monkeypatch)
    client = api(sm)
    assert _step(client).json()["success"] is True
    world.cur.die(137)  # an operator's kill: no OOM-kill count
    body = _step(client).json()
    assert body["error_kind"] == "prover_died" and body["state"] == "discarded", body
    assert body["killed_by"] == "signal_9" and body["memory_cause"] == "unknown", body
    assert "cannot tell who sent it" in body["error"], body


def test_an_oom_kill_of_another_process_while_the_prover_lived_is_not_its_own(
        api: Any, monkeypatch: Any) -> None:
    """The kernel killed another process during an earlier call while this prover lived; a later
    bare kill of this prover is no memory death: the count of the sighting at that call's end
    already holds the other kill."""
    world, sm, s = _setup(monkeypatch)

    def step_while_another_is_killed(*_a: Any, **_k: Any) -> Any:
        world.oom += 1  # a solver or another prover, not this one
        return OK

    s.execute_command = step_while_another_is_killed  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    world.cur.die(137)
    body = _step(client).json()
    assert body["error_kind"] == "prover_died" and body["memory_cause"] == "unknown", body


def test_the_sweep_judges_a_kernel_kill_against_its_last_sighting(monkeypatch: Any) -> None:
    world, sm, s = _setup(monkeypatch)
    s.release_lease()
    sm.reap_orphan_backends = lambda: []  # type: ignore[method-assign]
    asyncio.run(sm.cleanup_once())  # the sweep sees the prover alive
    assert uuid.UUID(W.SID) in sm._lru  # pylint: disable=protected-access
    world.cur.die(137, oom=True)
    asyncio.run(sm.cleanup_once())
    assert uuid.UUID(W.SID) not in sm._lru  # pylint: disable=protected-access
    gone = sm.missing(uuid.UUID(W.SID))
    assert "OOM-kill count" in str(gone), str(gone)
    assert gone.extra()["memory_cause"] == "kernel_oom_kill", gone.extra()


def test_a_kill_with_no_readable_count_says_the_count_is_not_read(api: Any,
                                                                monkeypatch: Any) -> None:
    """Where the cgroup's OOM-kill count cannot be read (cgroup v1, a native host), a kill says so,
    never "the kernel recorded no OOM kill"."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)  # no counter
    s = W.make_session(sm, world)
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    world.cur.die(137)
    body = _step(client).json()
    assert body["error_kind"] == "prover_died" and body["memory_cause"] == "unknown", body
    assert "recorded no OOM kill" not in body["error"], body
    assert "cannot tell who sent it" in body["error"], body


def test_a_session_is_seen_alive_at_its_start(monkeypatch: Any) -> None:
    """The sighting at the session's start: its count is the baseline of a kill before any call."""
    from server.app.memory import session_memory  # noqa: PLC0415
    from tests.test_create_pool_bound import _manager  # noqa: PLC0415
    from tests.test_memory_batch3 import _FakeRaw  # noqa: PLC0415
    monkeypatch.setattr(_FakeRaw, "ml_pid", lambda self: "4242", raising=False)
    monkeypatch.setattr(session_memory, "proc_matches", lambda pid, st: True)
    monkeypatch.setattr(session_memory, "proc_running", lambda pid, st: True)
    monkeypatch.setattr(session_memory, "read_starttime", lambda pid: 1)
    sm = _manager(pool_size=2, memory_on=False)
    sm.memory.oom_kills = lambda: 7  # type: ignore[method-assign]
    session = asyncio.run(sm._create_session(["Main"], "HOL", lease_id="L"))  # pylint: disable=protected-access
    try:
        assert session.prover_end_state.oom_seen == 7
    finally:
        session.close()
