"""The answer a call gets when its prover ends (``docs/MEMORY.md``, "A prover's death"), on the
fake JVM of ``tests/fakes/prover_world.py``:

- detection stays in the memory hooks, right around the backend call: a load whose prover died of
  memory is discarded, not reset; in the strict mode a kill during a load is told as the kill,
  not as a failed check; a Py4J network error still says ``session_poisoned``;
- the judge's fields reach the caller on every shape (``killed_by``, ``memory_cause``,
  ``memory_record``, ``call_ran``);
- a death found before the call ran names no text of the call;
- a read route on a living prover reads no heap and no JVM record;
- the window of a call's own Poly/ML lines starts inside its operation."""

from __future__ import annotations

import asyncio
import functools
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.core.config import Server
from server.app.errors import BackendError, SessionError, SessionPoisoned
from server.app.fill.fill_ends import StoppedBy
from server.app.main import app
from server.app.memory import memory_hooks, prover_records
from server.app.memory.prover_records import ProverEndState, read_store
from server.app.sessions.session_manager import SessionManager
from server.app.smallstep.internal_models import ProofState, SmallStepExecuteResult
from server.app.strict import strict_steps

from tests.fill import test_fill_routes as tfr
from tests.fill import test_fill_isolation as tir
from tests.fakes import prover_world as W
from tests.fakes.prover import prover_of
from tests.fill.test_fill_final import _ans
from tests.memory.test_memory_api import FACTS, LEASE, SID, api  # noqa: F401  (fixture)
from tests.memory.test_prover_death_routes import Event, Prover, _manager, _session
from tests.memory.test_memory_errors import _step
from tests.fill.test_fill_end_record import _register
from tests.fill.test_fill_memory import NONE, STORE, _CriticalGone, _DyingSess, _until
from tests.memory.test_memory_error_scope import _two_clients


TEXT = "theory T imports Main begin\nend\n"


FILL_TEXT = 'theory T imports Main begin\nlemma "True" sorry\nend\n'


# --- a load whose prover dies -------------------------------------------------------------------
def _fail_load(s: Any, world: W.World, whole: bool) -> Any:
    def load(*_a: Any, **_k: Any) -> Any:
        if whole:  # the real whole-document load resets first: a new prover, the pid forgotten
            strict_steps.reset_document(s, "the load's reset", unrun_safe=True)
        world.cur.die(1, (W.ROS, W.FTR))  # Poly/ML at its cap: its lines, then exit 1
        s.last_chunk_report = {
            "report": {
                "success": False,
                "timed_out": False,
                "commands": [
                    {
                        "i": 0,
                        "line": 1,
                        "kind": "lemma",
                        "status": "failed",
                        "messages": [{"sev": "error", "text": "Interrupt"}],
                    }
                ],
            },
            "execution_time": 3.0,
        }
        return SmallStepExecuteResult(
            success=False, output="", subgoals=[], execution_time=3.0, error="Interrupt"
        )

    return load


@pytest.mark.parametrize("whole", [False, True], ids=["sync_load", "whole_load"])
def test_a_load_whose_prover_died_of_memory_is_discarded_not_reset(
    api: Any, monkeypatch: Any, whole: bool
) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.load_document = _fail_load(s, world, whole)  # type: ignore[method-assign]
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "discarded", body
    assert uuid.UUID(W.SID) not in sm._lru, "the dead prover's session is discarded"  # pylint: disable=protected-access


def test_the_fill_posts_load_whose_prover_died_of_memory_is_discarded(
    api: Any, monkeypatch: Any
) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.load_document = _fail_load(s, world, False)  # type: ignore[method-assign]
    r = api(sm).post(f"{W.U}/fill_sorries", json={"text": FILL_TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 503 and body["state"] == "discarded", body


def _killed_load(s: Any, world: W.World, commands: List[Any]) -> Any:
    def load(*_a: Any, **_k: Any) -> Any:
        world.cur.die(137)  # killed by signal 9 during the load
        s.last_chunk_report = {
            "report": {"success": True, "timed_out": False, "commands": commands},
            "execution_time": 0.3,
        }
        return SmallStepExecuteResult(success=True, output="", subgoals=[], execution_time=0.3)

    return load


def test_strict_a_load_whose_prover_was_killed_is_told_as_a_kill(
    api: Any, monkeypatch: Any
) -> None:
    """Strict mode: the after-load check would fail on the corpse and reset the document; the
    hooks find the kill first, and a bare kill is a death (rule B), never a strict refusal."""
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.load_document = _killed_load(
        s,
        world,
        [  # type: ignore[method-assign]
            {"i": 0, "line": 1, "kind": "theory", "status": "ok", "messages": []}
        ],
    )
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 200 and body["error_kind"] == "prover_died", body
    assert body["state"] == "discarded" and body["killed_by"] == "signal_9", body
    assert uuid.UUID(W.SID) not in sm._lru  # pylint: disable=protected-access


def test_strict_the_fill_posts_load_whose_prover_was_killed_is_told_as_a_kill(
    api: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.load_document = _killed_load(
        s,
        world,
        [  # type: ignore[method-assign]
            {"i": 0, "line": 1, "kind": "theory", "status": "ok", "messages": []},
            {"i": 1, "line": 2, "kind": "sorry", "status": "ok", "messages": []},
        ],
    )
    r = api(sm).post(f"{W.U}/fill_sorries", json={"text": FILL_TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 404 and body["error"] == "session_gone", body
    assert body["state"] == "discarded" and body["killed_by"] == "signal_9", body


# --- the poisoned discard -----------------------------------------------------------------------
@pytest.mark.parametrize("stop_rc", [0, 137], ids=["stop_rc0", "stop_rc137"])
def test_a_poisoned_step_says_session_poisoned(api: Any, monkeypatch: Any, stop_rc: int) -> None:
    """A Py4J network error: the hooks discard the session at once (IPS's own stop of its
    prover), and the step says ``session_poisoned``, never a prover death."""
    world = W.World()
    world.stop_rc = stop_rc
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def poisoned(*_a: Any, **_k: Any) -> Any:
        s.poisoned = True  # backend_waits.call_backend on a Py4JNetworkError
        raise SessionPoisoned("Py4J network error")

    s.execute_command = poisoned  # type: ignore[method-assign]
    r = api(sm).post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 200 and body.get("error_kind") == "session_poisoned", body


def test_a_load_whose_reset_failed_says_why(api: Any, monkeypatch: Any) -> None:
    """A whole-document load resets first; the old prover stops and the JVM fails to start the
    new one (``call_backend`` makes the JVM's exception a ``BackendError``): no prover runs, so the
    answer is a prover death that names the failed start, never "state unknown"."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def reset() -> None:
        world.cur.die(0)
        raise BackendError(
            "the backend failed: Session_Manager: the new session could not start (Out of memory)"
        )

    world.reset = reset  # type: ignore[method-assign]
    from server.app.smallstep.session import _Isabelle_Session  # noqa: PLC0415

    s.backend_used = True  # a used backend: the load resets first
    s.load_document = _Isabelle_Session.load_document.__get__(s)  # the real load: it resets first
    body = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE).json()
    assert body.get("error_kind") == "prover_died", body
    assert "did not start" in body["error"] and "Out of memory" in body["error"], body
    assert (body["state"], body["retry"], body["memory_cause"]) == (
        "discarded",
        "new_session",
        "unknown",
    ), body


def test_a_chunk_whose_rollback_failed_says_session_poisoned(api: Any, monkeypatch: Any) -> None:
    """A known limit: a chunk whose prover printed Poly/ML's line, lived, and whose rollback then
    failed answers ``session_poisoned``; the memory line is not named."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def chunk(*_a: Any, **_k: Any) -> Any:
        world.cur.lines.append((time.time(), W.ROS))  # Poly/ML's line; the prover recovers
        return {
            "report": {
                "success": False,
                "timed_out": False,
                "state_unknown": True,
                "error": "rollback failed",
                "commands": [
                    {
                        "i": 0,
                        "line": 1,
                        "kind": "by",
                        "status": "failed",
                        "messages": [{"sev": "error", "text": "Failed"}],
                    }
                ],
            },
            "execution_time": 0.1,
        }

    s.verify_chunk = chunk  # type: ignore[method-assign]
    r = api(sm).post(f"{W.U}/verify_chunk", json={"chunk": "by auto"}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 200 and body.get("error_kind") == "session_poisoned", body


# --- the judge's fields -------------------------------------------------------------------------
@pytest.mark.parametrize("route", ["step", "state"])
def test_a_bare_kills_fields_reach_the_caller(api: Any, monkeypatch: Any, route: str) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def step(*_a: Any, **_k: Any) -> Any:
        world.cur.die(137)
        return SmallStepExecuteResult(success=True, output="", subgoals=[], execution_time=0.1)

    s.execute_command = step  # type: ignore[method-assign]
    client = api(sm)
    if route == "step":
        body = client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    else:
        world.cur.die(137)
        body = client.get(f"{W.U}/state", headers=W.LEASE).json()
    assert body.get("killed_by") == "signal_9" and body.get("memory_cause") == "unknown", body


def test_a_discard_that_raises_still_answers_the_judged_death(api: Any, monkeypatch: Any) -> None:
    """The discard of a dead prover's session raises: the call still answers its judged death,
    not the 404 of a session the server never knew (``memory_hooks.ended``)."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def step(*_a: Any, **_k: Any) -> Any:
        world.cur.die(137)
        return SmallStepExecuteResult(success=True, output="", subgoals=[], execution_time=0.1)

    def discard(*_a: Any, **_k: Any) -> bool:
        raise RuntimeError("the close failed")

    s.execute_command = step  # type: ignore[method-assign]
    sm.discard_dead = discard  # type: ignore[method-assign]
    r = api(sm).post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 200 and body.get("error_kind") == "prover_died", body
    assert body.get("killed_by") == "signal_9" and body.get("call_ran") is True, body


def test_an_unreadable_record_is_said_as_a_field(api: Any, monkeypatch: Any) -> None:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def step(*_a: Any, **_k: Any) -> Any:
        world.cur.die(137)
        world.readable = False
        return SmallStepExecuteResult(success=True, output="", subgoals=[], execution_time=0.1)

    s.execute_command = step  # type: ignore[method-assign]
    body = api(sm).post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    assert body.get("memory_record") == "unreadable", body


# --- a death found before the call ran ----------------------------------------------------------
@pytest.mark.parametrize("route", ["state", "step"])
def test_a_kept_runs_memory_death_found_before_the_call(
    api: Any, monkeypatch: Any, route: str
) -> None:
    """A kept run reached its cap and Poly/ML exited between calls, its lines printed after the
    prover's start: the death's own memory exit decides (the prover's life), and the answer says
    the call did not run, naming no text of it."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.background_since = time.time()  # a kept run (an incremental PUT …/document that timed out)
    time.sleep(0.005)
    t = time.time()
    assert t > s.prover.prover_end_state.started_at  # the lines come after the prover's start
    world.cur.lines = [(t, W.ROS), (t, W.FTR)]
    world.cur.alive, world.cur.rc = False, 1
    time.sleep(0.005)
    called: List[int] = []
    s.execute_command = lambda *a, **k: called.append(1)  # type: ignore[method-assign]
    client = api(sm)
    r = (
        client.get(f"{W.U}/state", headers=W.LEASE)
        if route == "state"
        else client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)
    )
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["call_ran"] is False and body["memory_cause"] == "poly_ml_out_of_store", body
    first = (body.get("detail") or "").split(";")[0]
    assert "did not run" in first and "ran out of memory" not in first, body
    assert W.FTR in body["detail"] and not called, body


# --- the cost of a read route -------------------------------------------------------------------
@pytest.mark.parametrize("pid_known", [True, False], ids=["pid_known", "pid_unknown"])
def test_count_side_reads_of_one_get_state(api: Any, monkeypatch: Any, pid_known: bool) -> None:
    """A read route's death check reads no heap and no JVM record of a living prover; it reads
    the cgroup's OOM-kill count at most twice (the sightings at the call's start and end)."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    oom = {"n": 0}

    def oom_kills() -> int:
        oom["n"] += 1
        return 0

    sm.memory.oom_kills = oom_kills  # type: ignore[method-assign]
    s = W.make_session(sm, world, pid_known=pid_known)
    world.ml_pid = lambda: ""  # type: ignore[method-assign]  # the pid stays unknown (if it was)
    s.get_proof_state = lambda *a, **k: ProofState(  # type: ignore[method-assign]
        subgoals=["True"], proof_finished=False, current_theory="T"
    )
    world.calls.clear()
    client = api(sm)
    n = 20
    for _ in range(n):
        r = client.get(f"{W.U}/state", headers=W.LEASE)
        assert r.status_code == 200, r.json()
    per = {k: v / n for k, v in sorted(world.calls.items())}
    assert not {
        "ml_heap",
        "ml_pid",
        "session_phase",
        "prover_return_code",
        "store_lines_since",
    } & set(per), per
    assert oom["n"] / n <= 2, oom  # the sightings at the call's start and end (pid known)


# --- the window of a call's own lines -----------------------------------------------------------
class _Line(str):
    """One of Poly/ML's lines with its own time, as the JVM gives it."""

    at: float = 0.0


def _line(text: str, at: float) -> _Line:
    got = _Line(text)
    got.at = at
    return got


class _LivingSess:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)

    def __init__(self, lines: List[_Line]) -> None:
        self.session_id = uuid.uuid4()
        self.prover_end_state = ProverEndState(started_at=0.0)
        self.lines = lines

    def store_lines_since(self, since: float) -> List[_Line]:
        return [ln for ln in self.lines if ln.at >= since]


def test_a_line_printed_while_the_call_waited_is_not_the_calls() -> None:
    waited = _line(W.ROS, time.time() - 5.0)  # printed while the call waited for the lock
    sess = _LivingSess([waited])
    before = time.time()
    memory_hooks.run_with_memory_hooks(lambda: None, sess, object())
    began = memory_hooks.window(sess)
    assert began is not None and began >= before
    assert read_store(sess, began).line is None  # not this call's
    sess.lines.append(_line(W.ROS, time.time() + 1.0))  # printed during the call
    assert read_store(sess, began).line == W.ROS


# --- the theory entry's timed-out header --------------------------------------------------------
TIMED = (
    "theory header failed: Command timed out after 1000 ms (still running) — rolled back, "
    "the document is unchanged; retry with a larger timeout"
)


NOT_TIMED = 'theory header failed: Bad theory import "Big": its ML timed out while loading'


def _header_fails(api: Any, monkeypatch: Any, text: str, flag: bool) -> Any:
    from server.app.api.v1.routes import execution  # noqa: PLC0415

    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def enter(*_a: Any, **_k: Any) -> Any:
        err = SessionError(error=text, execution_time=0.0)
        err.timed_out = flag  # the header step's own flag (import_coverage.header_failure)
        raise err

    s.enter_thy = enter  # type: ignore[method-assign]
    s.theories = ["Main"]
    monkeypatch.setattr(execution, "uncovered_imports", lambda *_a, **_k: [])
    return api(sm).post(
        f"{W.U}/enter_theory/T", json={"imports": ["Main"], "timeout": 1}, headers=W.LEASE
    )


def test_the_theory_entrys_header_that_timed_out_answers_504_with_the_memory_facts(
    api: Any, monkeypatch: Any
) -> None:
    """A header step whose own budget expired: no 500 ``session_error``; the step was rolled
    back, a larger timeout may help, and the answer carries the facts every timed-out answer
    carries (``memory_state``, ``heap_mb``, ``probe_age_s``)."""
    r = _header_fails(api, monkeypatch, TIMED, True)
    body = r.json()
    assert r.status_code == 504 and body["error"] == "header_timed_out", body
    assert body["retry"] == "larger_timeout" and body["state"] == "rolled_back", body
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(body), body


def test_a_header_error_that_only_says_timed_out_is_the_clients_input(
    api: Any, monkeypatch: Any
) -> None:
    r = _header_fails(api, monkeypatch, NOT_TIMED, False)
    body = r.json()
    assert r.status_code == 422 and body.get("retry") == "change_input", body


def test_a_loads_header_that_timed_out_answers_504_with_the_memory_facts(
    api: Any, monkeypatch: Any
) -> None:
    """A whole-document load reset the document, then its header's own budget expired."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def load(*_a: Any, **_k: Any) -> Any:  # what the session raises: the route answers it
        err = SessionError(error=TIMED, execution_time=0.0)
        err.timed_out = True
        raise err

    s.load_document = load  # type: ignore[method-assign]
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 504 and body["state"] == "reset", body
    assert body["retry"] == "larger_timeout", body
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(body), body


# --- one death, one verdict ------------------------------------------------------------------
def test_a_death_found_before_the_call_is_judged_once(api: Any, monkeypatch: Any) -> None:
    """The prover printed "Run out of store" and was killed by signal 9 with no OOM-kill count to
    compare; Isabelle delivered the line late, stamped after the next call began. That call found
    the prover dead before it ran (no line of its own); the discard tells the same end from the
    same verdict, so the call's answer and the next 404 name one cause."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)  # no OOM-kill count (cgroup v1, or unreadable)
    W.make_session(sm, world)
    world.cur.die(137)
    world.cur.lines.append((time.time() + 0.5, W.ROS))  # delivered after the phase, stamped late
    client = api(sm)
    body = client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert body.get("call_ran") is False, body
    assert body.get("memory_cause") == nxt.get("memory_cause"), (body, nxt)


def test_a_line_delivered_after_the_call_began_gives_one_verdict(
    api: Any, monkeypatch: Any
) -> None:
    """The same with the line arriving through Isabelle's dispatcher thread after the end was read
    (``World.late_lines``): the call and the next call's 404 give one verdict."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.execute_command = lambda *a, **k: SmallStepExecuteResult(  # type: ignore[method-assign]
        success=True, output="", subgoals=[], execution_time=0.1
    )
    client = api(sm)
    assert (
        client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()[
            "success"
        ]
        is True
    )
    world.cur.alive, world.cur.rc = False, 137
    world.late_lines, world.late_delay = [W.ROS], 0.0
    body = client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert body.get("memory_cause") == nxt.get("memory_cause"), (body, nxt)


# --- the judge's fields are facts of the record ----------------------------------------------
def test_a_line_in_the_call_then_a_kill_names_the_kill(api: Any, monkeypatch: Any) -> None:
    """Poly/ML printed "Run out of store" during the call and the prover was then killed by
    signal 9: a memory death by the call's own line, and ``killed_by: signal_9``, the record's
    return code."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)

    def step(*_a: Any, **_k: Any) -> Any:
        world.cur.die(137, lines=(W.ROS,))
        return SmallStepExecuteResult(
            success=False, output="", subgoals=[], execution_time=0.1, error="Interrupt"
        )

    s.execute_command = step  # type: ignore[method-assign]
    body = api(sm).post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    assert body.get("error") == "memory_pressure", body
    assert (body.get("killed_by"), body.get("memory_cause")) == (
        "signal_9",
        "poly_ml_out_of_store",
    ), body


NO_WALK_ROUTES = {
    "step": ("post", "/commands", {"command": "by auto"}),
    "chunk": ("post", "/verify_chunk", {"chunk": "lemma x: True by simp"}),
    "load": ("put", "/document", {"text": TEXT}),
}


@pytest.mark.parametrize("route", sorted(NO_WALK_ROUTES))
def test_a_death_200_says_no_walk_ran(api: Any, monkeypatch: Any, route: str) -> None:
    """A death 200 (step, chunk, document load): no check of the text ran, so ``used_sorry``,
    ``oracles`` and ``failed_proofs`` are null, as in every answer where no walk ran."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)

    def dies(*_a: Any, **_k: Any) -> Any:
        world.cur.die(137)  # a bare kill: the 200 prover_died
        return SmallStepExecuteResult(
            success=False, output="", subgoals=[], execution_time=0.1, error="the prover has ended"
        )

    s.execute_command = s.verify_chunk = s.load_document = dies  # type: ignore[method-assign]
    verb, path, payload = NO_WALK_ROUTES[route]
    r = getattr(api(sm), verb)(f"{W.U}{path}", json=payload, headers=W.LEASE)
    out = r.json()
    assert r.status_code == 200 and out.get("error_kind") == "prover_died", out
    assert (out.get("used_sorry"), out.get("oracles"), out.get("failed_proofs")) == (
        None,
        None,
        None,
    ), out


# A prover's death is told from its own records (``docs/MEMORY.md``, "A prover's death").
#
# When a call finds its prover dead and Poly/ML printed no out-of-store line since the call began,
# the server reads Isabelle's record of how the prover ended (the return code of its ``Terminated``
# phase), before the session is discarded:
#
# - 137 (killed by signal 9) with the cgroup's OOM-kill count risen since the prover was last seen
#   alive: a memory error, 503 ``memory_pressure``, ``state: discarded``, ``retry: unknown``,
#   ``memory_scope: container``; a fill job whose prover it was ends ``stopped_by: memory_error``
#   and its final check's cause is ``memory_error``;
# - 137 with no such rise (the common procedure of supervisors): a death,
#   ``prover_died`` (or 404 ``session_gone``), ``killed_by: signal_9``, ``memory_cause: unknown``,
#   and words that say the server cannot tell who sent the signal; a fill job ends
#   ``session_lost``;
# - any other code: ``prover_died``, with Isabelle's return code and its words;
# - the code unreadable: ``prover_died``, saying that the server could not read how it ended.
#
# The discard's ``why`` (the next call's 404 ``session_gone``) carries the same cause.

KILLED = (137, "Return code: 137 (KILL SIGNAL)")


ERROR_END = (1, "Return code: 1 (ERROR)")


def _dead(
    tmp_path: Any,
    monkeypatch: Any,
    tier: str = "ok",
    end: Optional[Tuple[int, str]] = KILLED,
    lines: Optional[List[str]] = None,
) -> Any:
    """A session whose prover is gone (its pid known, no process), with ``end`` as Isabelle's
    record of its end and ``lines`` as Poly/ML's out-of-store lines."""
    from server.app.core import procfs  # noqa: PLC0415

    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc-empty"))
    (tmp_path / "proc-empty").mkdir(exist_ok=True)
    s, _other, mgr = _two_clients(tier)
    s.prover.record_pid("999")
    s.prover.record_heap("size_heap=1")
    s.prover.store_lines_since = lambda since: list(lines or [])  # type: ignore[method-assign]
    s.prover.prover_end = lambda: end  # type: ignore[method-assign]
    return s, mgr


HEDGED = "cannot tell who sent it"


@pytest.mark.parametrize("tier", ["ok", "critical"])
def test_a_bare_kill_is_a_death_whose_sender_is_unknown(api, tmp_path, monkeypatch, tier):
    """No kernel record of an OOM kill: a death, at any tier (the tier is no record of a kill)."""
    s, mgr = _dead(tmp_path, monkeypatch, tier)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 200 and body["error_kind"] == "prover_died", body
    assert body["state"] == "discarded" and body["retry"] == "new_session", body
    assert body["killed_by"] == "signal_9" and body["memory_cause"] == "unknown", body
    assert HEDGED in body["error"] and "Return code: 137 (KILL SIGNAL)" in body["error"], body
    assert "OOM killer does" not in body["error"] and body.get("memory_scope") is None, body
    assert mgr.discarded == [SID]


def test_a_kill_after_which_the_oom_kill_count_rose_is_the_containers(api, tmp_path, monkeypatch):
    s, mgr = _dead(tmp_path, monkeypatch, "ok")
    s.prover.prover_end_state.seen_alive(4)  # the count when the prover was last seen alive
    mgr.memory.oom_kills = lambda: 5  # the kernel counted a kill since
    body = _step(api(mgr)).json()
    assert body["error"] == "memory_pressure" and body["memory_scope"] == "container", body
    assert body["memory_cause"] == "kernel_oom_kill" and body["killed_by"] == "signal_9", body


def test_another_return_code_is_prover_died_with_isabelles_words(api, tmp_path, monkeypatch):
    _s, mgr = _dead(tmp_path, monkeypatch, "ok", end=ERROR_END)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 200 and body["error_kind"] == "prover_died", body
    assert "Return code: 1 (ERROR)" in body["error"] and "memory" not in body["error"], body
    assert body["state"] == "discarded", body


def test_an_unreadable_end_says_so(api, tmp_path, monkeypatch):
    _s, mgr = _dead(tmp_path, monkeypatch, "ok", end=None)
    body = _step(api(mgr)).json()
    assert body["error_kind"] == "prover_died", body
    assert "the server could not read how the prover ended" in body["error"], body


def test_poly_mls_exit_line_decides_its_own_exit(api, tmp_path, monkeypatch):
    """The prover died before the call (found by the pre-check): Poly/ML's memory exit over the
    prover's life, followed by its own exit code 1, is a memory death."""
    exit_line = "Failed to recover - exiting"
    _s, mgr = _dead(tmp_path, monkeypatch, "ok", end=ERROR_END, lines=[STORE, exit_line])
    body = _step(api(mgr)).json()
    assert body["error"] == "memory_pressure" and exit_line in body["detail"], body
    assert "signal 9" not in body["detail"] and body["memory_scope"] == "prover_cap", body


def test_poly_mls_exit_words_and_a_kill_are_a_kill(api, tmp_path, monkeypatch):
    """Poly/ML's exit words followed by a kill by signal 9 are not Poly/ML's memory exit (it ends
    with code 1): words a theory's own ML printed in the permissive mode, then a kill."""
    _s, mgr = _dead(tmp_path, monkeypatch, "ok", lines=[STORE, "Failed to recover - exiting"])
    body = _step(api(mgr)).json()
    assert body["error_kind"] == "prover_died" and body["killed_by"] == "signal_9", body


@pytest.mark.parametrize("route", ["chunk", "document"])
def test_the_chunk_and_the_document_load_answer_the_same(api, tmp_path, monkeypatch, route):
    _s, mgr = _dead(tmp_path, monkeypatch, "ok")
    client = api(mgr)
    if route == "chunk":
        r = client.post(
            f"/api/v1/sessions/{SID}/verify_chunk", json={"chunk": "by auto"}, headers=LEASE
        )
    else:
        r = client.put(
            f"/api/v1/sessions/{SID}/document",
            json={"text": "theory T imports Main begin\nend\n"},
            headers=LEASE,
        )
    body = r.json()
    assert r.status_code == 200 and body["error_kind"] == "prover_died", body
    assert body["state"] == "discarded" and body["killed_by"] == "signal_9", body
    assert "killed by signal 9" in body["error"] and HEDGED in body["error"], body


# --- the session's end and the discard's why -----------------------------------------------------


class _Raw:
    def __init__(self, rc: Any, fail: bool = False) -> None:
        self.rc, self.fail = rc, fail
        self.asked: List[int] = []

    def prover_return_code(self, wait_ms: int) -> int:
        self.asked.append(wait_ms)
        if self.fail:
            raise RuntimeError("Py4J gone")
        return self.rc

    def return_code_text(self, rc: int) -> str:
        return f"Return code: {rc} (KILL SIGNAL)" if rc == 137 else f"Return code: {rc}"


def _with_raw(raw: Any) -> Any:
    from server.app.memory.session_memory import ProverMemory  # noqa: PLC0415

    s = SimpleNamespace(status=None)  # a session stand-in, with its prover's memory
    s.prover = ProverMemory(s)
    s.backend = type("B", (), {"raw": raw})()
    return s


def test_the_end_is_isabelles_return_code_and_words():
    from server.app.memory import session_memory  # noqa: PLC0415

    raw = _Raw(137)
    assert _with_raw(raw).prover.prover_end() == KILLED
    assert raw.asked == [session_memory.END_WAIT_MS]  # the JVM waits for the Terminated phase


@pytest.mark.parametrize("raw", [_Raw(-1), _Raw(137, fail=True)], ids=["running", "unreadable"])
def test_no_end_while_running_or_unreadable(raw):
    assert _with_raw(raw).prover.prover_end() is None


def test_the_discard_without_a_call_reads_the_end_and_says_why():
    """The sweep finds an idle session's prover gone: the discard reads the end itself, before
    the close, and its why names the kill; a bare kill is no memory end of its fill job."""
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415

    sm = SessionManager()
    s = tir._session(sm)  # pylint: disable=protected-access
    s.prover.prover_end = lambda: KILLED  # type: ignore[attr-defined]
    job = type(
        "J",
        (),
        {
            "status": "running",
            "session_id": str(s.session_id),
            "stopped_by": None,
            "error": None,
            "own_memory_error": None,
            "task": None,
            "cancelled": False,
            "memory_scope": None,
        },
    )()
    sm.fill._jobs[str(s.session_id)] = job  # pylint: disable=protected-access
    sm.fill.fill_status = lambda sid: None  # type: ignore[method-assign]
    assert sm.discard_dead(s.session_id, idle_only=True)
    why = str(sm.missing(s.session_id))
    assert "killed by signal 9" in why and HEDGED in why, why
    assert job.stopped_by != StoppedBy.MEMORY_ERROR and not job.own_memory_error, vars(job)


def test_the_death_record_is_read_before_the_discard(monkeypatch):
    """The hooks read the dead prover's records (its end, then the lines), then discard, and
    raise the judged answer; the backend call is skipped."""
    from server.app.errors import ProverEnded  # noqa: PLC0415

    order: List[str] = []

    class _Sess:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)
        session_id = uuid.uuid4()
        prover_end_state = ProverEndState()

        def prover_end(self) -> Any:
            order.append("end")
            return KILLED

        def store_lines_since(self, since: float) -> List[str]:
            order.append("lines")
            return []

    class _Mgr:
        gateway = None  # the pool's gateway JVM: none in this fake

        def discard_dead(self, sid: Any, reason: str = "prover_died") -> bool:
            order.append("discard")
            return True

    sess = _Sess()
    monkeypatch.setattr(memory_hooks, "prover_dead", lambda s: True)
    with pytest.raises(ProverEnded) as got:
        memory_hooks.run_with_memory_hooks(lambda: order.append("ran"), sess, _Mgr())
    assert order == ["end", "lines", "discard"], order
    assert got.value.verdict.killed and not got.value.verdict.memory  # a bare kill


def test_the_death_record_words():
    from server.app.memory.prover_judge import Facts, Trigger, judge  # noqa: PLC0415
    from server.app.memory.prover_records import PolyLine, Record  # noqa: PLC0415

    killed = judge(
        Record(rc=137, rc_text=KILLED[1], oom_before=1, oom_after=2), Trigger("a step"), Facts("ok")
    )
    assert killed.killed and killed.memory
    assert killed.cause == (
        "the prover was killed by signal 9, and the kernel's OOM-kill count in "
        "this container rose since the prover was last seen alive (Isabelle: "
        "Return code: 137 (KILL SIGNAL))"
    )
    bare = judge(Record(rc=137, rc_text=KILLED[1]), Trigger("a step"), Facts("ok"))
    assert bare.killed and not bare.memory and HEDGED in bare.cause
    other = judge(Record(rc=2, rc_text="Return code: 2 (FAILURE)"), Trigger("a step"), Facts("ok"))
    assert not other.memory and "Return code: 2 (FAILURE)" in other.detail
    assert "(error_kind prover_died" in other.why
    unread = judge(Record(), Trigger("a step"), Facts("ok"))
    assert not unread.memory and "could not read how the prover ended" in unread.detail
    line = judge(
        Record(rc=137, lines=(PolyLine(STORE, None),)), Trigger("a step", since=1.0), Facts("ok")
    )
    assert line.memory and not line.killed and line.cause == STORE


# --- the fill job ---------------------------------------------------------------------------------


class _KilledSess(_DyingSess):
    """Its prover is killed by signal 9 in the operation that sets ``dying``: no out-of-store
    line, Isabelle's return code 137."""

    def store_lines_since(self, since: float) -> List[str]:
        self.since.append(since)
        return []

    def prover_end(self) -> Any:
        return KILLED if self.dying else None


@pytest.mark.parametrize("oom", [False, True], ids=["bare_kill", "oom_kill"])
def test_a_fill_step_whose_prover_is_killed_ends_the_job_by_the_kill_rule(monkeypatch, oom):
    real = memory_hooks.check_prover_dead
    monkeypatch.setattr(
        memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "dying", False)) or real(s)
    )

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 2:
            s.dying = True
        return NONE

    sess = _KilledSess(
        {(0, "by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=hammer,
    )

    async def go() -> Any:
        mgr = _CriticalGone()
        counts = {"n": 0}

        def oom_kills() -> int:  # the kernel counts its kill when the step's prover dies
            return counts["n"] + int(oom and bool(getattr(sess, "dying", False)))

        mgr.memory.oom_kills = oom_kills  # type: ignore[attr-defined]
        _register(mgr, sess)
        sess.prover.prover_end_state.seen_alive(
            0
        )  # a sighting before the job: the kill rule's baseline
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr

    mgr = asyncio.run(go())
    record = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    word = "memory_error" if oom else "session_lost"
    assert record["stopped_by"] == word, record
    assert record["final_check"]["cause"] == word, record
    assert "killed by signal 9" in record["error"], record
    assert (HEDGED in record["error"]) is not oom, record


def _fill_post(monkeypatch: Any, end: Any) -> Any:
    class _Dying(tfr._Session):  # pylint: disable=protected-access
        dying = False

        def load_document(self, *a: Any, **k: Any) -> Any:
            out = super().load_document(*a, **k)
            self.dying = True
            return out

        def store_lines_since(self, since: float) -> List[str]:
            return []

        def prover_end(self) -> Any:
            return end if self.dying else None

    real = memory_hooks.check_prover_dead
    monkeypatch.setattr(
        memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "dying", False)) or real(s)
    )
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    mgr = tfr._Manager(_Dying())  # pylint: disable=protected-access
    mgr._lock, mgr._lru = threading.Lock(), {}  # pylint: disable=protected-access
    app.dependency_overrides[get_session_manager] = (lambda m: lambda: m)(mgr)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            return client.post(
                f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                json={"text": tfr.TEXT},
                headers=tfr.LEASE,
            ), mgr
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved


def test_the_fill_post_whose_prover_is_killed_answers_the_death(monkeypatch):
    r, mgr = _fill_post(monkeypatch, KILLED)
    body: Dict[str, Any] = r.json()
    assert r.status_code == 404 and body["error"] == "session_gone", body
    assert body["state"] == "discarded" and "killed by signal 9" in body["detail"], body
    assert body["killed_by"] == "signal_9" and body["memory_cause"] == "unknown", body
    assert mgr.fill.fill_job(tfr.SID) is None


def test_the_fill_post_whose_prover_died_otherwise_says_how(monkeypatch):
    r, _mgr = _fill_post(monkeypatch, (2, "Return code: 2 (FAILURE)"))
    body = r.json()
    assert r.status_code == 404 and body["error"] == "session_gone", body  # the 404 shape
    assert body["state"] == "discarded" and body["retry"] == "new_session", body
    assert "Return code: 2 (FAILURE)" in body["detail"], body


# The prover-end state's organisation (CLAUDE.md, "Code organisation"): every session keeps its
# prover's end state as a required typed field, so a session without it is refused, never served a
# throwaway state; a gateway end marks a fill job through the one place that reads the job's
# record (``sessions.reap.ended_job``), with no cross-reference of the fill mixin on the manager's
# helpers.


class _NoState:
    """A session fake that keeps no prover end state."""

    session_id = uuid.uuid4()


class _Mgr:
    gateway = None  # the pool's gateway JVM: none in this fake

    def __init__(self) -> None:
        self.discarded: List[Any] = []

    def discard_dead(self, sid: Any, reason: str = "prover_died") -> bool:
        self.discarded.append(sid)
        return True


def test_a_session_without_its_prover_state_is_refused() -> None:
    with pytest.raises(AttributeError):
        memory_hooks.run_with_memory_hooks(lambda: "x", _NoState(), _Mgr())
    with pytest.raises(AttributeError):
        memory_hooks.window(_NoState())


def test_the_helpers_declare_no_fill_cross_reference() -> None:
    assert "mark_job_memory_error" not in vars(SessionManager).get("__annotations__", {})


# A server-built theory header that failed (``docs/MEMORY.md``, "A memory error"): the theory
# entry (``POST …/enter_theory`` with ``imports``) and the document load with ``imports`` answer it
# alike, from one function. Poly/ML's out-of-store line since the call began makes it the memory
# error (503 ``memory_pressure``); else Isabelle's refusal (422 ``header_failed``, ``change_input``)
# or the header step's own timeout (504 ``header_timed_out``, ``larger_timeout``, with the memory
# facts every timed-out answer carries); an unreadable record is said so. Only ``state`` differs:
# the load reset the document before its header (``reset``), the entry rolled its header back.
#
# Both routes run the session's real code down to ``enter_thy``, whose server-built header step
# fails here as the real one raises it (``import_coverage.header_failure``).

REFUSED = 'theory header failed: Bad theory import "Nope"'


CASES = {  # name: (header text, its own timed_out flag, Poly/ML's line printed, record readable)
    "memory_line": (REFUSED, False, True, True),
    "memory_line_timed_out": (TIMED, True, True, True),
    "refused": (REFUSED, False, False, True),
    "timed_out": (TIMED, True, False, True),
    "unreadable": (REFUSED, False, False, False),
}


WANT = {
    "memory_line": (503, "memory_pressure", "unknown"),
    "memory_line_timed_out": (503, "memory_pressure", "unknown"),
    "refused": (422, "header_failed", "change_input"),
    "timed_out": (504, "header_timed_out", "larger_timeout"),
    "unreadable": (422, "header_failed", "change_input"),
}


def _err(text: str, flag: bool) -> SessionError:
    err = SessionError(error=text, execution_time=0.0)  # as import_coverage.header_failure
    err.timed_out = flag
    return err


def _answer(api: Any, monkeypatch: Any, route: str, case: str) -> Any:  # noqa: F811
    from server.app.api.v1.routes import execution  # noqa: PLC0415
    from server.app.smallstep.session import _Isabelle_Session  # noqa: PLC0415

    text, flag, line, readable = CASES[case]
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def header_step_fails(*_a: Any, **_k: Any) -> Any:
        if line:
            world.cur.lines.append((time.time(), W.ROS))  # Poly/ML's line; the prover lives
        raise _err(text, flag)

    if not readable:
        s.prover.store_lines_since = lambda *_a, **_k: None  # type: ignore[method-assign,assignment]
    s.theories = ["Main"]
    s.enter_thy = header_step_fails  # type: ignore[method-assign]
    monkeypatch.setattr(execution, "uncovered_imports", lambda *_a, **_k: [])
    if route == "entry":
        return api(sm).post(
            f"{W.U}/enter_theory/T", json={"imports": ["Main"], "timeout": 1}, headers=W.LEASE
        )
    s.load_document = _Isabelle_Session.load_document.__get__(s)  # resets, then enter_thy
    return api(sm).put(
        f"{W.U}/document",
        json={"text": "lemma x: True\n  by simp\n", "thy_name": "T", "imports": ["Main"]},
        headers=W.LEASE,
    )


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_theory_entrys_header_failure(api: Any, monkeypatch: Any, case: str) -> None:  # noqa: F811
    r = _answer(api, monkeypatch, "entry", case)
    body = r.json()
    assert (r.status_code, body["error"], body["retry"]) == WANT[case], body
    if WANT[case][0] == 503:
        assert body["state"] == "rolled_back", body


@pytest.mark.parametrize("case", ["refused", "timed_out"])
def test_the_document_loads_header_failure(api: Any, monkeypatch: Any, case: str) -> None:  # noqa: F811
    r = _answer(api, monkeypatch, "load", case)
    body = r.json()
    assert (r.status_code, body["error"], body["retry"]) == WANT[case], body
    assert body["state"] == "reset", body
    if case == "timed_out":
        assert {"memory_state", "heap_mb", "probe_age_s"} <= set(body), body


@pytest.mark.parametrize("case", ["memory_line", "memory_line_timed_out", "unreadable"])
def test_the_document_loads_header_reads_poly_mls_record(
    api: Any,
    monkeypatch: Any,  # noqa: F811
    case: str,
) -> None:
    """The same table as the theory entry's: the load's header reads Poly/ML's record too."""
    r = _answer(api, monkeypatch, "load", case)
    body = r.json()
    assert (r.status_code, body["error"], body["retry"]) == WANT[case], body
    assert body["state"] == "reset", body
    if case == "unreadable":
        assert "could not read the prover's memory record" in body["detail"], body
