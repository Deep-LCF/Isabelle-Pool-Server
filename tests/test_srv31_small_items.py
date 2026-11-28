"""SRV-31 (round 3, U12 (a)-(c); IR-13a-c). No Isabelle: fakes only.

(a) A phase read that times out is abandoned and counted; while every worker holds one (a
    hung JVM) the death check answers "unknown" at once instead of queueing behind them.
(b) The document route and the fill POST read their report inside the operation, not after
    the lock is released (another request could have replaced it meanwhile).
(c) Every read getter waits on the backend with a bound: its JVM budget plus the grace.
"""

from __future__ import annotations

import threading
import time
from typing import Any, List

import pytest

from server.app.main import app
from server.app.memory import session_memory
from server.app.gateway import backend_waits

from tests.test_memory_api import LEASE, SID, _Manager, _session  # noqa: F401  (harness + fixture)
from tests.test_memory_api import api  # noqa: F401  pylint: disable=unused-import


def test_a_phase_read_that_times_out_is_abandoned_and_the_cap_answers_at_once() -> None:
    gate = threading.Event()
    before = dict(session_memory.PHASE_READS)
    try:
        for _ in range(4):  # a hung JVM: every worker held
            assert session_memory.read_phase(lambda: gate.wait(30) and "Ready", 0.05) is None
        assert session_memory.PHASE_READS["abandoned"] == before["abandoned"] + 4
        t0 = time.monotonic()
        assert session_memory.read_phase(lambda: "Ready", 5.0) is None  # unknown, no queueing
        assert time.monotonic() - t0 < 0.5
    finally:
        gate.set()
    deadline = time.monotonic() + 5
    while session_memory.PHASE_READS["in_flight"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert session_memory.read_phase(lambda: "Ready", 5.0) == "Ready"


def test_the_document_route_reports_what_its_own_load_produced(api, monkeypatch) -> None:  # noqa: F811
    sess = _session()
    mine = {"report": {"success": True, "timed_out": False, "commands": [{"i": 0, "kind": "mine"}]}}

    def load_document(*a: Any, **k: Any) -> Any:
        sess.last_chunk_report = mine
        return sess.canned_step

    release = sess._release_request  # pylint: disable=protected-access

    def release_and_overwrite() -> None:  # another operation writes right after the lock frees
        release()
        sess.last_chunk_report = {"report": {"commands": [{"i": 0, "kind": "theirs"}]}}

    sess.load_document = load_document  # type: ignore[method-assign]
    sess._release_request = release_and_overwrite  # type: ignore[method-assign]  # pylint: disable=protected-access
    monkeypatch.setattr(app.state, "session_manager", _Manager(sess), raising=False)
    r = api(_Manager(sess)).put(f"/api/v1/sessions/{SID}/document",
                                json={"text": "theory T imports Main begin\n", "report": True},
                                headers=LEASE)
    assert r.status_code == 200, r.text
    assert r.json()["report"]["commands"][0]["kind"] == "mine"


GETTERS = [("open_subgoals", (), "subgoals"), ("local_facts", (), "local_facts"),
           ("global_facts", (5,), "global_facts"), ("in_proof", (), "subgoals"),
           ("get_source", (), "subgoals"), ("command_at_line", (1,), "subgoals"),
           ("goals_at_line", (1,), "subgoals"), ("hover_at", (1, 1), "subgoals"),
           ("definition_at", (1, 1), "subgoals"), ("save_state", (), "checkpoint_save"),
           ("restore_state", (1,), "checkpoint_restore"), ("rollback", (), "rollback")]


@pytest.mark.parametrize("name,args,budget", GETTERS, ids=[g[0] for g in GETTERS])
def test_every_read_getter_waits_with_a_bound(name: str, args: Any, budget: str) -> None:
    sess, seen = _session(), []  # type: ignore[var-annotated]

    def record(fn: Any, timeout: Any = None, reads: bool = False) -> Any:
        seen.append(timeout)
        return "{}" if name in ("command_at_line", "goals_at_line", "hover_at", "definition_at") else []

    sess._call_backend = record  # type: ignore[method-assign]  # pylint: disable=protected-access
    getattr(sess, name)(*args)
    assert seen == [backend_waits.budget_wait_s(budget)], (name, seen)


def test_current_thy_waits_with_a_bound() -> None:
    sess, seen = _session(), []  # type: ignore[var-annotated]
    sess._call_backend = lambda fn, timeout=None, reads=False: seen.append(timeout) or "T"  # type: ignore[method-assign]  # pylint: disable=protected-access
    assert sess.current_thy == "T" and seen == [backend_waits.budget_wait_s("subgoals")]
