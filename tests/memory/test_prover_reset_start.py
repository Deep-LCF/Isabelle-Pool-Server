"""A reset whose new prover did not start (``docs/MEMORY.md``, "A prover's death"): the reset stops
the old prover, then the JVM fails to start the new one, so no prover runs. Inside the memory
hooks this is a prover death judged by the one judge: ``prover_died``, "the reset's new prover
did not start", ``memory_cause: unknown`` (Isabelle records return code 127 for a prover that
ends before its start completes, not its exit), ``state: discarded``, ``retry: new_session``;
the cgroup's OOM-kill count is named as a fact when it rose during the call. The gateway is asked
first: a gateway that ended is the gateway's end. A session the server had already ended answers
that end.

The fake JVM is ``tests/fakes/prover_world.py``: its ``reset`` stops the old prover and raises the
``BackendError`` that ``call_backend`` makes of the JVM's exception; the JVM's session then still
names the old, stopped prover (``Backend_Lifecycle.reset``)."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict

import pytest

from server.app.errors import BackendError, BackendRunningTimeout
from server.app.memory import prover_records
from tests.fakes import prover_world as W
from tests.memory.test_memory_api import FACTS, api  # noqa: F401  (fixture)
from tests.sessions.test_gateway_end import _DeadGateway

TEXT = "theory T imports Main begin\nend\n"
FILL_TEXT = "theory T imports Main begin\nlemma \"True\" sorry\nend\n"
ISABELLE_LINE = "Session start failed for session='HOL': Session startup failed:"


def _setup(monkeypatch: Any, reset: Any = None, oom_rises: bool = False) -> Any:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.backend_used = True  # a used backend: the load resets first
    s.prover.prover_end_state.seen_alive(0)  # seen alive before the call (its pid known)

    def start_fails() -> None:  # the old prover stops (rc 0), the new one's start raises
        world.cur.die(world.stop_rc)
        if oom_rises:
            world.oom += 1  # some process in the container was OOM-killed meanwhile
        raise BackendError(f"the backend failed: {ISABELLE_LINE}")

    world.reset = (lambda: reset(world, sm, s)) if reset else start_fails  # type: ignore[method-assign]
    from server.app.smallstep.session import _Isabelle_Session  # noqa: PLC0415
    s.load_document = _Isabelle_Session.load_document.__get__(s)  # the real load: it resets first
    return world, sm, s


def _text(body: Dict[str, Any]) -> str:
    return " ".join(str(body.get(k) or "") for k in ("error", "detail", "note"))


def test_a_document_load_whose_reset_failed(api: Any, monkeypatch: Any) -> None:
    _world, sm, _s = _setup(monkeypatch)
    client = api(sm)
    r = client.put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert r.status_code == 200 and body["state"] == "discarded", body
    assert uuid.UUID(W.SID) not in sm._lru  # pylint: disable=protected-access
    assert body["error_kind"] == "prover_died" and body["retry"] == "new_session", body
    assert "did not start" in body["error"] and ISABELLE_LINE in body["error"], body
    assert (body["memory_cause"], body["killed_by"], body["call_ran"]) == ("unknown", None, True)
    assert "OOM-kill count" not in body["error"], body  # it did not rise
    assert "did not start" in nxt["detail"], nxt  # the next call: the same end


def test_a_fill_posts_load_whose_reset_failed(api: Any, monkeypatch: Any) -> None:
    _world, sm, _s = _setup(monkeypatch)
    r = api(sm).post(f"{W.U}/fill_sorries", json={"text": FILL_TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 404 and body["state"] == "discarded", body
    assert body["error"] == "session_gone" and "did not start" in body["detail"], body
    assert body["memory_cause"] == "unknown", body


def test_the_oom_count_that_rose_during_the_failed_reset_is_named_as_a_fact(
        api: Any, monkeypatch: Any) -> None:
    _world, sm, _s = _setup(monkeypatch, oom_rises=True)
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 200 and body["error_kind"] == "prover_died", body  # not a 503
    assert "OOM-kill count" in body["error"] and body["memory_cause"] == "unknown", body


@pytest.mark.parametrize("line", ["Session manager is shut down",
                                  "Bad heap file: HOL-Library"], ids=["shut_down", "no_heap"])
def test_the_words_hold_for_any_backend_error_of_the_reset(api: Any, monkeypatch: Any,
                                                          line: str) -> None:
    """The words claim no return code: they say the JVM failed to start the new prover, with
    Isabelle's line, and why the server cannot tell the cause."""
    def reset(world: Any, _sm: Any, _s: Any) -> None:
        world.cur.die(world.stop_rc)
        raise BackendError(f"the backend failed: {line}")

    _world, sm, _s = _setup(monkeypatch, reset)
    body = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE).json()
    assert body["error_kind"] == "prover_died" and line in body["error"], body
    assert "it records return code 127" not in body["error"], body  # no code claimed for it
    assert "when a prover ends before its start completes" in body["error"], body


def test_the_wire_reads_the_old_prover_after_a_failed_reset(monkeypatch: Any) -> None:
    """Why the start failure is judged without the wire: after a failed reset the JVM's session
    still names the old prover, so its end record reads the old prover's stop (rc 0)."""
    world, _sm, s = _setup(monkeypatch)
    with pytest.raises(BackendError):
        s._call_backend(lambda: s.backend.raw.reset(), timeout=5)  # pylint: disable=protected-access
    rec = prover_records.read(s, s.prover.prover_end_state)
    assert rec.rc == world.stop_rc == 0


def test_a_reset_that_fails_when_the_gateway_exited_names_the_gateway(api: Any,
                                                                      monkeypatch: Any) -> None:
    """The gateway JVM ran out of memory during the load's reset: the reset raised the JVM's own
    error, then the JVM exited. The gateway is asked first: the answer is the gateway's end."""
    def reset(world: Any, sm: Any, _s: Any) -> None:
        world.cur.die(world.stop_rc)
        sm.gateway = _DeadGateway("the gateway JVM ran out of memory (OutOfMemoryError)",
                                  memory=True, rc=3)
        raise BackendError("the backend failed: java.lang.OutOfMemoryError: Java heap space")

    _w, sm, _s = _setup(monkeypatch, reset)
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 404 and "gateway" in _text(body), body
    assert "did not start" not in _text(body), body


def test_a_reset_that_fails_during_the_gateways_replacement_answers_that_end(
        api: Any, monkeypatch: Any) -> None:
    """The sweep replaces a wedged gateway while a load's reset runs; the JVM's reset then raises
    (its session manager is shut down). The session had already left the pool with the gateway's
    end: the call's answer and the next 404 name that one end."""
    def reset(world: Any, sm: Any, _s: Any) -> None:
        world.cur.die(world.stop_rc)
        gw = sm.gateway = _DeadGateway("the gateway JVM ran out of memory (x)", memory=True,
                                       rc=None)
        sm.gateway_life.recover_locked(gw.death_cause, gw.death_memory, gw.death_killed)  # pylint: disable=protected-access
        raise BackendError("the backend failed: Session manager is shut down")

    _w, sm, _s = _setup(monkeypatch, reset)
    client = api(sm)
    r = client.put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE)
    body = r.json()
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert r.status_code == 404 and "gateway" in _text(body), (body, nxt)
    assert "did not start" not in _text(body), body
    assert body.get("call_ran") is True and nxt.get("call_ran") is False, (body, nxt)


def test_a_reset_that_timed_out_while_running_is_no_start_failure(api: Any,
                                                                 monkeypatch: Any) -> None:
    """Only the JVM's error of a reset is its start failure: a reset whose wait expired while it
    ran (the 10-minute wait's other side, ``docs/MEMORY.md`` §8) leaves the state unknown and
    answers ``session_poisoned``, as documented."""
    def reset(_world: Any, _sm: Any, _s: Any) -> None:
        raise BackendRunningTimeout("Backend call timed out after 610.0s while running")

    _w, sm, _s = _setup(monkeypatch, reset)
    body = api(sm).put(f"{W.U}/document", json={"text": TEXT}, headers=W.LEASE).json()
    assert body.get("error_kind") == "session_poisoned", body
    assert (body["state"], body["retry"]) == ("discarded", "new_session"), body
    assert "did not start" not in _text(body) and body.get("memory_cause") is None, body


def test_a_load_with_imports_whose_reset_fails(api: Any, monkeypatch: Any) -> None:
    """A load with a server-built header resets first; its reset's start failure is the death,
    not a header failure."""
    _w, sm, _s = _setup(monkeypatch)
    r = api(sm).put(f"{W.U}/document", json={"text": "lemma x: True\n  by simp\n",
                                            "thy_name": "T", "imports": ["Main"]},
                    headers=W.LEASE)
    body = r.json()
    assert r.status_code == 200 and body.get("error_kind") == "prover_died", body
    assert "did not start" in _text(body), body


def test_the_kept_run_reset_that_times_out_keeps_the_session(monkeypatch: Any) -> None:
    """The sweep's kept-run reset is outside the memory hooks: a reset still running past its
    budget leaves the session in the pool with its reset queued, as before."""
    def reset(_world: Any, _sm: Any, _s: Any) -> None:
        raise BackendRunningTimeout("Backend call timed out after 610.0s while running")

    world, sm, s = _setup(monkeypatch, reset)
    world.node_settled = lambda _ms: False  # type: ignore[attr-defined]  # the kept run still runs
    s.background_since = time.time() - 10_000  # past ISABELLE_KEEP_MAX_S
    asyncio.run(sm.sweep._stop_overdue_kept_runs(time.time()))  # pylint: disable=protected-access
    with sm._lock:  # pylint: disable=protected-access
        assert uuid.UUID(W.SID) in sm._lru  # pylint: disable=protected-access
