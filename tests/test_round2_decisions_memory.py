"""Owner's decision 1 on isolation round 2's open items (2026-11-20): a memory error.

"The rollback is necessary, but another auto action after a certain timeout is a no go. When
memory error occurs, all incremental actions should be immediately suspended." With the owner's
answers: a step, chunk, load, theory entry, fill load or big-step build that ran out of memory
is undone and answers 503 ``memory_pressure`` (``retry: unknown``); any memory error suspends
EVERY session (fill jobs cancelled, kept runs reset); a suspended session refuses a call that
adds text while memory is critical; no timer ends a suspension, only the caller's next call
when memory is below critical; running steps finish; rollback, restore and reads still run.
"""
from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List

import pytest

try:
    from server.app.services import memory_suspension
except ImportError:  # before decision 1: each test fails on its own assertion, not on collection
    memory_suspension = None  # type: ignore[assignment]
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.test_memory_api import FACTS, LEASE, SID, _Raw, _session, api  # noqa: F401  (fixture)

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
    """Enough of SessionManager for the routes and the suspension: a registry of sessions, a
    fill job registry, the memory facts (``tier`` switches them) and a recorded cancel."""

    def __init__(self, *sessions: Any) -> None:
        from tests.test_memory_api import _Monitor  # noqa: PLC0415
        self.memory = _Monitor()
        self.tier = "critical"  # a suspension needs it (round 2 fixes, decision 1 (a))
        self._lock = threading.Lock()
        self._lru = OrderedDict((str(s.session_id), s) for s in sessions)
        self.jobs: Dict[str, _Job] = {}
        self.cancelled: List[str] = []
        self.idle_timeout, self.max_lease_age = 1800.0, 7200.0
        self.discarded: List[str] = []

    def _jobs(self) -> Dict[str, _Job]:
        return self.jobs

    async def cancel_job(self, sid: Any, session: Any = None, why: Any = None, **_kw: Any) -> bool:
        self.cancelled.append(str(sid))
        job = self.jobs[str(sid)]
        job.cancelled, job.error, job.status = True, why or job.error, "error"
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


def _undo_session() -> Any:
    s = _session()
    s.backend.raw = _RawUndo()
    return s


def _other(sid: str = "22222222-2222-2222-2222-222222222222") -> Any:
    import uuid  # noqa: PLC0415
    s = _undo_session()
    s.session_id = uuid.UUID(sid)
    return s


def _step(client: Any) -> Any:
    return client.post(f"/api/v1/sessions/{SID}/commands", json={"command": "by auto"},
                       headers=LEASE)


def _assert_503(r: Any, state: str, what: str) -> Dict[str, Any]:
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == state and body["retry"] == "unknown", body
    assert "retry_after_s" not in body and "Retry-After" not in r.headers, body
    assert body["suspension"]["cause"].startswith(what), body
    assert "ran out of memory" in body["detail"] and "suspend" in body["detail"], body
    return body


# ---- the call that ran out of memory: undone, 503 -------------------------------------------


def test_r1_a_kept_step_that_ran_out_of_memory_is_rolled_back_and_answers_503(api):
    s = _undo_session()
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    body = _assert_503(_step(api(_Manager(s))), "rolled_back", "a step ran out of memory")
    assert s.backend.raw.calls == ["rollback"]
    assert "Out of memory" in body["suspension"]["cause"] and SID not in body["suspension"]["cause"]


def test_r1_a_step_the_backend_never_kept_answers_unchanged(api):
    s = _undo_session()
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1)
    _assert_503(_step(api(_Manager(s))), "unchanged", "a step")
    assert s.backend.raw.calls == []


def test_r1_a_chunk_that_ran_out_of_memory_answers_503_rolled_back(api):
    s = _undo_session()
    s.canned_chunk = {"report": {"success": False, "timed_out": False, "commands": [
        {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []},
        {"i": 1, "line": 2, "kind": "by", "status": "failed",
         "messages": [{"sev": "error", "text": "exception Size raised (line 2)"}]}]},
        "execution_time": 0.2}
    r = api(_Manager(s)).post(f"/api/v1/sessions/{SID}/verify_chunk",
                              json={"chunk": "lemma x: True by auto"}, headers=LEASE)
    _assert_503(r, "rolled_back", "a chunk")


def test_r1_a_load_that_ran_out_of_memory_resets_the_document_and_answers_503(api):
    s = _undo_session()
    s.canned_step = SmallStepExecuteResult(success=False, error="Run out of store", subgoals=[],
                                           execution_time=0.1)
    r = api(_Manager(s)).put(f"/api/v1/sessions/{SID}/document",
                             json={"text": "theory T imports Main begin end"}, headers=LEASE)
    _assert_503(r, "reset", "a document load")
    assert s.backend.raw.calls == ["reset"]


def test_r1_an_ordinary_failure_is_still_a_200(api):
    s = _undo_session()
    s.canned_step = SmallStepExecuteResult(success=False, error="Failed to finish proof",
                                           subgoals=[], execution_time=0.1, in_node=True)
    r = _step(api(_Manager(s)))
    assert r.status_code == 200 and r.json()["retry"] == "change_input"
    assert s.backend.raw.calls == [] and memory_suspension.suspended(s) is None


# ---- every session suspended ------------------------------------------------------------


def test_r1_a_memory_error_suspends_every_session_and_stops_every_fill_job(api):
    s, other = _undo_session(), _other()
    mgr = _Manager(s, other)
    mgr.jobs = {str(other.session_id): _Job()}
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1)
    _assert_503(_step(api(mgr)), "unchanged", "a step")
    assert memory_suspension.suspended(s) is not None
    assert memory_suspension.suspended(other) is not None
    job = mgr.jobs[str(other.session_id)]
    assert "ran out of memory" in job.error and str(SID) not in job.error  # said at once
    assert job.status in ("running", "error")  # "error" once its stop has waited for its steps


def test_r1_a_kept_background_run_is_reset_by_the_suspension():
    other = _other()
    other.background_since = time.time() - 5
    mgr = _Manager(other)

    async def run() -> None:
        memory_suspension.suspend_all(mgr, "a step ran out of memory (Out of memory)")
        for _ in range(50):
            await asyncio.sleep(0.02)
            if other.backend.raw.calls:
                break

    asyncio.run(run())
    assert other.backend.raw.calls == ["reset"] and other.background_since is None
    assert "memory error" in (other.fresh_reason or ""), other.fresh_reason


# ---- a suspended session: refused while critical, no timer ---------------------------------


def _suspended(mgr: Any, s: Any) -> None:
    vars(s)["memory_suspension"] = memory_suspension.Suspension(
        time.time(), "a step ran out of memory (Out of memory)", lambda: mgr.memory_facts())


def test_r1_a_suspended_session_refuses_a_step_while_memory_is_critical(api):
    s = _undo_session()
    mgr = _Manager(s)
    mgr.tier = "critical"
    _suspended(mgr, s)
    ran: List[str] = []
    s.execute_command = lambda *a, **k: ran.append("step") or s.canned_step  # type: ignore[method-assign]
    r = _step(api(mgr))
    body = _assert_503(r, "unchanged", "a step ran out of memory")
    assert "nothing ran" in body["detail"] and ran == []
    assert memory_suspension.suspended(s) is not None  # still suspended: no timer, no lift


def test_r1_the_callers_next_call_ends_the_suspension_once_memory_is_not_critical(api):
    s = _undo_session()
    mgr = _Manager(s)
    mgr.tier = "warning"
    _suspended(mgr, s)
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["success"] is True, r.json()
    assert memory_suspension.suspended(s) is None


@pytest.mark.parametrize("route", ["verify_chunk", "document", "enter_theory/T", "diagnostic",
                                   "fill_sorries"])
def test_r1_every_call_that_adds_text_is_refused(api, route):
    s = _undo_session()
    mgr = _Manager(s)
    mgr.tier = "critical"
    _suspended(mgr, s)
    method = "put" if route == "document" else "post"
    body = {"verify_chunk": {"chunk": "lemma x: True by simp"},
            "document": {"text": "theory T imports Main begin end"},
            "enter_theory/T": None, "diagnostic": {"command": "thm refl"},
            "fill_sorries": {"text": "theory T imports Main begin lemma x: True sorry end"}}[route]
    r = getattr(api(mgr), method)(f"/api/v1/sessions/{SID}/{route}", json=body, headers=LEASE)
    _assert_503(r, "unchanged", "a step ran out of memory")


def test_r1_rollback_still_runs_on_a_suspended_session(api):
    s = _undo_session()
    mgr = _Manager(s)
    mgr.tier = "critical"
    _suspended(mgr, s)
    r = api(mgr).post(f"/api/v1/sessions/{SID}/rollback", headers=LEASE)
    assert r.status_code != 503, r.json()
    assert memory_suspension.suspended(s) is not None


def test_r1_a_big_step_build_that_ran_out_of_memory_answers_503_and_suspends(api, tmp_path):
    from tests.test_isolation_round2_bigstep import _BigStepManager, _post  # noqa: PLC0415
    s = _undo_session()

    class _Big(_BigStepManager, _Manager):
        def __init__(self) -> None:
            _Manager.__init__(self, s)
            _BigStepManager.__init__(self, tmp_path)

    import server.app.bigstep.build_verify as bv  # noqa: PLC0415

    async def oom_build(*a: Any, **k: Any) -> Any:
        from server.app.smallstep.internal_models import BigStepExecuteResult  # noqa: PLC0415
        return BigStepExecuteResult(success=False, error="*** Out of memory", retry="change_input",
                                    execution_time=0.1, theory_verified=False,
                                    error_kind="memory")  # a process fact said so (B1, MEM3-1)

    mgr = _Big()
    mgr.verifier.verify = oom_build  # type: ignore[method-assign]
    r = _post(api(mgr))
    assert bv  # the real route over a faked verifier
    _assert_503(r, "unchanged", "a big-step build")
    assert memory_suspension.suspended(s) is not None


def test_r1_a_fill_step_that_ran_out_of_memory_stops_the_job():
    """A fill job's own sledgehammer step that ran out of memory suspends every session: the
    job stops (status error, its error says why) and its next sorry is not tried."""
    import contextlib  # noqa: PLC0415

    from tests.test_fill_job import _JobMgr, _Session, _cmd  # noqa: PLC0415
    cmds = [_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=11), _cmd(6, "lemma", 2),
            _cmd(8, "sorry", 2, col=11)]
    replies = {(2, 1): {"found": False, "error": "*** Out of memory", "results": []},
               (6, 1): {"found": True, "subgoals": 1, "results": ["Try this: by auto (1 ms)"]}}
    s = _Session(replies)
    mgr = _JobMgr()
    mgr.memory_facts = lambda snap=None: {"state": "critical"}  # type: ignore[method-assign]

    async def go() -> Any:
        job = mgr.start_fill(s, text='lemma a: "A" sorry\nlemma b: "B" sorry\n', commands=cmds,
                             timeout_s=20, max_total_s=600, provers="", try0_s=0)
        with contextlib.suppress(asyncio.CancelledError):  # the suspension cancels its task
            await asyncio.wait_for(job.task, 5.0)
        return job

    job = asyncio.run(go())
    body = job.to_dict()
    assert body["status"] == "error" and "ran out of memory" in (body["error"] or ""), body
    assert [c[:2] for c in s.calls] == [(2, 1)], s.calls  # the second sorry was not tried
    assert "not tried" in (body["results"][1]["reason"] or ""), body["results"][1]


def test_r1_a_theory_entry_that_ran_out_of_memory_answers_503(api):
    from server.app.errors import SessionError  # noqa: PLC0415
    s = _undo_session()

    def oom(*a: Any, **k: Any) -> Any:
        raise SessionError("theory header failed: *** Out of memory")

    s.enter_thy = oom  # type: ignore[method-assign]
    r = api(_Manager(s)).post(f"/api/v1/sessions/{SID}/enter_theory/T", headers=LEASE)
    _assert_503(r, "rolled_back", "a theory entry")
