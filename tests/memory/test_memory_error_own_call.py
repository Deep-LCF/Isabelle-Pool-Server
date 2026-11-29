"""A memory error answers its own call only (``docs/MEMORY.md`` §7, sub-decision ①): the next call on
the same session runs, a fill step's memory error stops no other job, no suspension machinery, a
client's log text is no memory error."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import importlib
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.main import app
from server.app.smallstep.internal_models import SmallStepExecuteResult

from tests.fakes.prover import prover_of
from tests.memory.test_memory_api import LEASE, SID, api, poly_line  # noqa: F401  (fixture)
from tests.memory.test_memory_errors import _Job, _Manager, _other, _step, _undo_session
from tests.memory.test_memory_error_scope import _big_mgr, _two_clients, _untouched


# The memory round (design (B), sub-decision ①, owner 2026-11-25: "a"): a memory error answers
# its own call only, at any tier. The failing call is undone as before and answers 503
# ``memory_pressure`` with its facts, ``memory_scope`` and ``retry: unknown``; no other session is
# marked, no fill job is stopped, no kept run is reset, and the next call on the same session runs.
# There is no suspension: no ``suspension`` facts, no ``suspended`` rows (``docs/MEMORY.md``, "A
# memory error").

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
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1, in_node=True, inserted=True
    )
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
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1
    )
    client = api(mgr)
    assert _step(client).status_code == 503
    s.backend.raw.store = ""  # the line is the earlier call's: this call printed none
    s.canned_step = SmallStepExecuteResult(success=True, subgoals=[], execution_time=0.1)
    r = _step(client)
    assert r.status_code == 200 and r.json()["success"] is True, r.json()


def test_a_fill_steps_memory_error_at_critical_stops_nothing_else():
    """The job's own step that ran out of memory is that step's error row; the job goes on to its
    next sorry, as below critical, and no other work stops."""
    from tests.fill.test_fill_job import _JobMgr, _Session, _cmd  # noqa: PLC0415

    cmds = [
        _cmd(2, "lemma", 1),
        _cmd(4, "sorry", 1, col=11),
        _cmd(6, "lemma", 2),
        _cmd(8, "sorry", 2, col=11),
    ]
    replies = {
        (2, 1): {"found": False, "error": "*** Out of memory", "results": []},
        (6, 1): {"found": True, "subgoals": 1, "results": ["Try this: by auto (1 ms)"]},
    }
    s = _Session(replies)
    mgr = _JobMgr()
    mgr.memory_policy.memory_facts = lambda snap=None: {"state": "critical"}  # type: ignore[method-assign]

    async def go() -> Any:
        job = mgr.fill.start_fill(
            s,
            text='lemma a: "A" sorry\nlemma b: "B" sorry\n',
            commands=cmds,
            timeout_s=20,
            max_total_s=600,
            provers="",
            try0_s=0,
        )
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
            for name in (
                "suspend_all",
                "Suspension",
                "admit",
                "post_stopped",
                "suspension_facts",
                "suspended",
                "on_memory_error",
            ):
                assert not hasattr(m, name), (mod, name)


def test_the_memory_facts_carry_no_suspension():
    from tests.memory.test_memory_error_scope import _memory_get, _memory_manager  # noqa: PLC0415

    body = _memory_get(_memory_manager(used_mb=1000.0))
    assert "suspension" not in body, sorted(body)
    for key in ("sessions", "evictable", "leased"):
        for row in body.get(key) or []:
            assert "suspended" not in row, row


# Second fix round (BUILDER_BRIEF_ROUND2_FIXES2.md, 2026-11-23), Part B and C1: memory. The
# reviewer's scratch tests (``r3audit_MEM/snap/tests/test_mem3_scratch.py``) assert the behaviour
# found on ``22733a5``; here each is copied with its assertion inverted.
#
# B1 (MEM3-1): a build's memory failure is decided from process facts only (the build process's
# exit status, with the container's OOM-kill count: ``build_memory``), never from log text that a
# client's theory can shape.

MB = 1024 * 1024


def _bigstep(mgr: Any, theory: str, name: str = "Foo") -> Any:
    app.dependency_overrides[get_session_manager] = lambda: mgr
    try:
        return TestClient(app, raise_server_exceptions=False).post(
            "/api/v1/sessions/bigstep", json={"theory_name": name, "theory": theory, "timeout": 60}
        )
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


KILL_THEORY = (
    "theory Foo imports Main begin\nlemma l: \"''KILL SIGNAL'' = ''x''\" by (rule refl)\nend\n"
)


# ---- B3 (MEM3-3): the facts use the create path's own rule, in a dry run -------------------------


class _IdleSession:
    """An idle unleased pool session: what the relief loop and the facts read."""

    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)

    def __init__(self, rss_mb: float, on_close: Any, leased: bool = False) -> None:
        import uuid  # noqa: PLC0415

        self.session_id = uuid.uuid4()
        self.in_use, self.leased = False, leased
        self.rss_bytes = int(rss_mb * MB)
        self.field, self.lease_id, self.label, self.task_group = "HOL", None, None, None
        self.last_activity = time.time() - 30
        self.background_since = None
        self.closed = False
        self._on_close = on_close

    def close(self) -> None:
        self.closed = True
        self._on_close()


def _create_manager(monkeypatch: Any, reading: dict) -> Any:
    from server.app.core.config import Memory  # noqa: PLC0415
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415
    from tests.memory.test_external_pressure import _FakeGateway, _monitor, _snap  # noqa: PLC0415

    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.read = lambda: _snap(reading["mb"], 14336)  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    sm.gateway = _FakeGateway()
    sm.gateway_life.ensure = lambda: None  # type: ignore[method-assign]

    class _Thy:
        created_files: list = []

        def gen_file(self, name: str, deps: Any) -> Any:
            return type("R", (), {"data": f"{name}.thy", "err": None})()

    sm.thy_init = _Thy()
    return sm


def test_b3_the_facts_follow_the_pool_size(monkeypatch):
    reading = {"mb": 2000.0}
    sm = _create_manager(monkeypatch, reading)
    sm.pool_size = 1
    held = _IdleSession(500, lambda: None, leased=True)
    sm._lru[held.session_id] = held
    assert (
        sm.memory_policy.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]["admit"]
        is False
    )
    held.leased = False  # an idle unleased one: the create would evict it for the slot
    assert (
        sm.memory_policy.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]["admit"]
        is True
    )


# ---- B4 (Q4 (a)): a prover that died at its own cap answers retry unknown ----------------------


def test_b4_a_prover_that_died_after_the_line_answers_retry_unknown(api, tmp_path, monkeypatch):
    from server.app.core import procfs  # noqa: PLC0415
    from tests.memory.test_memory_errors import _step  # noqa: PLC0415

    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc-empty"))
    (tmp_path / "proc-empty").mkdir()
    s, other, mgr = _two_clients("ok")
    s.prover.record_pid("999")
    s.prover.record_heap("size_heap=1")
    s.prover.store_lines_since = lambda since: ["Failed to recover - exiting"]  # type: ignore[method-assign]
    body = _step(api(mgr)).json()
    assert body["error"] == "memory_pressure" and body["state"] == "discarded", body
    assert body["retry"] == "unknown" and body["memory_scope"] == "prover_cap", body
    assert "retry_after_s" not in body


# ---- B5 (Q8): memory management off (no suspension at any setting since the memory round) ---------


def test_b5_with_management_off_a_memory_error_at_critical_suspends_nothing(api):
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.memory.test_memory_errors import _step  # noqa: PLC0415

    s, other, mgr = _two_clients("critical")
    mgr.memory_management_enabled = False
    poly_line(s)
    s.canned_step = SmallStepExecuteResult(
        success=False, error="Out of memory", subgoals=[], execution_time=0.1
    )
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and "suspension" not in body, body  # the call's own answer stays
    _untouched(mgr, other)


# (The B5 test with management on runs the call: tests/test_round2_fixes3_memory.py B4, MEM4-8.)


# ---- B6 (MEM3-4, MEM3-5; mutants A1d, A1f, A1g, A2d, B1b) ----------------------------------------


def test_b6_a_load_memory_error_keeps_the_probe_facts_read_before_its_reset(api):
    s, other, mgr = _two_clients("ok")
    s.prover.record_heap(f"size_heap={1536 * MB}", now=time.time() - 5)
    s.prover.set_rss(2048 * MB, now=time.time() - 5)
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415

    poly_line(s)
    s.canned_step = SmallStepExecuteResult(
        success=False, error="Out of memory", subgoals=[], execution_time=0.1, inserted=True
    )
    r = api(mgr).put(
        f"/api/v1/sessions/{SID}/document",
        json={"text": "theory T imports Main begin lemma x: True by auto end", "report": False},
        headers=LEASE,
    )
    body = r.json()
    assert r.status_code == 503 and body["state"] == "reset", body
    assert body["heap_mb"] == 1536.0 and body["rss_mb"] == 2048.0, body
    assert 4.0 <= body["probe_age_s"] <= 30.0, body


def test_b6_a_read_with_no_post_keeps_the_old_readings_age():
    from server.app.memory import memory_error  # noqa: PLC0415
    from tests.memory.test_memory_errors import _undo_session  # noqa: PLC0415

    s = _undo_session()
    s.prover.record_heap(f"size_heap={1536 * MB}", now=time.time() - 600)
    s.prover.set_rss(2048 * MB, now=time.time() - 900)
    s.prover.record_heap("")  # a read after the step that found no post: the old figures stay
    facts = memory_error.probe_facts(s)
    assert facts["heap_mb"] == 1536.0 and facts["probe_age_s"] >= 599, facts
    assert facts["rss_mb"] == 2048.0 and facts["rss_age_s"] >= 899, facts


def test_b6_a2d_a_timed_out_step_whose_error_is_interrupt_is_a_timeout_at_critical(api):
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.memory.test_memory_errors import _step  # noqa: PLC0415

    s, other, mgr = _two_clients("critical")
    mgr.memory.last_state = "critical"
    s.canned_step = SmallStepExecuteResult(
        success=False,
        subgoals=[],
        execution_time=30.0,
        error="Interrupt",
        timed_out=True,
        inserted=True,
    )
    body = _step(api(mgr)).json()
    assert body["retry"] == "larger_timeout" and body["error_kind"] is None, body
    _untouched(mgr, other)


def test_b6_b1b_a_rise_of_the_oom_kill_count_says_container(api):
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.memory.test_memory_errors import _step  # noqa: PLC0415

    s, other, mgr = _two_clients("ok")
    mgr.memory.oom_kills = lambda: 5  # the kernel killed a process since the server last read 4
    mgr.memory_policy.oom_kills_seen = 4
    poly_line(s)
    s.canned_step = SmallStepExecuteResult(
        success=False, error="Out of memory", subgoals=[], execution_time=0.1
    )
    assert _step(api(mgr)).json()["memory_scope"] == "container"


def test_b6_a1f_a_fill_steps_memory_error_below_critical_stops_no_other_job():
    import asyncio  # noqa: PLC0415
    import contextlib  # noqa: PLC0415

    from tests.fill.test_fill_job import _JobMgr, _Session, _cmd  # noqa: PLC0415
    from tests.memory.test_memory_errors import _Job  # noqa: PLC0415

    mgr = _JobMgr()  # its memory facts say ok
    other_job = _Job()
    sess = _Session({(2, 1): {"found": False, "error": "Out of memory", "results": []}})

    async def go() -> Any:
        job = mgr.fill.start_fill(
            sess,
            text='lemma a: "A" sorry\n',
            commands=[_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=11)],
            timeout_s=20,
            max_total_s=600,
            provers="",
            try0_s=0,
            nitpick_s=0,
        )
        mgr.fill._jobs["other"] = other_job  # pylint: disable=protected-access
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(job.task, 5.0)
        return job

    asyncio.run(go())
    assert other_job.error is None and other_job.cancelled is False
