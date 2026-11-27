"""A prover's death is told from its own records (``docs/MEMORY.md``, "A prover's death").

When a call finds its prover dead and Poly/ML printed no out-of-store line since the call began,
the server reads Isabelle's record of how the prover ended (the return code of its ``Terminated``
phase), before the session is discarded:

- 137 (killed by signal 9) with the cgroup's OOM-kill count risen since the prover was last seen
  alive: a memory error, 503 ``memory_pressure``, ``state: discarded``, ``retry: unknown``,
  ``memory_scope: container``; a fill job whose prover it was ends ``stopped_by: memory_error``
  and its final check's cause is ``memory_error``;
- 137 with no such rise (the common procedure of supervisors): a death,
  ``prover_died`` (or 404 ``session_gone``), ``killed_by: signal_9``, ``memory_cause: unknown``,
  and words that say the server cannot tell who sent the signal; a fill job ends
  ``session_lost``;
- any other code: ``prover_died``, with Isabelle's return code and its words;
- the code unreadable: ``prover_died``, saying that the server could not read how it ended.

The discard's ``why`` (the next call's 404 ``session_gone``) carries the same cause.
"""
from __future__ import annotations

from types import SimpleNamespace

import functools

import asyncio
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.fill.fill_ends import StoppedBy
from server.app.main import app
from server.app.memory import memory_hooks, prover_records
from server.app.memory.prover_records import ProverEndState
from tests import test_fill_routes as tfr
from tests import test_isolation_round as tir
from tests.test_fill_sorry_fix2 import _ans
from tests.test_memory_api import SID, LEASE, api  # noqa: F401  (fixture)
from tests.test_round2_decisions_memory import _step
from tests.test_round2_fixes3_a1 import _register
from tests.test_round2_fixes4_b1 import NONE, STORE, _CriticalGone, _DyingSess, _until
from tests.test_round2_fixes_memory import _two_clients
from tests.prover_fakes import prover_of

KILLED = (137, "Return code: 137 (KILL SIGNAL)")
ERROR_END = (1, "Return code: 1 (ERROR)")


def _dead(tmp_path: Any, monkeypatch: Any, tier: str = "ok",
          end: Optional[Tuple[int, str]] = KILLED, lines: Optional[List[str]] = None) -> Any:
    """A session whose prover is gone (its pid known, no process), with ``end`` as Isabelle's
    record of its end and ``lines`` as Poly/ML's out-of-store lines."""
    from server.app.memory import memory_monitor as mm  # noqa: PLC0415
    monkeypatch.setattr(mm, "_PROC_ROOT", str(tmp_path / "proc-empty"))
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
        r = client.post(f"/api/v1/sessions/{SID}/verify_chunk", json={"chunk": "by auto"},
                        headers=LEASE)
    else:
        r = client.put(f"/api/v1/sessions/{SID}/document",
                       json={"text": "theory T imports Main begin\nend\n"}, headers=LEASE)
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
    job = type("J", (), {"status": "running", "session_id": str(s.session_id), "stopped_by": None,
                         "error": None, "own_memory_error": None, "task": None,
                         "cancelled": False, "memory_scope": None})()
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
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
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
    killed = judge(Record(rc=137, rc_text=KILLED[1], oom_before=1, oom_after=2), Trigger("a step"),
                   Facts("ok"))
    assert killed.killed and killed.memory
    assert killed.cause == ("the prover was killed by signal 9, and the kernel's OOM-kill count in "
                            "this container rose since the prover was last seen alive (Isabelle: "
                            "Return code: 137 (KILL SIGNAL))")
    bare = judge(Record(rc=137, rc_text=KILLED[1]), Trigger("a step"), Facts("ok"))
    assert bare.killed and not bare.memory and HEDGED in bare.cause
    other = judge(Record(rc=2, rc_text="Return code: 2 (FAILURE)"), Trigger("a step"), Facts("ok"))
    assert not other.memory and "Return code: 2 (FAILURE)" in other.detail
    assert "(error_kind prover_died" in other.why
    unread = judge(Record(), Trigger("a step"), Facts("ok"))
    assert not unread.memory and "could not read how the prover ended" in unread.detail
    line = judge(Record(rc=137, lines=(PolyLine(STORE, None),)), Trigger("a step", since=1.0),
                 Facts("ok"))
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
    monkeypatch.setattr(memory_hooks, "check_prover_dead",
                        lambda s: bool(getattr(s, "dying", False)) or real(s))

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 2:
            s.dying = True
        return NONE

    sess = _KilledSess({(0, "by simp"): _ans()},
                       probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                       hammer=hammer)

    async def go() -> Any:
        mgr = _CriticalGone()
        counts = {"n": 0}

        def oom_kills() -> int:  # the kernel counts its kill when the step's prover dies
            return counts["n"] + int(oom and bool(getattr(sess, "dying", False)))

        mgr.memory.oom_kills = oom_kills  # type: ignore[attr-defined]
        _register(mgr, sess)
        sess.prover.prover_end_state.seen_alive(0)  # a sighting before the job: the kill rule's baseline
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
    monkeypatch.setattr(memory_hooks, "check_prover_dead",
                        lambda s: bool(getattr(s, "dying", False)) or real(s))
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    mgr = tfr._Manager(_Dying())  # pylint: disable=protected-access
    mgr._lock, mgr._lru = threading.Lock(), {}  # pylint: disable=protected-access
    app.dependency_overrides[get_session_manager] = (lambda m: (lambda: m))(mgr)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            return client.post(f"/api/v1/sessions/{tfr.SID}/fill_sorries", json={"text": tfr.TEXT},
                               headers=tfr.LEASE), mgr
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
