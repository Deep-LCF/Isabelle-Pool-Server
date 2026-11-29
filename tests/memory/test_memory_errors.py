"""A memory error is decided by the prover's own records and answers its own call only
(``memory/memory_error.py``, ``docs/MEMORY.md`` §7): Poly/ML's out-of-store line since the call
began, an unreadable record said so, no message text deciding it, nothing else stopped."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List

import pytest

from server.app.memory.memory_policy import MemoryPolicy
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.memory.test_memory_api import (
    FACTS,
    LEASE,
    POLY_LINE,
    SID,
    _Raw,
    _session,
    api,
    poly_line,
)

# Owner's decision 1 on isolation round 2's open items (2026-11-20): a memory error. A step,
# chunk, load, theory entry, fill load or big-step build that ran out of memory is undone and
# answers 503 ``memory_pressure`` (``retry: unknown``). Its server-wide part (every session
# suspended) was removed by the memory round (sub-decision ①, owner 2026-11-25: "a"): the error
# answers its own call only (``tests/test_memory_round_error.py``); the tests of the suspension
# went with it.

OOM = "*** Out of memory"


class _RawUndo(_Raw):
    """The fake backend's raw side, recording the undo calls."""

    def __init__(self) -> None:
        self.calls: List[str] = []

    def rollback(self) -> Any:
        self.calls.append("rollback")
        return None

    def reset(self) -> Any:
        self.calls.append("reset")
        return None

    def node_settled(self, _ms: int) -> bool:
        return False


class _Job:
    def __init__(self) -> None:
        self.status, self.error, self.cancelled, self.task = "running", None, False, None


class _Manager:
    """Enough of SessionManager for the routes: a registry of sessions, a
    fill job registry, the memory facts (``tier`` switches them) and a recorded cancel."""

    gateway = None  # the pool's gateway JVM: none in this fake
    fill = property(lambda self: self)  # the pool and its fill job registry, in one fake

    def __init__(self, *sessions: Any) -> None:
        from tests.memory.test_memory_api import _Monitor  # noqa: PLC0415

        self.memory = _Monitor()
        self.tier = "critical"  # the tier a memory error is read at (memory_scope container)
        self._lock = threading.Lock()
        self._lru = OrderedDict((str(s.session_id), s) for s in sessions)
        self.jobs: Dict[str, _Job] = {}
        self.cancelled: List[str] = []
        self.idle_timeout, self.max_lease_age = 1800.0, 7200.0
        self.discarded: List[str] = []
        self.memory_policy = MemoryPolicy(self)  # the pool's memory policy, with these facts
        self.memory_policy.memory_facts = self.memory_facts

    def _jobs(self) -> Dict[str, _Job]:
        return self.jobs

    async def cancel_job(
        self, sid: Any, session: Any = None, final: bool = False, stopped_by: Any = None
    ) -> bool:
        self.cancelled.append(str(sid))
        job = self.jobs[str(sid)]
        job.cancelled, job.status = True, "error"
        return True

    def get_session(self, session_id, lease_id=None, require_lease=True):
        s = self._lru[str(session_id)]
        if not s.leased:
            s.acquire_lease(lease_id)
        return s

    def memory_facts(self, *a: Any, **k: Any) -> Dict[str, Any]:
        return {**FACTS, "state": self.tier}

    def discard_dead(self, session_id, reason="prover_died"):
        self.discarded.append(str(session_id))
        return True

    def fill_job(self, session_id: Any) -> Any:
        return None


def _undo_session(line: Any = None) -> Any:
    """A session whose undo calls are recorded; ``line``: Poly/ML printed this out-of-store line
    (a memory error is read from it, never from a message's text)."""
    s = _session()
    s.backend.raw = _RawUndo()
    if line:
        poly_line(s, line)
    return s


def _other(sid: str = "22222222-2222-2222-2222-222222222222") -> Any:
    import uuid  # noqa: PLC0415

    s = _undo_session()
    s.session_id = uuid.UUID(sid)
    return s


def _step(client: Any) -> Any:
    return client.post(
        f"/api/v1/sessions/{SID}/commands", json={"command": "by auto"}, headers=LEASE
    )


def _assert_503(r: Any, state: str, what: str) -> Dict[str, Any]:
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == state and body["retry"] == "unknown", body
    assert "retry_after_s" not in body and "Retry-After" not in r.headers, body
    assert body["detail"].startswith(what) and "ran out of memory" in body["detail"], body
    assert "suspension" not in body and "suspend" not in body["detail"], body
    return body


# ---- the call that ran out of memory: undone, 503 -------------------------------------------


def test_r1_a_kept_step_that_ran_out_of_memory_is_rolled_back_and_answers_503(api):
    s = _undo_session(POLY_LINE)
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1, in_node=True, inserted=True
    )
    body = _assert_503(_step(api(_Manager(s))), "rolled_back", "a step ran out of memory")
    assert s.backend.raw.calls == ["rollback"]
    assert POLY_LINE in body["detail"]


def test_r1_a_step_the_backend_never_kept_answers_unchanged(api):
    s = _undo_session(POLY_LINE)
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1
    )
    _assert_503(_step(api(_Manager(s))), "unchanged", "a step")
    assert s.backend.raw.calls == []


def test_r1_a_chunk_that_ran_out_of_memory_answers_503_rolled_back(api):
    s = _undo_session(POLY_LINE)
    s.canned_chunk = {
        "report": {
            "success": False,
            "timed_out": False,
            "commands": [
                {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []},
                {
                    "i": 1,
                    "line": 2,
                    "kind": "by",
                    "status": "failed",
                    "messages": [{"sev": "error", "text": "exception Size raised (line 2)"}],
                },
            ],
        },
        "execution_time": 0.2,
    }
    r = api(_Manager(s)).post(
        f"/api/v1/sessions/{SID}/verify_chunk",
        json={"chunk": "lemma x: True by auto"},
        headers=LEASE,
    )
    _assert_503(r, "rolled_back", "a chunk")


def test_r1_a_load_that_ran_out_of_memory_resets_the_document_and_answers_503(api):
    s = _undo_session(POLY_LINE)
    s.canned_step = SmallStepExecuteResult(
        success=False, error="Run out of store", subgoals=[], execution_time=0.1
    )
    r = api(_Manager(s)).put(
        f"/api/v1/sessions/{SID}/document",
        json={"text": "theory T imports Main begin end"},
        headers=LEASE,
    )
    _assert_503(r, "reset", "a document load")
    assert s.backend.raw.calls == ["reset"]


def test_r1_an_ordinary_failure_is_still_a_200(api):
    s = _undo_session()
    s.canned_step = SmallStepExecuteResult(
        success=False, error="Failed to finish proof", subgoals=[], execution_time=0.1, in_node=True
    )
    r = _step(api(_Manager(s)))
    assert r.status_code == 200 and r.json()["retry"] == "change_input"
    assert s.backend.raw.calls == []


def test_r1_a_big_step_build_that_ran_out_of_memory_answers_503(api, tmp_path):
    from tests.bigstep.test_bigstep_answers import _BigStepManager, _post  # noqa: PLC0415

    s = _undo_session()

    class _Big(_BigStepManager, _Manager):
        def __init__(self) -> None:
            _Manager.__init__(self, s)
            _BigStepManager.__init__(self, tmp_path)

    import server.app.bigstep.build_verify as bv  # noqa: PLC0415

    async def oom_build(*a: Any, **k: Any) -> Any:
        from server.app.smallstep.internal_models import BigStepExecuteResult  # noqa: PLC0415

        return BigStepExecuteResult(
            success=False,
            error="*** Out of memory",
            retry="change_input",
            execution_time=0.1,
            theory_verified=False,
            error_kind="memory",
        )  # a process fact said so (B1, MEM3-1)

    mgr = _Big()
    mgr.verifier.verify = oom_build  # type: ignore[method-assign]
    r = _post(api(mgr))
    assert bv  # the real route over a faked verifier
    _assert_503(r, "unchanged", "a big-step build")


def test_r1_a_theory_entry_that_ran_out_of_memory_answers_503(api):
    from server.app.errors import SessionError  # noqa: PLC0415

    s = _undo_session(POLY_LINE)

    def oom(*a: Any, **k: Any) -> Any:
        raise SessionError("theory header failed: *** Out of memory")

    s.enter_thy = oom  # type: ignore[method-assign]
    r = api(_Manager(s)).post(f"/api/v1/sessions/{SID}/enter_theory/T", headers=LEASE)
    _assert_503(r, "rolled_back", "a theory entry")
