"""A whole-document load resets the backend only when needed (``Session._load_resets``).

A backend that no call has changed since its prover started (the session's creation or the
last reset) already is what a reset gives, so the load's reset is skipped for it: the first load
of a new session starts no second prover. Every call marks the backend used before it runs
(``backend_waits.call_backend``) except a read (``reads=True``: the snapshot reads, the overlay
queries, the header read); a successful reset makes it pristine again. The skip leaves the other
resets as they are: a new lease's owed clean start, the strict resets, the kept-run reset, and the
Scala session cache's resets. A prover found dead is judged by the memory hooks as before.

The fakes run every job inline, as a healthy ``ThreadedBackend`` does."""

from __future__ import annotations

import concurrent.futures
import uuid
from typing import Any, Callable, Dict, List

import pytest

from server.app.core.config import Server
from server.app.errors import BackendTimeout
from server.app.sessions.session_class import MemoryAwareSession
from server.app.smallstep import clean_start, kept_runs
from server.app.smallstep.session import _Isabelle_Session
from server.app.strict import strict_steps
from tests.fakes import prover_world as W
from tests.fakes.header import gateway_json
from tests.memory.test_memory_api import FACTS, api  # noqa: F401  (fixture)

DOC = "theory Foo imports Main begin\nlemma True by simp\nend"
DOC2 = "theory Foo imports Main begin\nlemma True by simp\nlemma True by simp\nend"
OTHER = "theory Bar imports Main begin\nend"
REPORT = (
    '{"timed_out": false, "success": true, "proof_open": false, "pending_qed": false, '
    '"used_sorry": false, "elapsed_ms": 1, "commands": []}'
)


class _Result:
    """A step's result with no message."""

    def messages_json(self) -> str:
        return "[]"

    def statuses_json(self) -> str:
        return '["ok"]'

    def total_output(self) -> str:
        return ""


class _Raw:
    """The raw backend: records every call; a method it does not define answers a result."""

    def __init__(self) -> None:
        self.calls: List[str] = []
        self.fail: Dict[str, BaseException] = {}

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name in self.fail:
            raise self.fail[name]

    @property
    def resets(self) -> int:
        return self.calls.count("reset")

    def read_theory_header(self, text: str) -> str:
        self._call("read_theory_header")
        return gateway_json(text)

    def step_chunk_report(self, *_a: Any) -> str:
        self._call("step_chunk_report")
        return REPORT

    def sync_document(self, *_a: Any) -> str:
        self._call("sync_document")
        return REPORT

    def verify_chunk(self, *_a: Any) -> str:
        self._call("verify_chunk")
        return REPORT

    def open_subgoals(self) -> List[str]:
        self._call("open_subgoals")
        return []

    def local_facts(self) -> List[str]:
        self._call("local_facts")
        return []

    def global_facts(self, _limit: int) -> List[str]:
        self._call("global_facts")
        return []

    def sledgehammer(self, _t: int) -> List[str]:
        self._call("sledgehammer")
        return ["outcome=not_run", "reason=no theory is begun"]

    def in_proof(self) -> bool:
        self._call("in_proof")
        return False

    def save_state(self) -> int:
        self._call("save_state")
        return 7

    def node_settled(self, _ms: int) -> bool:
        self._call("node_settled")
        return False

    def current_thy_name_string(self) -> str:
        self._call("current_thy_name_string")
        return ""

    def ml_pid(self) -> str:
        return "4242"

    def ml_heap(self) -> str:
        return "age_ms=0\nsize_heap=104857600"

    def session_phase(self) -> str:
        return "Ready"

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("__"):
            raise AttributeError(name)

        def method(*_a: Any) -> Any:
            self._call(name)
            if name in (
                "command_at_line",
                "goals_at_line",
                "hover_at",
                "definition_at",
                "sledgehammer_at",
            ):
                return '{"found": false, "error": "no theory entered"}'
            return _Result()

        return method


class _Backend:
    def __init__(self) -> None:
        self.raw = _Raw()
        self.hold_in = 0  # the job this many submits ahead waits behind a running call

    def submit(self, fn: Callable[[], Any]) -> Any:
        fut: Any = concurrent.futures.Future()
        if self.hold_in:
            self.hold_in -= 1
            if not self.hold_in:
                return fut  # never started
        try:
            fut.set_result(fn())
        except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            fut.set_exception(exc)
        return fut

    def close(self) -> None:
        pass


def _session(cls: Any = _Isabelle_Session) -> Any:
    return cls(
        session_id=uuid.uuid4(), session_theories=[], session_field="HOL", backend=_Backend()
    )


# ---- the skip ------------------------------------------------------------------------------------


@pytest.mark.parametrize("report", [True, False])
def test_a_fresh_sessions_first_load_does_not_reset(report: bool) -> None:
    s = _session()
    result = s.load_document(DOC, report=report)
    assert result.success, result
    assert s.backend.raw.resets == 0, s.backend.raw.calls
    assert s.backend.raw.calls[:2] == ["read_theory_header", "enter_thy"], s.backend.raw.calls
    assert s.entered_thy == "Foo" and s.backend_used
    assert s.command_history[-1]["type"] == "document_load"


@pytest.mark.parametrize(
    "second, report", [(DOC2, False), (OTHER, True)], ids=["report_false", "theory_name_change"]
)
def test_a_second_load_resets(second: str, report: bool) -> None:
    s = _session()
    s.load_document(DOC, report=report)
    s.load_document(second, report=report)
    assert s.backend.raw.resets == 1, s.backend.raw.calls
    assert s.command_history[-1]["type"] == "document_load"


def test_an_incremental_second_load_still_syncs() -> None:
    s = _session()
    s.load_document(DOC, report=True)
    s.load_document(DOC2, report=True)
    assert s.backend.raw.resets == 0 and s.backend.raw.calls.count("sync_document") == 1
    assert s.command_history[-1]["type"] == "document_sync"


READS: Dict[str, Callable[[Any], Any]] = {
    "open_subgoals": lambda s: s.open_subgoals(),
    "local_facts": lambda s: s.local_facts(),
    "global_facts": lambda s: s.global_facts(10),
    "in_proof": lambda s: s.in_proof(),
    "get_source": lambda s: s.get_source(),
    "command_at_line": lambda s: s.command_at_line(1),
    "goals_at_line": lambda s: s.goals_at_line(1),
    "hover_at": lambda s: s.hover_at(1, 1),
    "definition_at": lambda s: s.definition_at(1, 1),
    "sledgehammer_at": lambda s: s.sledgehammer_at(1),
    "current_thy": lambda s: s.current_thy,
    "sledgehammer": lambda s: s.sledgehammer(3),
    "get_proof_state": lambda s: s.get_proof_state(),
    "find_query": lambda s: s.run_diagnostic('find_theorems name: "conjI"'),
    "memory_read": lambda s: s.prover.read_memory(),
}


@pytest.mark.parametrize("name", list(READS))
def test_a_load_after_a_read_still_skips(name: str) -> None:
    s = _session(MemoryAwareSession)
    READS[name](s)
    assert not s.backend_used, (name, s.backend.raw.calls)
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 0, (name, s.backend.raw.calls)


CHANGES: Dict[str, Callable[[Any], Any]] = {
    "step": lambda s: s.execute_command('lemma "True" by simp'),
    "enter_thy": lambda s: s.enter_thy("Foo"),
    "verify_chunk": lambda s: s.verify_chunk('lemma "True" by simp'),
    "save_checkpoint": lambda s: s.save_checkpoint(),
    "rollback": lambda s: s.rollback(),
    "probe_transient": lambda s: s.run_diagnostic("thm conjI"),
    "strict_before": lambda s: strict_steps.before(s, 'lemma "True" by simp'),
}


@pytest.mark.parametrize("name", list(CHANGES))
def test_a_load_after_a_change_resets(name: str) -> None:
    s = _session()
    CHANGES[name](s)
    assert s.backend_used, name
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 1, (name, s.backend.raw.calls)


def test_a_call_that_failed_still_marks_the_backend_used() -> None:
    s = _session()
    s.backend.raw.fail["step"] = RuntimeError("the backend failed")
    with pytest.raises(Exception):
        s.step('lemma "True" by simp')
    assert s.backend_used
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 1


def test_a_load_that_failed_after_the_skip_resets_the_next_time() -> None:
    """The first load's own calls mark the backend, also when the load then fails."""
    s = _session()
    s.backend.raw.fail["step_chunk_report"] = RuntimeError("the backend failed")
    with pytest.raises(Exception):
        s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 0 and s.backend_used
    del s.backend.raw.fail["step_chunk_report"]
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 1


# ---- a reset makes the backend pristine again ----------------------------------------------------


def test_after_a_reset_the_next_load_skips_its_own() -> None:
    s = _session()
    s.load_document(DOC, report=False)
    strict_steps.reset_document(s, "the strict reset")  # a strict reset, a memory error's, …
    assert not s.backend_used
    s.load_document(DOC, report=False)
    assert s.backend.raw.resets == 1, s.backend.raw.calls


def test_after_the_kept_run_reset_the_next_load_skips_its_own() -> None:
    s = _session()
    s.load_document(DOC, report=True)
    s.background_since = 1.0  # a kept run, still running (node_settled is False)
    assert kept_runs.stop_kept_run(s) and not s.backend_used
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 1, s.backend.raw.calls


def test_a_reset_that_never_ran_leaves_the_backend_used(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _session()
    s.load_document(DOC, report=False)
    monkeypatch.setattr(strict_steps, "reset_wait_s", lambda: 0.01)
    s.backend.hold_in = 2  # the load's reset (after its header read) waits behind a call
    with pytest.raises(BackendTimeout):
        s.load_document(DOC, report=False)
    assert s.backend_used and not s.poisoned and s.backend.raw.resets == 0
    s.load_document(DOC, report=False)
    assert s.backend.raw.resets == 1


# ---- the other resets stay -------------------------------------------------------------------------


def test_an_owed_clean_start_still_resets_a_pristine_backend() -> None:
    """A new lease's clean start keeps its reset: the load settles it by resetting."""
    s = _session()
    clean_start.clear_records(s, lambda _sid: None)
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 1 and not clean_start.owed(s)


def test_the_new_leases_reset_before_another_operation_stays() -> None:
    s = _session()
    clean_start.clear_records(s, lambda _sid: None)
    clean_start.first(s, s.open_subgoals, resets=False)()
    assert s.backend.raw.resets == 1 and not s.backend_used  # its new prover is pristine
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 1


def test_the_session_cache_keeps_every_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ENABLE_CACHE", True)
    s = _session()
    s.load_document(DOC, report=True)
    assert s.backend.raw.resets == 1


# ---- the prover's memory facts ----------------------------------------------------------------------


def test_the_skip_keeps_the_provers_pid_and_a_reset_forgets_it() -> None:
    s = _session(MemoryAwareSession)
    s.prover.record_pid("4242")
    s.load_document(DOC, report=True)
    assert s.prover.ml_pid == 4242  # the same prover
    s.load_document(OTHER, report=True)
    assert s.backend.raw.resets == 1 and s.prover.ml_pid is None  # a new prover: asked again


# ---- a dead prover -----------------------------------------------------------------------------------


class _World(W.World):
    """The fake JVM with the calls of a whole-document load; they fail on a dead prover."""

    def _live(self, name: str) -> None:
        self._n(name)
        if not self.cur.alive:
            raise RuntimeError("the prover has ended")

    def enter_thy(self, _name: str) -> None:
        self._live("enter_thy")

    def step_chunk_report(self, *_a: Any) -> str:
        self._live("step_chunk_report")
        return REPORT

    def seal_document_load(self) -> None:
        self._live("seal_document_load")


TEXT = "theory T imports Main begin\nend\n"


@pytest.mark.parametrize("pid_known", [True, False], ids=["pid_known", "pid_unknown"])
def test_a_pristine_prover_that_died_is_judged_not_hidden(
    api: Any, monkeypatch: Any, pid_known: bool
) -> None:
    """The skip starts no new prover, so a prover that died before the first load is found by
    the memory hooks (its pid gone before the call; else the phase after the call failed) and
    judged; a reset would have replaced it."""
    world = _World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world, pid_known=pid_known)
    s.load_document = _Isabelle_Session.load_document.__get__(s)  # the real load
    world.cur.die(1)
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT, "report": True}, headers=W.LEASE)
    body = r.json()
    assert body.get("error_kind") == "prover_died", body
    assert body["state"] == "discarded" and body["retry"] == "new_session", body
    assert world.calls.get("reset") is None, world.calls
    assert uuid.UUID(W.SID) not in sm._lru  # pylint: disable=protected-access
