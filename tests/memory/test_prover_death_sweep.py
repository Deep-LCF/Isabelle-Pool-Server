"""The sweep and a dead prover (``docs/MEMORY.md``, "A prover's death"): the death scan runs
before the reaper and the kept-run bound, so a kept run whose prover died, or an idle session
whose prover died, is told as a death, never reset or reaped with a false reason; and the known
limit of a session whose pid is unknown."""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from typing import Any, Dict, List

import pytest

from server.app.core.config import Timeouts
from tests.fakes import prover_world as W
from tests.memory.test_memory_api import FACTS, LEASE, SID, api  # noqa: F401  (fixture)
from tests.memory.test_prover_death_routes import EVENTS, RC, Prover, _manager, _session


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _why(sm: Any) -> str:
    return str(sm.missing(uuid.UUID(SID), "lease-1"))


def test_a_kept_run_whose_prover_died_is_told_as_its_death_not_reset() -> None:
    p = Prover(EVENTS["E4_line_death_between"])
    sm = _manager(p)
    s = _session(sm, p)
    s.background_since = time.time() - Timeouts.KEEP_MAX_S - 60.0  # overdue
    s.backend.raw.node_settled = lambda _ms: False
    _run(sm.sweep.cleanup_once())
    assert uuid.UUID(SID) not in sm._lru  # pylint: disable=protected-access
    why = _why(sm)
    assert "ran out of memory" in why and "kept run" not in why, why


def test_an_idle_session_whose_prover_died_is_told_as_its_death_not_idle() -> None:
    p = Prover(EVENTS["E14_kill_between"])
    sm = _manager(p)
    s = _session(sm, p)
    s.release_lease()
    s.last_activity = time.time() - sm.idle_timeout - 60.0
    _run(sm.sweep.cleanup_once())
    why = str(sm.missing(uuid.UUID(SID)))
    assert "killed by signal 9" in why and "idle" not in why, why
    assert "cannot tell who sent it" in why, why  # a bare kill: no memory word


def test_known_limit_the_sweep_misses_a_pid_unknown_death_its_next_call_tells_it(api: Any) -> None:
    """A session whose pid is unknown and whose prover's pid Isabelle cannot give either: the
    sweep does not see its death; the next call that reaches the prover does, with the judge's
    answer (Isabelle's phase, then its return code)."""
    p = Prover(EVENTS["E6_rc1"])
    sm = _manager(p)
    s = _session(sm, p)
    s.prover.ml_pid = None  # its pid was never read: only Isabelle's record knows
    s.prover.prover_alive = lambda: None  # type: ignore[method-assign]
    s.prover.prover_running = lambda: None  # type: ignore[method-assign]
    p.alive = False
    s.backend.raw.phase = "Terminated(Process_Result(1,List(),List(),1.0s elapsed time))"
    _run(sm.sweep.cleanup_once())
    assert uuid.UUID(SID) in sm._lru  # pylint: disable=protected-access  # the limit
    body = api(sm).post(f"/api/v1/sessions/{SID}/commands", json={"command": "by auto"},
                        headers=LEASE).json()
    assert body["error_kind"] == "prover_died" and RC[1] in body["error"], body
    assert uuid.UUID(SID) not in sm._lru  # pylint: disable=protected-access
    assert RC[1] in _why(sm), _why(sm)


def _dead_after_reset(monkeypatch: Any) -> Any:
    """A prover that died while its pid was unknown (after a reset: ``forget_prover``); Scala's
    Heap_Watch keeps the pid it asked at the prover's start, dead or not."""
    world = W.World()
    world.keep_pid = True
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world, pid_known=False)
    world.cur.die(137)
    found = {"found": True, "kind": "lemma", "source": "lemma x: True", "contents": ["True"]}
    world.command_at_line = lambda line: json.dumps(found)  # type: ignore[attr-defined]
    return world, sm, s


def test_known_limit_a_snapshot_read_with_the_pid_unknown_answers_the_last_snapshot(
        api: Any, monkeypatch: Any) -> None:
    """The known limit as it is: a snapshot read (no PIDE query) on a dead prover whose pid is not
    known yet answers the last snapshot (200); the next sweep tells the death."""
    _world, sm, _s = _dead_after_reset(monkeypatch)
    r = api(sm).get(f"{W.U}/command_at_line?line=1", headers=W.LEASE)
    assert r.status_code == 200 and r.json()["found"] is True, r.json()
    assert uuid.UUID(W.SID) in sm._lru  # pylint: disable=protected-access


def test_the_sweep_finds_a_pid_unknown_death_through_the_kept_pid(monkeypatch: Any) -> None:
    _world, sm, s = _dead_after_reset(monkeypatch)
    s.release_lease()
    _run(sm.sweep.cleanup_once())
    assert uuid.UUID(W.SID) not in sm._lru  # pylint: disable=protected-access
    why = str(sm.missing(uuid.UUID(W.SID)))
    assert "killed by signal 9" in why and "cannot tell who sent it" in why, why



@pytest.mark.parametrize("delay", [0.2, 0.55, 0.65, 0.9])
def test_a_call_and_the_sweep_find_one_death_with_one_verdict(api: Any, monkeypatch: Any,
                                                             delay: float) -> None:
    """The prover died with code 1; Poly/ML's exit line arrives ``delay`` after the first end
    read. The sweep reads the record; a step arrives 0.1 s later and finds the death. One discard,
    and the step's answer and the next 404 agree on memory or not."""
    world = W.World()
    world.late_lines, world.late_delay = [W.ROS, W.FTR], delay
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    W.make_session(sm, world)
    ends: List[Any] = []
    real = sm.note_ended

    def note(*a: Any, **k: Any) -> Any:
        ends.append(a[1])
        return real(*a, **k)

    sm.note_ended = note  # type: ignore[method-assign]
    world.cur.die(1)
    out: Dict[str, Any] = {}
    client = api(sm)

    def call() -> None:
        time.sleep(0.1)
        r = client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)
        out["call"] = (r.status_code, r.json())

    t = threading.Thread(target=call)
    t.start()
    sm.memory_policy.sample_sessions_rss()
    t.join(10)
    nxt = client.get(W.U, headers=W.LEASE).json()
    status, body = out["call"]
    assert len(ends) == 1, ends  # one discard
    assert (status == 503) == ("ran out of memory" in nxt.get("detail", "")), (status, body, nxt)
