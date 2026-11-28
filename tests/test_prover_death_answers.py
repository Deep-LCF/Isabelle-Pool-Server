"""The answer a call gets when its prover ends (``docs/MEMORY.md``, "A prover's death"), on the
fake JVM of ``tests/prover_world.py``:

- detection stays in the memory hooks, right around the backend call: a load whose prover died of
  memory is discarded, not reset; in the strict mode a kill during a load is told as the kill,
  not as a failed check; a Py4J network error still says ``session_poisoned``;
- the judge's fields reach the caller on every shape (``killed_by``, ``memory_cause``,
  ``memory_record``, ``call_ran``);
- a death found before the call ran names no text of the call;
- a read route on a living prover reads no heap and no JVM record;
- the window of a call's own Poly/ML lines starts inside its operation."""
from __future__ import annotations

import functools

import time
import uuid
from typing import Any, List

import pytest

from server.app.core.config import Server
from server.app.errors import BackendError, SessionError, SessionPoisoned
from server.app.memory import memory_hooks
from server.app.memory.prover_records import ProverEndState, read_store
from server.app.smallstep.internal_models import ProofState, SmallStepExecuteResult
from server.app.strict import strict_steps
from tests import prover_world as W
from tests.test_memory_api import FACTS, LEASE, SID, api  # noqa: F401  (fixture)
from tests.test_prover_death_routes import Event, Prover, _manager, _session
from tests.prover_fakes import prover_of

TEXT = "theory T imports Main begin\nend\n"
FILL_TEXT = "theory T imports Main begin\nlemma \"True\" sorry\nend\n"


# --- a load whose prover dies -------------------------------------------------------------------
def _fail_load(s: Any, world: W.World, whole: bool) -> Any:
    def load(*_a: Any, **_k: Any) -> Any:
        if whole:  # the real whole-document load resets first: a new prover, the pid forgotten
            strict_steps.reset_document(s, "the load's reset", unrun_safe=True)
        world.cur.die(1, (W.ROS, W.FTR))  # Poly/ML at its cap: its lines, then exit 1
        s.last_chunk_report = {"report": {"success": False, "timed_out": False, "commands": [
            {"i": 0, "line": 1, "kind": "lemma", "status": "failed",
             "messages": [{"sev": "error", "text": "Interrupt"}]}]}, "execution_time": 3.0}
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=3.0,
                                      error="Interrupt")
    return load


@pytest.mark.parametrize("whole", [False, True], ids=["sync_load", "whole_load"])
def test_a_load_whose_prover_died_of_memory_is_discarded_not_reset(api: Any, monkeypatch: Any,
                                                                    whole: bool) -> None:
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


def test_the_fill_posts_load_whose_prover_died_of_memory_is_discarded(api: Any,
                                                                     monkeypatch: Any) -> None:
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
        s.last_chunk_report = {"report": {"success": True, "timed_out": False,
                                          "commands": commands}, "execution_time": 0.3}
        return SmallStepExecuteResult(success=True, output="", subgoals=[], execution_time=0.3)
    return load


def test_strict_a_load_whose_prover_was_killed_is_told_as_a_kill(api: Any, monkeypatch: Any) -> None:
    """Strict mode: the after-load check would fail on the corpse and reset the document; the
    hooks find the kill first, and a bare kill is a death (rule B), never a strict refusal."""
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.load_document = _killed_load(s, world, [  # type: ignore[method-assign]
        {"i": 0, "line": 1, "kind": "theory", "status": "ok", "messages": []}])
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 200 and body["error_kind"] == "prover_died", body
    assert body["state"] == "discarded" and body["killed_by"] == "signal_9", body
    assert uuid.UUID(W.SID) not in sm._lru  # pylint: disable=protected-access


def test_strict_the_fill_posts_load_whose_prover_was_killed_is_told_as_a_kill(
        api: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.load_document = _killed_load(s, world, [  # type: ignore[method-assign]
        {"i": 0, "line": 1, "kind": "theory", "status": "ok", "messages": []},
        {"i": 1, "line": 2, "kind": "sorry", "status": "ok", "messages": []}])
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
        raise BackendError("the backend failed: Session_Manager: the new session could not "
                           "start (Out of memory)")

    world.reset = reset  # type: ignore[method-assign]
    from server.app.smallstep.session import _Isabelle_Session  # noqa: PLC0415
    s.backend_used = True  # a used backend: the load resets first
    s.load_document = _Isabelle_Session.load_document.__get__(s)  # the real load: it resets first
    body = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE).json()
    assert body.get("error_kind") == "prover_died", body
    assert "did not start" in body["error"] and "Out of memory" in body["error"], body
    assert (body["state"], body["retry"], body["memory_cause"]) == (
        "discarded", "new_session", "unknown"), body


def test_a_chunk_whose_rollback_failed_says_session_poisoned(api: Any, monkeypatch: Any) -> None:
    """A known limit: a chunk whose prover printed Poly/ML's line, lived, and whose rollback then
    failed answers ``session_poisoned``; the memory line is not named."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def chunk(*_a: Any, **_k: Any) -> Any:
        world.cur.lines.append((time.time(), W.ROS))  # Poly/ML's line; the prover recovers
        return {"report": {"success": False, "timed_out": False, "state_unknown": True,
                           "error": "rollback failed", "commands": [
                               {"i": 0, "line": 1, "kind": "by", "status": "failed",
                                "messages": [{"sev": "error", "text": "Failed"}]}]},
                "execution_time": 0.1}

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
def test_a_kept_runs_memory_death_found_before_the_call(api: Any, monkeypatch: Any,
                                                       route: str) -> None:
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
    r = (client.get(f"{W.U}/state", headers=W.LEASE) if route == "state" else
         client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE))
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
        subgoals=["True"], proof_finished=False, current_theory="T")
    world.calls.clear()
    client = api(sm)
    n = 20
    for _ in range(n):
        r = client.get(f"{W.U}/state", headers=W.LEASE)
        assert r.status_code == 200, r.json()
    per = {k: v / n for k, v in sorted(world.calls.items())}
    assert not {"ml_heap", "ml_pid", "session_phase", "prover_return_code",
                "store_lines_since"} & set(per), per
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
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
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
TIMED = ("theory header failed: Command timed out after 1000 ms (still running) — rolled back, "
         "the document is unchanged; retry with a larger timeout")
NOT_TIMED = "theory header failed: Bad theory import \"Big\": its ML timed out while loading"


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
    return api(sm).post(f"{W.U}/enter_theory/T", json={"imports": ["Main"], "timeout": 1},
                        headers=W.LEASE)


def test_the_theory_entrys_header_that_timed_out_answers_504_with_the_memory_facts(
        api: Any, monkeypatch: Any) -> None:
    """A header step whose own budget expired: no 500 ``session_error``; the step was rolled
    back, a larger timeout may help, and the answer carries the facts every timed-out answer
    carries (``memory_state``, ``heap_mb``, ``probe_age_s``)."""
    r = _header_fails(api, monkeypatch, TIMED, True)
    body = r.json()
    assert r.status_code == 504 and body["error"] == "header_timed_out", body
    assert body["retry"] == "larger_timeout" and body["state"] == "rolled_back", body
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(body), body


def test_a_header_error_that_only_says_timed_out_is_the_clients_input(api: Any,
                                                                     monkeypatch: Any) -> None:
    r = _header_fails(api, monkeypatch, NOT_TIMED, False)
    body = r.json()
    assert r.status_code == 422 and body.get("retry") == "change_input", body


def test_a_loads_header_that_timed_out_answers_504_with_the_memory_facts(
        api: Any, monkeypatch: Any) -> None:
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


def test_a_line_delivered_after_the_call_began_gives_one_verdict(api: Any,
                                                                monkeypatch: Any) -> None:
    """The same with the line arriving through Isabelle's dispatcher thread after the end was read
    (``World.late_lines``): the call and the next call's 404 give one verdict."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.execute_command = lambda *a, **k: SmallStepExecuteResult(  # type: ignore[method-assign]
        success=True, output="", subgoals=[], execution_time=0.1)
    client = api(sm)
    assert client.post(f"{W.U}/commands", json={"command": "by auto"},
                       headers=W.LEASE).json()["success"] is True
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
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=0.1,
                                      error="Interrupt")

    s.execute_command = step  # type: ignore[method-assign]
    body = api(sm).post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    assert body.get("error") == "memory_pressure", body
    assert (body.get("killed_by"), body.get("memory_cause")) == (
        "signal_9", "poly_ml_out_of_store"), body


NO_WALK_ROUTES = {"step": ("post", "/commands", {"command": "by auto"}),
                  "chunk": ("post", "/verify_chunk", {"chunk": "lemma x: True by simp"}),
                  "load": ("put", "/document", {"text": TEXT})}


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
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=0.1,
                                      error="the prover has ended")

    s.execute_command = s.verify_chunk = s.load_document = dies  # type: ignore[method-assign]
    verb, path, payload = NO_WALK_ROUTES[route]
    r = getattr(api(sm), verb)(f"{W.U}{path}", json=payload, headers=W.LEASE)
    out = r.json()
    assert r.status_code == 200 and out.get("error_kind") == "prover_died", out
    assert (out.get("used_sorry"), out.get("oracles"), out.get("failed_proofs")) == (
        None, None, None), out
