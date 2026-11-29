"""The prover-death answer on every route (``docs/MEMORY.md``, "A prover's death"): death events
by the routes, through the real routes and a real ``SessionManager``, with a fake prover at the
session's seam (``prover_alive``, ``prover_running``, ``store_lines_since``, ``prover_end``).

Each cell's expected answer:

- a memory death (Poly/ML's memory exit over the prover's life, an out-of-store line during the
  call, or a kill by signal 9 with the cgroup's OOM-kill count risen): 503 ``memory_pressure``,
  ``state: discarded``, ``retry: unknown``; ``memory_scope`` ``prover_cap`` for a line below
  critical, ``container`` for a kill the kernel counted;
- another death, a bare kill by signal 9 included: 200 ``error_kind: prover_died``,
  ``discarded``, ``new_session`` on the three routes that report a failed run in their result
  (step, chunk, document load); 404 ``session_gone``, ``discarded``, ``new_session`` on every
  other route (the 13 read routes included);
- an unreadable memory record: the answer says so ("could not read"), never a bare return code;
- every death answer carries the judge's fields (``call_ran``, ``killed_by``, ``memory_cause``,
  ``memory_record``), and ``call_ran`` is false for a death found before the call ran;
- the next call: 404 ``session_gone`` whose ``why`` names the same cause;
- a living prover: the living memory error and the unread note, as before;
- ``KNOWN_LIMITS``: the honest answer each known limit of ``docs/MEMORY.md`` names.
"""

from __future__ import annotations

import dataclasses
import json
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import pytest

from server.app.errors import BackendError
from server.app.memory.session_memory import StoreLine
from server.app.sessions.session_class import MemoryAwareSession
from server.app.sessions.session_manager import SessionManager
from server.app.smallstep.internal_models import CheckPointInfo, ProofState, SmallStepExecuteResult
from tests.memory.test_memory_api import FACTS, LEASE, SID, _Backend, api  # noqa: F401  (fixture)

ROS = "Run out of store - interrupting threads"
FTR = "Failed to recover - exiting"
RC = {
    137: "Return code: 137 (KILL SIGNAL)",
    1: "Return code: 1 (ERROR)",
    2: "Return code: 2 (FAILURE)",
    130: "Return code: 130 (INTERRUPT SIGNAL)",
    143: "Return code: 143 (TERMINATION SIGNAL)",
}
QUERY_TIMEOUT = "Timeout waiting for isabelle_pool_server_goals_query result (budget 20000 ms)"


@dataclasses.dataclass(frozen=True)
class Event:
    when: str  # "between" (dead before the call), "during" (dies in it), "alive"
    lines_at: Optional[str] = None  # Poly/ML's out-of-store lines: "before" the call, "during" it
    rc: Optional[int] = None  # Isabelle's recorded return code; None: no end recorded
    readable: bool = True  # the prover's records can be read
    raises: bool = False  # the backend call raises (on a hooked route)
    success: bool = True  # the call's own result
    oom: bool = False  # the kernel's OOM killer sent the kill: the cgroup's count rises


EVENTS: Dict[str, Event] = {
    "E1_kill_during": Event("during", rc=137),
    "E1o_oom_kill_during": Event("during", rc=137, oom=True),
    "E2_kill_during_raises": Event("during", rc=137, raises=True),
    "E3_line_death_during": Event("during", lines_at="during", rc=1),
    "E3r_line_death_during_raises": Event("during", lines_at="during", rc=1, raises=True),
    "E4_line_death_between": Event("between", lines_at="before", rc=1),
    "E5_record_unreadable_rc1": Event("during", rc=1, readable=False),
    "E6_rc1": Event("during", rc=1),
    "E6_rc2": Event("during", rc=2),
    "E6_rc130": Event("during", rc=130),
    "E6_rc143": Event("during", rc=143),
    "E6r_rc1_raises": Event("during", rc=1, raises=True),
    "E7_end_not_recorded": Event("during", rc=None),
    "E14_kill_between": Event("between", rc=137),
    "E8a_alive_line_failed": Event("alive", lines_at="during", success=False),
    "E8b_alive_line_ok": Event("alive", lines_at="during", success=True),
    "E8c_alive_unreadable_failed": Event("alive", readable=False, success=False),
}


class Prover:
    """One fake prover: alive or dead, its Poly/ML lines with their times, its recorded end."""

    def __init__(self, ev: Event) -> None:
        self.ev = ev
        self.alive = ev.when != "between"
        self.lines: List[Tuple[float, str]] = []
        self.oom_count = 0  # the cgroup's OOM-kill count

    def started(self) -> None:
        """The session (and its prover) exists: a kept run's lines come after its start."""
        if self.ev.lines_at == "before":  # a kept run that ran out of memory between calls
            t = time.time()
            self.lines = [(t, ROS), (t, FTR)]
            time.sleep(0.005)  # the call begins in a later millisecond

    def during(self) -> None:
        if self.ev.lines_at == "during":
            t = time.time()
            self.lines.append((t, ROS))
            if self.ev.when != "alive":
                self.lines.append((t, FTR))
        if self.ev.when == "during":
            self.oom_count += int(self.ev.oom)
            self.alive = False

    # --- the session's seam -------------------------------------------------------------
    def store_lines_since(self, since: float) -> Optional[List[str]]:
        if not self.ev.readable:
            return None
        return [
            StoreLine.parse(f"{int(t * 1000)}\t{x}")
            for t, x in self.lines
            if int(t * 1000) >= int(since * 1000)
        ]

    def prover_end(self) -> Optional[Tuple[int, str]]:
        if self.alive or self.ev.rc is None:
            return None
        return self.ev.rc, RC[self.ev.rc]


class _Source:
    def total_output(self) -> str:
        return "theory T imports Main begin\nlemma x: True\n"


class _Rolled:
    messages: List[Any] = []
    statuses: List[Any] = []

    def total_output(self) -> str:
        return ""


def _session(sm: SessionManager, p: Prover) -> MemoryAwareSession:
    s = MemoryAwareSession(
        session_id=uuid.UUID(SID),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(),
        task_group="default",
    )
    s.acquire_lease("lease-1")
    s.prover.ml_pid = 999  # the pid is known: /proc is the liveness read (here: the fake's)
    s.prover.prover_alive = lambda: p.alive  # type: ignore[method-assign]
    s.prover.prover_running = lambda: p.alive  # type: ignore[method-assign]  # never dying in this fake
    s.prover.store_lines_since = p.store_lines_since  # type: ignore[method-assign,assignment]
    s.prover.prover_end = p.prover_end  # type: ignore[method-assign,assignment]
    s.prover.read_memory = lambda now=None: False  # type: ignore[method-assign]
    raw = s.backend.raw
    raw.current_thy_name_string = lambda: "T"
    ev = p.ev
    step = SmallStepExecuteResult(
        success=ev.success,
        output="",
        subgoals=[],
        execution_time=0.1,
        error=None if ev.success else "Failed to finish proof",
        in_node=not ev.success,
        inserted=True,
    )
    chunk = {
        "report": {
            "success": ev.success,
            "timed_out": False,
            "commands": [
                {
                    "i": 0,
                    "line": 1,
                    "kind": "by",
                    "status": "ok" if ev.success else "failed",
                    "messages": [] if ev.success else [{"sev": "error", "text": "Failed"}],
                }
            ],
        },
        "execution_time": 0.1,
    }

    def hooked(value: Any) -> Any:
        def fn(*_a: Any, **_k: Any) -> Any:
            p.during()
            if ev.raises:
                raise RuntimeError(QUERY_TIMEOUT)
            return value() if callable(value) else value

        return fn

    def query(value: Any) -> Any:  # an overlay query: on a corpse Scala's wait ends at once
        def fn(*_a: Any, **_k: Any) -> Any:
            p.during()
            if not p.alive:
                raise BackendError(QUERY_TIMEOUT)
            return value() if callable(value) else value

        return fn

    def snapshot(alive: Any, dead: Any) -> Any:  # a snapshot read, a dropped edit: no error
        def fn(*_a: Any, **_k: Any) -> Any:
            p.during()
            return alive if p.alive else dead

        return fn

    def load() -> Any:
        s.last_chunk_report = chunk
        return step

    s.execute_command = hooked(step)  # type: ignore[method-assign]
    s.verify_chunk = hooked(chunk)  # type: ignore[method-assign]
    s.load_document = hooked(load)  # type: ignore[method-assign]
    s.enter_thy = hooked(None)  # type: ignore[method-assign]
    s.sledgehammer = hooked(  # type: ignore[method-assign]
        lambda: (
            ["No proof found"]
            if p.alive
            else ["outcome=timeout", "reason=sledgehammer did not answer within its budget"]
        )
    )
    proof = ProofState(subgoals=["True"], proof_finished=False, current_theory="T")
    s.get_proof_state = query(proof)  # type: ignore[method-assign]
    s.local_facts = query(["x: True"])  # type: ignore[method-assign]
    s.global_facts = query(["conjI: ?P ==> ?Q ==> ?P & ?Q"])  # type: ignore[method-assign]
    s.get_source = snapshot(_Source(), _Source())  # type: ignore[method-assign]
    found = {"found": True, "kind": "lemma", "source": "lemma x: True", "contents": ["True"]}
    for name in ("command_at_line", "goals_at_line", "hover_at", "definition_at"):
        setattr(s, name, snapshot(found, found))
    s.sledgehammer_at = snapshot(  # type: ignore[method-assign]
        {"found": False, "results": ["No proof found"]},
        {"found": False, "error": "sledgehammer timed out (budget 5s + grace)"},
    )
    diag = SmallStepExecuteResult(success=True, output="conjI: ?P", subgoals=[], execution_time=0.1)
    s.run_diagnostic = snapshot(diag, diag.model_copy(update={"output": ""}))  # type: ignore[method-assign]
    cp = CheckPointInfo(checkpoint_id=1, timestamp=time.time())
    s.save_checkpoint = snapshot(cp, cp)  # type: ignore[method-assign]
    s.restore_checkpoint = snapshot(True, True)  # type: ignore[method-assign]
    s.rollback = snapshot(_Rolled(), _Rolled())  # type: ignore[method-assign]
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    p.started()
    return s


def _manager(p: Optional[Prover] = None) -> SessionManager:
    """A real manager at tier warning; the cgroup's OOM-kill count is ``p``'s (None: no counter,
    as on cgroup v1)."""
    sm = SessionManager()
    sm.memory_management_enabled = False
    sm.memory_policy.memory_facts = lambda *a, **k: dict(FACTS)  # type: ignore[method-assign]  # tier warning
    sm.memory.oom_kills = (
        (lambda: p.oom_count)
        if p is not None and p.ev.oom
        # type: ignore[method-assign]
        else (lambda: None)
    )
    return sm


U = f"/api/v1/sessions/{SID}"
FILL_TEXT = 'theory T imports Main begin\nlemma "True" sorry\nend\n'
ROUTES = {
    # the three routes that report a failed run in a 200 result
    "step": lambda c: c.post(f"{U}/commands", json={"command": "by auto"}, headers=LEASE),
    "chunk": lambda c: c.post(f"{U}/verify_chunk", json={"chunk": "by auto"}, headers=LEASE),
    "load": lambda c: c.put(
        f"{U}/document", json={"text": "theory T imports Main begin\nend\n"}, headers=LEASE
    ),
    # the other hooked routes
    "enter": lambda c: c.post(f"{U}/enter_theory/T", headers=LEASE),
    "tip_sh": lambda c: c.post(f"{U}/sledgehammer", json={"timeout_s": 5}, headers=LEASE),
    "fill_post": lambda c: c.post(f"{U}/fill_sorries", json={"text": FILL_TEXT}, headers=LEASE),
    # the 13 routes of Q4, and source
    "state": lambda c: c.get(f"{U}/state", headers=LEASE),
    "subgoals": lambda c: c.get(f"{U}/subgoals", headers=LEASE),
    "facts_local": lambda c: c.get(f"{U}/facts/local", headers=LEASE),
    "facts_global": lambda c: c.get(f"{U}/facts/global", headers=LEASE),
    "source": lambda c: c.get(f"{U}/source", headers=LEASE),
    "command_at_line": lambda c: c.get(f"{U}/command_at_line?line=1", headers=LEASE),
    "goals": lambda c: c.get(f"{U}/goals?line=1", headers=LEASE),
    "hover": lambda c: c.get(f"{U}/hover?line=1&col=1", headers=LEASE),
    "definition": lambda c: c.get(f"{U}/definition?line=1&col=1", headers=LEASE),
    "sledgehammer_at": lambda c: c.post(
        f"{U}/sledgehammer_at", json={"line": 1, "timeout_s": 5}, headers=LEASE
    ),
    "diagnostic": lambda c: c.post(f"{U}/diagnostic", json={"command": "thm conjI"}, headers=LEASE),
    "checkpoint": lambda c: c.post(f"{U}/checkpoints", headers=LEASE),
    "restore": lambda c: c.post(f"{U}/checkpoints/1/restore", headers=LEASE),
    "rollback": lambda c: c.post(f"{U}/rollback", headers=LEASE),
}
REPORTS = {"step", "chunk", "load"}

#: The known limits (``docs/MEMORY.md``), each with the honest answer its cell expects and the
#: reason. Keys: (route, event) of this matrix (event "*": every death event), or (test file,
#: test) of a cell elsewhere.
KNOWN_LIMITS: Dict[Tuple[str, str], Tuple[str, str]] = {
    ("source", "*"): (
        "200 with the server's own record of the text; the session stays until "
        "the next call that reaches the prover, or the sweep",
        "a route that reads only IPS's own records: the text of a dead session is not lost",
    ),
    (
        "test_prover_death_sweep.py",
        "test_known_limit_the_sweep_misses_a_pid_unknown_death_its_next_call_tells_it",
    ): (
        "the sweep leaves the session; its next call answers the judged death",
        "a session whose pid is unknown (rare: the pid is asked at the start)",
    ),
    (
        "test_prover_death_gateway.py",
        "test_known_limit_a_call_in_flight_on_a_running_gateway_out_of_memory_is_poisoned",
    ): (
        "200 session_poisoned (state unknown); the next 404 says the state became unknown",
        "a gateway JVM out of memory but still running: only its replacement names it",
    ),
    ("test_prover_death_answers.py", "test_a_chunk_whose_rollback_failed_says_session_poisoned"): (
        "200 session_poisoned, as at base; the memory line is not named",
        "a chunk whose prover printed Poly/ML's line, lived, and whose rollback then failed",
    ),
    ("test_prover_judge.py", "test_row"): (
        "a bare signal 9 is a death with killed_by signal_9 and memory_cause unknown",
        "who sent a signal 9 without a kernel record: the container cannot tell",
    ),
}


def _limit(route: str, event: str) -> Optional[Tuple[str, str]]:
    return KNOWN_LIMITS.get((route, event)) or (
        KNOWN_LIMITS.get((route, "*")) if EVENTS[event].when != "alive" else None
    )


HOOKED = REPORTS | {"enter", "tip_sh", "fill_post"}


def _cells() -> List[Tuple[str, str]]:
    cells = []
    for route in ROUTES:
        for name, ev in EVENTS.items():
            if ev.raises and route not in HOOKED:
                continue  # an unhooked route's backend call does as Scala does on a corpse
            if (
                name in ("E8a_alive_line_failed", "E8c_alive_unreadable_failed")
                and route not in REPORTS
            ):
                continue  # the living memory error of a failed call: the three report routes
            cells.append((route, name))
    return cells


def _cause_words(ev: Event) -> List[str]:
    """What the call's text and the next 404's why must name."""
    if not ev.readable:
        return ["could not read", "memory"]
    if ev.lines_at is not None:
        return [FTR]
    if ev.rc == 137:  # a bare kill: the server cannot tell who sent it
        return ["killed by signal 9", RC[137]] + ([] if ev.oom else ["cannot tell who sent it"])
    if ev.rc is None:
        return ["could not read how the prover ended"]
    return [RC[ev.rc]]


def _text(body: Dict[str, Any]) -> str:
    return " ".join(str(body.get(k) or "") for k in ("detail", "error", "note", "raw_output"))


@pytest.fixture(autouse=True)
def _short_second_read(monkeypatch: Any) -> None:
    """A code-1 death reads Poly/ML's lines once more after a bound (``tests/
    test_prover_records.py``); here the bound is short, so the matrix runs fast."""
    from server.app.memory import prover_records  # noqa: PLC0415

    monkeypatch.setattr(prover_records, "EXIT_LINE_WAIT_S", 0.001)


@pytest.mark.parametrize("route,event", _cells())
def test_cell(api, route: str, event: str) -> None:
    ev = EVENTS[event]
    p = Prover(ev)
    sm = _manager(p)
    _session(sm, p)
    client = api(sm)
    r = ROUTES[route](client)
    body = r.json()
    if _limit(route, event) is not None:  # the honest answer of a known limit
        assert r.status_code == 200 and "theory T" in str(body.get("source")), body
        assert uuid.UUID(SID) in sm._lru, "a records-only read leaves the session"  # pylint: disable=protected-access
        return
    if ev.when == "alive":
        assert uuid.UUID(SID) in sm._lru, "a living prover's session stays"  # pylint: disable=protected-access
        if event == "E8b_alive_line_ok":
            assert r.status_code < 300, body  # a call that succeeded: Poly/ML's line is not read
        elif event == "E8a_alive_line_failed":
            assert r.status_code == 503 and body["error"] == "memory_pressure", body
            assert body["state"] == ("reset" if route == "load" else "rolled_back"), body
            assert body["retry"] == "unknown", body
        else:  # E8c: the record could not be read: said so in the result's note
            assert r.status_code == 200 and "could not read" in str(body.get("note")), body
        return
    memory = ev.lines_at is not None and ev.readable or (ev.rc == 137 and ev.oom)
    if memory:
        assert r.status_code == 503 and body["error"] == "memory_pressure", body
        assert body["state"] == "discarded" and body["retry"] == "unknown", body
        assert body["memory_scope"] == ("prover_cap" if ev.lines_at else "container"), body
    elif route in REPORTS:
        assert r.status_code == 200 and body["success"] is False, body
        assert body["error_kind"] == "prover_died", body
        assert body["state"] == "discarded" and body["retry"] == "new_session", body
    else:
        assert r.status_code == 404 and body["error"] == "session_gone", body
        assert body["state"] == "discarded" and body["retry"] == "new_session", body
    for word in _cause_words(ev):
        assert word in _text(body), (word, body)
    if ev.when == "between":  # nothing of the call ran: its text is not blamed
        assert (
            "ran out of memory" not in str(body.get("detail") or body.get("error")).split(";")[0]
        ), body
    killed = ev.rc == 137 and ev.lines_at is None
    cause = (
        "poly_ml_out_of_store"
        if ev.lines_at is not None and ev.readable
        else "kernel_oom_kill"
        if killed and ev.oom
        else "unknown"
        if killed
        else None
    )
    fields = {
        "call_ran": ev.when != "between",
        "killed_by": "signal_9" if killed else None,
        "memory_cause": cause,
        "memory_record": None if ev.readable else "unreadable",
        "gateway_killed_by": None,
    }  # the prover's own end, never the gateway's
    for key, want in fields.items():  # the judge's fields, on every shape
        assert body.get(key) == want, (key, body)
    assert uuid.UUID(SID) not in sm._lru, "the session is discarded"  # pylint: disable=protected-access
    nxt = client.get(U, headers=LEASE)
    nb = nxt.json()
    assert nxt.status_code == 404 and nb["error"] == "session_gone", nb
    for word in _cause_words(ev):
        assert word in nb["detail"], (word, nb)
    for key, want in {**fields, "call_ran": False}.items():  # and on the next call's 404
        assert nb.get(key) == want, (key, nb)
