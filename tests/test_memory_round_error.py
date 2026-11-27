"""The memory round (design (B), sub-decision ①, owner 2026-11-25: "a"): a memory error answers
its own call only, at any tier. The failing call is undone as before and answers 503
``memory_pressure`` with its facts, ``memory_scope`` and ``retry: unknown``; no other session is
marked, no fill job is stopped, no kept run is reset, and the next call on the same session runs.
There is no suspension: no ``suspension`` facts, no ``suspended`` rows (``docs/MEMORY.md``, "A
memory error")."""
from __future__ import annotations

import asyncio
import contextlib
import importlib
import time
from typing import Any

import pytest

from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.test_memory_api import LEASE, SID, api, poly_line  # noqa: F401  (fixture)
from tests.test_round2_decisions_memory import _Job, _Manager, _other, _step, _undo_session

OOM = "*** Out of memory"


def _no_mark(session: Any) -> None:
    assert not any("suspension" in k for k in vars(session)), sorted(vars(session))


def _two(tier: str) -> Any:
    s, other = _undo_session(), _other()
    mgr = _Manager(s, other)
    mgr.tier = tier
    mgr.jobs = {str(other.session_id): _Job()}
    return s, other, mgr


@pytest.mark.parametrize("tier", ["ok", "critical"])
def test_a_memory_error_answers_its_own_call_only(api, tier):
    s, other, mgr = _two(tier)
    other.background_since = time.time() - 5  # another session's kept run
    poly_line(s)
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "rolled_back" and body["retry"] == "unknown", body
    assert body["memory_scope"] == ("container" if tier == "critical" else "prover_cap"), body
    assert "suspension" not in body and "suspend" not in body["detail"], body
    job = mgr.jobs[str(other.session_id)]
    assert job.cancelled is False and job.error is None and mgr.cancelled == []
    assert other.backend.raw.calls == [] and other.background_since is not None  # not reset
    _no_mark(s)
    _no_mark(other)
    assert not hasattr(mgr, "memory_suspension")


def test_the_next_call_on_the_same_session_runs_at_critical(api):
    s, _other_s, mgr = _two("critical")
    poly_line(s)
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1)
    client = api(mgr)
    assert _step(client).status_code == 503
    s.backend.raw.store = ""  # the line is the earlier call's: this call printed none
    s.canned_step = SmallStepExecuteResult(success=True, subgoals=[], execution_time=0.1)
    r = _step(client)
    assert r.status_code == 200 and r.json()["success"] is True, r.json()


def test_a_fill_steps_memory_error_at_critical_stops_nothing_else():
    """The job's own step that ran out of memory is that step's error row; the job goes on to its
    next sorry, as below critical, and no other work stops."""
    from tests.test_fill_job import _JobMgr, _Session, _cmd  # noqa: PLC0415
    cmds = [_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=11), _cmd(6, "lemma", 2),
            _cmd(8, "sorry", 2, col=11)]
    replies = {(2, 1): {"found": False, "error": "*** Out of memory", "results": []},
               (6, 1): {"found": True, "subgoals": 1, "results": ["Try this: by auto (1 ms)"]}}
    s = _Session(replies)
    mgr = _JobMgr()
    mgr.memory_policy.memory_facts = lambda snap=None: {"state": "critical"}  # type: ignore[method-assign]

    async def go() -> Any:
        job = mgr.fill.start_fill(s, text='lemma a: "A" sorry\nlemma b: "B" sorry\n', commands=cmds,
                             timeout_s=20, max_total_s=600, provers="", try0_s=0)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(job.task, 5.0)
        return job

    job = asyncio.run(go())
    assert [c[:2] for c in s.calls] == [(2, 1), (6, 1)], s.calls  # the second sorry was tried
    body = job.to_dict()
    assert body["stopped_by"] is None, body


def test_there_is_no_suspension_machinery():
    from server.app.smallstep import clean_start, session_ops  # noqa: PLC0415
    assert not hasattr(clean_start, "SUSPENSION_MARK")
    assert not hasattr(session_ops, "claim_adds")
    for mod in ("server.app.memory.memory_error", "server.app.memory.memory_error"):
        with contextlib.suppress(ImportError):
            m = importlib.import_module(mod)
            for name in ("suspend_all", "Suspension", "admit", "post_stopped", "suspension_facts",
                         "suspended", "on_memory_error"):
                assert not hasattr(m, name), (mod, name)


def test_the_memory_facts_carry_no_suspension():
    from tests.test_round2_fixes_memory import _memory_get, _memory_manager  # noqa: PLC0415
    body = _memory_get(_memory_manager(used_mb=1000.0))
    assert "suspension" not in body, sorted(body)
    for key in ("sessions", "evictable", "leased"):
        for row in body.get(key) or []:
            assert "suspended" not in row, row
