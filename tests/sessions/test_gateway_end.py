"""A gateway's end and the sessions on it (``docs/MEMORY.md``, "A prover's death"): the sweep
checks the gateway before it judges any prover, so each session's 404 and each fill job names the
gateway; a gateway that ran out of memory ends a fill job ``stopped_by: memory_error``,
``memory_scope: gateway``; the gateway's kill by signal 9 follows the same kill rule as a
prover's."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

import pytest

from mcp_servers.common.memory_facts import prover_end_lines
from server.app.errors import SessionPoisoned
from server.app.sessions import gateway_life
from tests.fakes import prover_world as W
from tests.fill import test_fill_routes as tfr
from tests.memory.test_memory_api import FACTS, LEASE, SID, api  # noqa: F401  (fixture)
from tests.memory.test_prover_death_routes import Event, Prover, _manager, _session

GW_OOM = 'the gateway JVM ran out of memory (thread "x" died: java.lang.OutOfMemoryError)'
KILLED = "the gateway JVM was killed by signal 9"
HEDGED = "cannot tell who sent it"
COMMANDS = [
    {"i": 0, "line": 2, "kind": "lemma", "status": "ok", "messages": []},
    {"i": 1, "line": 2, "kind": "sorry", "status": "ok", "messages": []},
]
TEXT = 'theory T imports Main begin\nlemma "True" sorry\nend\n'


class _DeadGateway:
    def __init__(self, cause: str, memory: bool, rc: Optional[int] = 3) -> None:
        self.death_cause, self.death_memory, self.rc = cause, memory, rc
        self.death_killed = rc in (-9, 137)

    def is_alive(self) -> bool:
        return False

    def has_terminated(self) -> bool:
        return self.rc is not None

    @property
    def process(self) -> Any:
        return type("P", (), {"returncode": self.rc})()

    def terminate(self) -> None:
        return None


class _NewGateway(_DeadGateway):
    def is_alive(self) -> bool:
        return True


def _gateway_dies(sm: Any, world: W.World, monkeypatch: Any) -> None:
    world.cur.die(0)  # the prover read EOF on its stdin when the JVM exited
    world.readable = False  # no JVM to read a record from
    sm.gateway = _DeadGateway(KILLED, memory=False, rc=-9)
    monkeypatch.setattr(
        gateway_life, "ReplBackendGatewayProcess", lambda **kw: _NewGateway("new", False)
    )
    sm.reaper.reap_orphan_backends = lambda: []  # type: ignore[method-assign]


def test_an_idle_sessions_end_by_a_gateway_kill_names_the_gateway(monkeypatch: Any) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    W.make_session(sm, world)
    _gateway_dies(sm, world, monkeypatch)
    asyncio.run(sm.sweep.cleanup_once())
    why = str(sm.missing(uuid.UUID(W.SID), "lease-1"))
    assert "gateway" in why and HEDGED in why, why


def test_a_parked_fill_jobs_end_names_the_gateway(monkeypatch: Any) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.fill_queries.sledgehammer_at_command = lambda *a, **k: {"found": False, "results": []}  # type: ignore[method-assign]
    s.fill_queries.fill_probe_at_command = lambda *a, **k: {}  # type: ignore[method-assign]
    sm.slots.running = sm.slots.max_slots  # every slot is held: the job's step parks

    async def go() -> None:
        sm.fill.start_fill(s, text=TEXT, commands=COMMANDS, timeout_s=5, max_total_s=60, provers="")
        for _ in range(100):
            await asyncio.sleep(0.02)
            if s.waiting_for_slot:
                break
        _gateway_dies(sm, world, monkeypatch)
        await sm.sweep.cleanup_once()
        await asyncio.sleep(0.3)

    asyncio.run(go())
    record = (sm.missing(uuid.UUID(W.SID), "lease-1").extra() or {}).get("fill_job") or {}
    assert "gateway" in str(record.get("error")), record


def test_a_running_fill_steps_end_names_the_gateway(monkeypatch: Any) -> None:
    """The job's step is in flight when the JVM dies, so its Py4J call fails at once (a network
    error: ``session_poisoned``) and the hooks discard the session before any recovery runs."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    started = threading.Event()

    def hammer(*_a: Any, **_k: Any) -> Any:
        started.set()
        time.sleep(0.2)
        world.cur.die(0)
        world.readable = False
        sm.gateway = _DeadGateway(KILLED, memory=False, rc=-9)  # the JVM was killed
        s.poisoned = True
        raise SessionPoisoned("Py4J network error")

    s.fill_queries.sledgehammer_at_command = hammer  # type: ignore[method-assign]
    s.fill_queries.fill_probe_at_command = lambda *a, **k: {}  # type: ignore[method-assign]

    async def go() -> None:
        sm.fill.start_fill(s, text=TEXT, commands=COMMANDS, timeout_s=5, max_total_s=60, provers="")
        for _ in range(200):
            await asyncio.sleep(0.02)
            if uuid.UUID(W.SID) not in sm._lru:  # pylint: disable=protected-access
                break
        await asyncio.sleep(0.3)

    asyncio.run(go())
    record = (sm.missing(uuid.UUID(W.SID), "lease-1").extra() or {}).get("fill_job") or {}
    assert "gateway" in str(record.get("error")), record


def _job_ended_by(monkeypatch: Any, gateway: _DeadGateway, sweep: bool) -> Any:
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
        sm.gateway = gateway
        monkeypatch.setattr(
            gateway_life, "ReplBackendGatewayProcess", lambda **kw: _NewGateway("new", False)
        )
        sm.reaper.reap_orphan_backends = lambda: []  # type: ignore[method-assign]
        if sweep:
            await sm.sweep.cleanup_once()  # the gateway first
        else:
            sm.gateway_life.ensure()  # pylint: disable=protected-access
        await asyncio.sleep(0.5)

    asyncio.run(go())
    return sm.missing(sess.session_id, "lease-1")


def test_a_fill_job_ended_by_a_gateway_out_of_memory_says_memory_error(monkeypatch: Any) -> None:
    gone = _job_ended_by(monkeypatch, _DeadGateway(GW_OOM, memory=True, rc=None), sweep=False)
    record = gone.extra()["fill_job"]
    assert GW_OOM in record["error"], record
    assert record["stopped_by"] == "memory_error" and record.get("memory_scope") == "gateway", (
        record
    )
    assert gone.extra().get("memory_cause") == "gateway_out_of_memory", gone.extra()


def test_a_gateway_killed_by_signal_9_with_no_oom_count_ends_a_fill_job_session_lost(
    monkeypatch: Any,
) -> None:
    """A bare kill of the gateway: the server cannot tell who sent it, so no memory end."""
    gone = _job_ended_by(monkeypatch, _DeadGateway(KILLED, memory=False, rc=-9), sweep=True)
    record = gone.extra()["fill_job"]
    assert KILLED in record["error"] and HEDGED in record["error"], record
    assert record["stopped_by"] == "session_lost" and record.get("memory_scope") is None, record
    assert gone.extra().get("memory_cause") == "unknown", gone.extra()


def test_a_call_in_flight_when_the_gateway_exited_names_the_gateway_next(api: Any) -> None:
    sm = _manager()
    s = _session(sm, Prover(Event("alive")))
    sm.gateway = _DeadGateway("", memory=False, rc=-9)

    def poisoned(*_a: Any, **_k: Any) -> Any:
        raise SessionPoisoned("Py4J network error")

    s.execute_command = poisoned  # type: ignore[method-assign]
    client = api(sm)
    r = client.post(f"/api/v1/sessions/{SID}/commands", json={"command": "by auto"}, headers=LEASE)
    body = r.json()
    assert body["state"] == "discarded" and body["retry"] == "new_session", body
    # the call itself is told the gateway's end, not "state unknown"
    assert body.get("error_kind") != "session_poisoned", body
    assert "gateway" in str(body.get("detail") or body.get("error")), body
    assert body.get("gateway_killed_by") == "signal_9", body
    nxt = client.get(f"/api/v1/sessions/{SID}", headers=LEASE).json()
    assert nxt["error"] == "session_gone" and "gateway" in nxt["detail"], nxt
    assert "killed by signal 9" in nxt["detail"], nxt


def test_known_limit_a_call_in_flight_on_a_running_gateway_out_of_memory_is_poisoned(
    api: Any,
) -> None:
    """The gateway JVM ran out of memory but still runs (its process has not exited), and a call
    in flight met a Py4J network error: its state is unknown until the gateway is replaced."""
    sm = _manager()
    s = _session(sm, Prover(Event("alive")))
    sm.gateway = _DeadGateway("the gateway JVM ran out of memory (x)", memory=True, rc=None)

    def poisoned(*_a: Any, **_k: Any) -> Any:
        raise SessionPoisoned("Py4J network error")

    s.execute_command = poisoned  # type: ignore[method-assign]
    client = api(sm)
    body = client.post(
        f"/api/v1/sessions/{SID}/commands", json={"command": "by auto"}, headers=LEASE
    ).json()
    assert body["error_kind"] == "session_poisoned", body
    nxt = client.get(f"/api/v1/sessions/{SID}", headers=LEASE).json()
    assert "state became unknown" in nxt["detail"], nxt


# --- a gateway killed before the sweep saw it -----------------------------------------------------
def _gateway_killed_now(sm: Any, world: W.World, oom: bool) -> None:
    """The gateway JVM is killed by signal 9 (Popen returncode -9); its provers die with it (their
    stdin closed); no JVM is left to read a record from. ``oom``: the kernel's OOM killer sent it
    (the cgroup's count rises first)."""
    world.oom += int(oom)
    world.cur.die(0)
    world.readable = False
    sm.gateway = _DeadGateway(KILLED, memory=False, rc=-9)


@pytest.mark.parametrize("oom", [False, True], ids=["bare_kill", "oom_kill"])
def test_a_call_after_the_gateway_was_killed_names_the_gateway(
    api: Any, monkeypatch: Any, oom: bool
) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)  # its last sighting alive, the count 0
    s.execute_command = lambda *a, **k: None  # type: ignore[method-assign]  # never reached
    _gateway_killed_now(sm, world, oom)
    client = api(sm)
    r = client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 404 and body["error"] == "session_gone", body
    assert body["state"] == "discarded" and body["retry"] == "new_session", body
    assert "gateway" in body["detail"] and (HEDGED in body["detail"]) is not oom, body
    assert "could not read" not in body["detail"], body  # not its own prover's unread record
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert "gateway" in nxt["detail"] and (HEDGED in nxt["detail"]) is not oom, nxt


@pytest.mark.parametrize("oom", [False, True], ids=["bare_kill", "oom_kill"])
def test_a_running_fill_step_at_a_gateway_kill_ends_by_the_kill_rule(
    monkeypatch: Any, oom: bool
) -> None:
    """The job's step is in flight when the JVM is killed: its Py4J call fails at once. The job
    ends by the kill rule: ``memory_error`` with ``memory_scope: gateway`` when the kernel's
    OOM-kill count rose, else ``session_lost`` with words that say the sender is unknown."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)

    def hammer(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.1)
        _gateway_killed_now(sm, world, oom)
        s.poisoned = True
        raise SessionPoisoned("Py4J network error")  # the in-flight call's connection broke

    s.fill_queries.sledgehammer_at_command = hammer  # type: ignore[method-assign]
    s.fill_queries.fill_probe_at_command = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("no probe")
    )  # type: ignore[method-assign]

    async def go() -> None:
        job = sm.fill.start_fill(
            s,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
            isar=False,
            split=False,
        )
        for _ in range(200):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break

    asyncio.run(go())
    record = (sm.missing(uuid.UUID(W.SID), "lease-1").extra() or {}).get("fill_job") or {}
    assert "gateway" in str(record.get("error")), record
    if oom:
        assert record["stopped_by"] == "memory_error", record
        assert record.get("memory_scope") == "gateway", record
    else:
        assert record["stopped_by"] == "session_lost", record
        assert record.get("memory_scope") is None and HEDGED in str(record.get("error")), record


# --- the gateway's own fields ---------------------------------------------------------------------
def test_the_gateway_kill_is_not_named_out_of_memory(monkeypatch: Any) -> None:
    """The sweep's path: a gateway killed by signal 9 with no OOM-kill count is no memory end;
    its kill is the gateway's (``gateway_killed_by``), not the session's prover's (``killed_by``:
    the prover died of its closed stdin)."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)
    _gateway_dies(sm, world, monkeypatch)
    asyncio.run(sm.sweep.cleanup_once())
    extra = sm.missing(uuid.UUID(W.SID), "lease-1").extra() or {}
    assert extra.get("memory_cause") == "unknown", extra
    assert extra.get("killed_by") is None and extra.get("gateway_killed_by") == "signal_9", extra


@pytest.mark.parametrize("oom", [False, True], ids=["bare_kill", "oom_kill"])
def test_a_calls_answer_after_a_gateway_kill_names_the_gateways_kill(
    api: Any, monkeypatch: Any, oom: bool
) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)
    s.execute_command = lambda *a, **k: None  # type: ignore[method-assign]
    _gateway_killed_now(sm, world, oom)
    client = api(sm)
    body = client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    nxt = client.get(W.U, headers=W.LEASE).json()
    for got in (body, nxt):
        assert got["killed_by"] is None and got["gateway_killed_by"] == "signal_9", got
        assert got["memory_cause"] == ("kernel_oom_kill" if oom else "unknown"), got


def test_a_gateway_out_of_its_own_memory_names_its_record(monkeypatch: Any) -> None:
    gone = _job_ended_by(monkeypatch, _DeadGateway(GW_OOM, memory=True, rc=None), sweep=False)
    extra = gone.extra()
    assert extra["memory_cause"] == "gateway_out_of_memory", extra
    assert extra["killed_by"] is None and extra["gateway_killed_by"] is None, extra


def test_the_sweeps_replacement_judges_a_gateway_kill_by_the_count(monkeypatch: Any) -> None:
    """The sweep finds the gateway killed by signal 9 after the kernel's OOM-kill count rose since
    the session's last sighting: each session is judged against its own sighting, so this one's
    end is the gateway's memory end."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)
    world.oom += 1  # the kernel's OOM killer killed the gateway JVM
    _gateway_dies(sm, world, monkeypatch)
    asyncio.run(sm.sweep.cleanup_once())
    extra = sm.missing(uuid.UUID(W.SID), "lease-1").extra() or {}
    assert extra.get("memory_cause") == "kernel_oom_kill", extra


def test_the_gateways_exit_words_name_no_oom_killer() -> None:
    from server.app.gateway.repl_backend_gateway import exit_cause  # noqa: PLC0415

    assert "OOM killer does" not in exit_cause(-9) + exit_cause(137)


def _gateway_kill_told(api: Any, monkeypatch: Any, oom: bool) -> str:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)
    s.execute_command = lambda *a, **k: None  # type: ignore[method-assign]  # never reached
    _gateway_killed_now(sm, world, oom)
    body = api(sm).post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    return str(body["detail"])


def test_a_gateway_kill_with_no_count_names_no_sender(api: Any, monkeypatch: Any) -> None:
    detail = _gateway_kill_told(api, monkeypatch, oom=False)
    assert "OOM killer does" not in detail and HEDGED in detail, detail


def test_a_gateway_kill_with_the_count_risen_names_the_count(api: Any, monkeypatch: Any) -> None:
    """The gateway's end, told to a call: a kill with the count risen names the count, the kill
    rule's own fact, not the OOM killer's way."""
    detail = _gateway_kill_told(api, monkeypatch, oom=True)
    assert "OOM-kill count" in detail and "OOM killer does" not in detail, detail
    assert HEDGED not in detail, detail


@pytest.mark.parametrize("exited", [False, True], ids=["wedged_alive", "exited_rc_minus9"])
def test_a_call_in_flight_at_the_gateways_replacement_answers_that_end(
    api: Any, monkeypatch: Any, exited: bool
) -> None:
    """A step is in flight; the sweep replaces the gateway (its JVM ran out of memory, still
    running; or its process was killed); then the step's Py4J call fails. The session had already
    left the pool with the gateway's end: one end record, no second discard, and the step's
    answer and the next 404 name the gateway. The step ran (its text may be what used the
    memory): its answer says ``call_ran: true`` and that its result was lost, and the MCP's
    words never say its text did not run; the next call's 404 says ``call_ran: false``."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)
    sm.gateway = _DeadGateway(
        "the gateway JVM ran out of memory (x)", memory=True, rc=-9 if exited else None
    )
    started, replaced = threading.Event(), threading.Event()
    ends: List[Any] = []
    real = sm.note_ended

    def note(*a: Any, **k: Any) -> Any:
        ends.append(a[1])
        return real(*a, **k)

    sm.note_ended = note  # type: ignore[method-assign]

    def step(*_a: Any, **_k: Any) -> Any:
        started.set()
        replaced.wait(5)
        world.cur.die(0)
        s.poisoned = True
        raise SessionPoisoned("Py4J network error")

    s.execute_command = step  # type: ignore[method-assign]
    client = api(sm)
    out: Dict[str, Any] = {}

    def call() -> None:
        r = client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)
        out["call"] = (r.status_code, r.json())

    t = threading.Thread(target=call)
    t.start()
    started.wait(5)
    gw = sm.gateway
    sm.gateway_life.recover_locked(gw.death_cause, gw.death_memory, gw.death_killed)  # pylint: disable=protected-access
    replaced.set()
    t.join(10)
    status, body = out["call"]
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert len(ends) == 1, ends
    assert status == 404 and "gateway" in str(body.get("detail")), (status, body, nxt)
    assert body.get("call_ran") is True, body
    assert "result was lost" in body["detail"] and "nothing was done" not in body["detail"], body
    assert not any("never ran" in ln for ln in prover_end_lines(body)), body
    assert nxt.get("call_ran") is False and "nothing was done" in nxt["detail"], nxt


def test_a_fill_step_in_flight_at_the_gateways_replacement(monkeypatch: Any) -> None:
    """A fill step's Py4J call fails after the sweep replaced the wedged gateway: the job's record
    (the 404's ``fill_job``) names the gateway's memory end."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)

    def hammer(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.05)
        gw = sm.gateway = _DeadGateway(
            "the gateway JVM ran out of memory (x)", memory=True, rc=None
        )
        sm.gateway_life.recover_locked(gw.death_cause, gw.death_memory, gw.death_killed)  # pylint: disable=protected-access
        s.poisoned = True
        raise SessionPoisoned("Py4J network error")

    s.fill_queries.sledgehammer_at_command = hammer  # type: ignore[method-assign]
    s.fill_queries.fill_probe_at_command = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("no probe")
    )  # type: ignore[method-assign]

    async def go() -> None:
        job = sm.fill.start_fill(
            s,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
            isar=False,
            split=False,
        )
        for _ in range(200):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break

    asyncio.run(go())
    record = (sm.missing(uuid.UUID(W.SID), "lease-1").extra() or {}).get("fill_job") or {}
    assert record.get("stopped_by") == "memory_error", record
    assert record.get("memory_scope") == "gateway", record
