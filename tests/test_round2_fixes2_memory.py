"""Second fix round (BUILDER_BRIEF_ROUND2_FIXES2.md, 2026-11-23), Part B and C1: memory. The
reviewer's scratch tests (``r3audit_MEM/snap/tests/test_mem3_scratch.py``) assert the behaviour
found on ``22733a5``; here each is copied with its assertion inverted.

B1 (MEM3-1): a build's memory failure is decided from process facts only (the build process's
exit status, and the return code Isabelle records for the build's session in its own build log
database), never from log text that a client's theory can shape.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from server.app.core.config import Server
from server.app.dependencies import get_session_manager
from server.app.main import app
from tests.test_isolation_round2_bigstep import fake_build  # noqa: F401  (fixture)
from tests.test_memory_api import LEASE, SID, api  # noqa: F401  (fixture)
from tests.test_round2_fixes_memory import _big_mgr, _two_clients, _untouched

MB = 1024 * 1024


def _bigstep(mgr: Any, theory: str, name: str = "Foo") -> Any:
    app.dependency_overrides[get_session_manager] = lambda: mgr
    try:
        return TestClient(app, raise_server_exceptions=False).post(
            "/api/v1/sessions/bigstep", json={"theory_name": name, "theory": theory, "timeout": 60})
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


KILL_THEORY = ("theory Foo imports Main begin\n"
               "lemma l: \"''KILL SIGNAL'' = ''x''\" by (rule refl)\nend\n")
KILL_LOG = (b'Build_x FAILED (see also "isabelle build_log -H Error Build_x")\n'
            b'*** Failed to apply initial proof method (line 2 of "Foo.thy"):\n'
            b"*** goal (1 subgoal):\n"
            b"***  1. ''KILL SIGNAL'' = ''x''\n"
            b'*** At command "by" (line 2 of "Foo.thy")\n')
LITERAL_THEORY = ("theory Foo imports Main begin\n"
                  "lemma l: \"True\" using \\<open>exception Size raised\\<close> by simp\nend\n")
LITERAL_LOG = (b'Build_x FAILED (see also "isabelle build_log -H Error Build_x")\n'
               b'*** Failed to retrieve literal fact (line 2 of "/tmp/x/Foo.thy"):\n'
               b"*** exception Size raised\n"
               b'*** At command "using" (line 2 of "/tmp/x/Foo.thy")\n')


# ---- B1 (MEM3-1): process facts only -----------------------------------------------------------


@pytest.mark.parametrize("strict", [False, True], ids=["permissive", "strict"])
@pytest.mark.parametrize("log", [KILL_LOG, LITERAL_LOG], ids=["kill_signal_goal", "literal_fact"])
def test_b1_log_text_a_client_shapes_is_a_plain_failed_build(fake_build, tmp_path, monkeypatch,
                                                              strict, log):
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", not strict)
    mgr, other = _big_mgr(tmp_path, "critical")
    fake_build["rc"], fake_build["out"], fake_build["err"] = 1, log, b""
    r = _bigstep(mgr, KILL_THEORY if log is KILL_LOG else LITERAL_THEORY)
    body = r.json()
    assert r.status_code in (200, 422) and body.get("error") != "memory_pressure", body
    _untouched(mgr, other)  # not even at critical


def test_b1_a_build_process_killed_by_signal_9_is_still_a_memory_error(fake_build, tmp_path):
    mgr, other = _big_mgr(tmp_path, "ok")
    fake_build["rc"], fake_build["err"] = 137, b"some output\n"
    body = _bigstep(mgr, KILL_THEORY).json()
    assert body.get("error") == "memory_pressure" and body["memory_scope"] == "container", body


def _session_db(heaps: Path, session: str, rc: int) -> Path:
    log = heaps / "polyml-test" / "log"
    log.mkdir(parents=True, exist_ok=True)
    db = log / f"{session}.db"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE isabelle_session_info (session_name TEXT PRIMARY KEY, "
                    "return_code INTEGER)")
        con.execute("INSERT INTO isabelle_session_info VALUES (?, ?)", (session, rc))
    return db


def test_b1_the_sessions_own_return_code_in_isabelles_build_db_is_read(tmp_path, monkeypatch):
    from server.app.services import build_memory  # noqa: PLC0415
    monkeypatch.setenv("ISABELLE_HEAPS", str(tmp_path / "heaps"))
    _session_db(tmp_path / "heaps", "Build_x", 137)
    since = time.time() - 5
    assert build_memory.session_return_code("Build_x", since) == 137
    assert build_memory.session_return_code("Build_y", since) is None  # no such session
    assert build_memory.session_return_code("Build_x", time.time() + 60) is None  # stale db
    fact = build_memory.build_memory_fact(1, 137)
    assert fact is not None and "137" in fact
    assert build_memory.build_memory_fact(1, 1) is None and build_memory.build_memory_fact(1, None) is None


def test_b1_no_log_text_reader_is_left_on_the_big_step_path():
    import inspect  # noqa: PLC0415

    from server.app.services import build_memory, build_verify  # noqa: PLC0415
    for mod in (build_memory, build_verify):
        src = inspect.getsource(mod)
        assert "log_memory_line" not in src and "KILL SIGNAL" not in src, mod.__name__


# ---- B2 (MEM3-2): the ledger credits only what the reading does not show freed -------------------


def _ledger_manager(used_mb: float):
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_memory_batch3 import _monitor, _snap  # noqa: PLC0415
    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.last_snapshot = _snap(used_mb, 14336)
    sm.memory_management_enabled = True
    return sm, _snap


def _ended(rss_mb: float) -> Any:
    from tests.test_round2_decisions_memory import _undo_session  # noqa: PLC0415
    s = _undo_session()
    s.rss_bytes = int(rss_mb * MB)
    return s


def test_b2_the_credit_is_whole_while_the_prover_lives_and_none_once_gone(monkeypatch):
    """Superseded rule (fifth fix round B1, owner Q4): the partial credit by the reading's drop is
    gone; a closed session's RSS counts while its prover exists, whatever the reading."""
    from server.app.services import memory_policy as mp  # noqa: PLC0415
    from tests.test_round2_fixes5_memory import live_table, with_prover  # noqa: PLC0415
    table = live_table(monkeypatch)
    monkeypatch.setitem(mp.SESSION_ESTIMATES_MB, "HOL-Analysis", 4096)
    sm, snap = _ledger_manager(11500)
    s = with_prover(_ended(3000), table)
    sm.note_release(s)
    assert sm.pending_release_bytes(snap(11500, 14336)) / MB == 3000
    assert sm.pending_release_bytes(snap(8510, 14336)) / MB == 3000  # a drop changes nothing
    table.discard(s.ml_pid)  # its prover exited: the reading shows the free
    after = snap(8510, 14336)
    assert sm.pending_release_bytes(after) == 0
    raw = sm.memory.can_admit(after, extra_bytes=sm.session_budget_bytes("HOL-Analysis"))
    assert raw is False and sm.admits_session(after, "HOL-Analysis") is False


def test_b2_a_dead_prover_is_credited_nothing(monkeypatch):
    from server.app.services import memory_policy as mp  # noqa: PLC0415
    monkeypatch.setitem(mp.SESSION_ESTIMATES_MB, "HOL-Analysis", 4096)
    sm, snap = _ledger_manager(8500)
    dead = _ended(3000)
    sm._lru[dead.session_id] = dead
    assert sm.discard_dead(dead.session_id, "prover_died") is True
    now = snap(8500, 14336)
    assert sm.pending_release_bytes(now) == 0
    assert sm.admits_session(now, "HOL-Analysis") is False
    assert sm.admission_facts(now)["sessions"]["HOL-Analysis"]["admit"] is False


# ---- B3 (MEM3-3): the facts use the create path's own rule, in a dry run -------------------------


class _IdleSession:
    """An idle unleased pool session: what the relief loop and the facts read."""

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
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_memory_batch3 import _FakeGateway, _monitor, _snap  # noqa: PLC0415
    monkeypatch.setattr(Memory, "EVICTION_SETTLE_S", 0.0)
    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.read = lambda: _snap(reading["mb"], 14336)  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    sm.gateway = _FakeGateway()
    sm._ensure_gateway = lambda: None  # type: ignore[method-assign]

    class _Thy:
        created_files: list = []

        def gen_file(self, name: str, deps: Any) -> Any:
            return type("R", (), {"data": f"{name}.thy", "err": None})()

    sm.thy_init = _Thy()
    return sm


def test_b3_the_facts_admit_where_a_create_would_evict_an_idle_session(monkeypatch):
    import asyncio  # noqa: PLC0415
    reading = {"mb": 11468.0}  # 80 %: the budget rule (+2048 MB) refuses until an eviction
    sm = _create_manager(monkeypatch, reading)
    idle = _IdleSession(2500, lambda: reading.update(mb=reading["mb"] - 2500))
    sm._lru[idle.session_id] = idle
    said = sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]
    assert idle.closed is False  # a dry run evicts nothing

    async def create() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id="L1")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(create())
    assert said["admit"] is True, said
    assert type(got).__name__ == "MemoryAwareSession" and idle.closed
    got.close()


def test_b3_the_facts_follow_the_pool_size(monkeypatch):
    reading = {"mb": 2000.0}
    sm = _create_manager(monkeypatch, reading)
    sm.pool_size = 1
    held = _IdleSession(500, lambda: None, leased=True)
    sm._lru[held.session_id] = held
    assert sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]["admit"] is False
    held.leased = False  # an idle unleased one: the create would evict it for the slot
    assert sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]["admit"] is True


def test_b3_the_headroom_counts_the_release_ledger(monkeypatch):
    reading = {"mb": 9000.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()
    before = sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]["headroom_mb"]
    gone = _IdleSession(1000, lambda: None)
    sm.note_release(gone)
    after = sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]["headroom_mb"]
    assert after == pytest.approx(before + 1000, abs=1), (before, after)


# ---- B4 (Q4 (a)): a prover that died at its own cap answers retry unknown ----------------------


def test_b4_a_prover_that_died_after_the_line_answers_retry_unknown(api, tmp_path, monkeypatch):
    from server.app.services import memory_monitor as mm  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    monkeypatch.setattr(mm, "_PROC_ROOT", str(tmp_path / "proc-empty"))
    (tmp_path / "proc-empty").mkdir()
    s, other, mgr = _two_clients("ok")
    s.record_mem_stats({"pid": "999", "size_heap": "1"})
    s.store_lines_since = lambda since: ["Failed to recover - exiting"]  # type: ignore[method-assign]
    body = _step(api(mgr)).json()
    assert body["error"] == "memory_pressure" and body["state"] == "discarded", body
    assert body["retry"] == "unknown" and body["memory_scope"] == "prover_cap", body
    assert "retry_after_s" not in body


# ---- B5 (Q8): memory management off turns the suspension off -------------------------------------


def test_b5_with_management_off_a_memory_error_at_critical_suspends_nothing(api):
    from server.app.services import memory_suspension  # noqa: PLC0415
    from server.app.services.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    s, other, mgr = _two_clients("critical")
    mgr.memory_management_enabled = False
    s.canned_step = SmallStepExecuteResult(success=False, error="Out of memory", subgoals=[],
                                           execution_time=0.1)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and "suspension" not in body, body  # the call's own answer stays
    _untouched(mgr, other)
    assert memory_suspension.suspended(s) is None


def test_b5_with_management_off_a_marked_session_is_not_refused(api):
    from server.app.services import memory_suspension  # noqa: PLC0415
    from server.app.services import clean_start  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    s, other, mgr = _two_clients("critical")
    mgr.memory_management_enabled = True
    vars(s)[clean_start.SUSPENSION_MARK] = memory_suspension.Suspension(  # as suspend_all marks
        time.time(), "a step ran out of memory (Out of memory)", lambda: mgr.memory_facts(),
        lambda: mgr.memory_management_enabled)
    mgr.memory_management_enabled = False  # turned off since
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["success"] is True, r.json()
    assert memory_suspension.suspended(s) is None


# (The B5 test with management on runs the call: tests/test_round2_fixes3_memory.py B4, MEM4-8.)


# ---- B6 (MEM3-4, MEM3-5; mutants A1d, A1f, A1g, A2d, B1b) ----------------------------------------


def test_b6_every_row_of_the_memory_facts_carries_suspended():
    from server.app.services import clean_start, memory_suspension  # noqa: PLC0415
    from server.app.services.memory_policy import session_facts_row  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _undo_session  # noqa: PLC0415
    s = _undo_session()
    assert session_facts_row(s, time.time())["suspended"] is False
    vars(s)[clean_start.SUSPENSION_MARK] = memory_suspension.Suspension(time.time(), "x", dict)
    assert session_facts_row(s, time.time())["suspended"] is True


def test_b6_a_load_memory_error_keeps_the_probe_facts_read_before_its_reset(api):
    s, other, mgr = _two_clients("ok")
    s.record_mem_stats({"size_heap": str(1536 * MB)}, now=time.time() - 5)
    s.set_rss(2048 * MB, now=time.time() - 5)
    from server.app.services.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    s.canned_step = SmallStepExecuteResult(success=False, error="Out of memory", subgoals=[],
                                           execution_time=0.1, inserted=True)
    r = api(mgr).put(f"/api/v1/sessions/{SID}/document",
                     json={"text": "theory T imports Main begin lemma x: True by auto end",
                           "report": False}, headers=LEASE)
    body = r.json()
    assert r.status_code == 503 and body["state"] == "reset", body
    assert body["heap_mb"] == 1536.0 and body["rss_mb"] == 2048.0, body
    assert 4.0 <= body["probe_age_s"] <= 30.0, body


def test_b6_a_failed_probe_keeps_the_old_readings_age():
    from server.app.services import memory_suspension  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _undo_session  # noqa: PLC0415
    s = _undo_session()
    s.record_mem_stats({"size_heap": str(1536 * MB)}, now=time.time() - 600)
    s.set_rss(2048 * MB, now=time.time() - 900)
    s.record_mem_stats({"error": "probe timed out"})  # a probe after the step that read nothing
    facts = memory_suspension.probe_facts(s)
    assert facts["heap_mb"] == 1536.0 and facts["probe_age_s"] >= 599, facts
    assert facts["rss_mb"] == 2048.0 and facts["rss_age_s"] >= 899, facts


def test_b6_a2d_a_timed_out_step_whose_error_is_interrupt_is_a_timeout_at_critical(api):
    from server.app.services.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    s, other, mgr = _two_clients("critical")
    mgr.memory.last_state = "critical"
    s.canned_step = SmallStepExecuteResult(success=False, subgoals=[], execution_time=30.0,
                                           error="Interrupt", timed_out=True, inserted=True)
    body = _step(api(mgr)).json()
    assert body["retry"] == "larger_timeout" and body["error_kind"] is None, body
    _untouched(mgr, other)


def test_b6_a1d_an_indented_first_line_is_no_message_head():
    from server.app.services.success_checker import classify_error_kind  # noqa: PLC0415
    assert classify_error_kind("Out of memory") == "memory"
    assert classify_error_kind("   Out of memory") is None
    assert classify_error_kind("***  Out of memory") is None


def test_b6_a1g_a_memory_message_after_the_first_counts(api):
    from server.app.services.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    s, other, mgr = _two_clients("ok")
    s.canned_step = SmallStepExecuteResult(
        success=False, error="Failed to finish proof", subgoals=[], execution_time=0.1,
        messages=[{"sev": "error", "text": "Failed to finish proof"},
                  {"sev": "error", "text": "Out of memory"}])
    assert _step(api(mgr)).json().get("error") == "memory_pressure"


def test_b6_b1b_a_rise_of_the_oom_kill_count_says_container(api):
    from server.app.services.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    s, other, mgr = _two_clients("ok")
    mgr.memory.oom_kills = lambda: 5  # the kernel killed a process since the server last read 4
    mgr._oom_kills_seen = 4
    s.canned_step = SmallStepExecuteResult(success=False, error="Out of memory", subgoals=[],
                                           execution_time=0.1)
    assert _step(api(mgr)).json()["memory_scope"] == "container"


def test_b6_a1f_a_fill_steps_memory_error_below_critical_stops_no_other_job():
    import asyncio  # noqa: PLC0415
    import contextlib  # noqa: PLC0415

    from tests.test_fill_job import _JobMgr, _Session, _cmd  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _Job  # noqa: PLC0415
    mgr = _JobMgr()  # its memory facts say ok
    other_job = _Job()
    sess = _Session({(2, 1): {"found": False, "error": "Out of memory", "results": []}})

    async def go() -> Any:
        job = mgr.start_fill(sess, text='lemma a: "A" sorry\n',
                             commands=[_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=11)],
                             timeout_s=20, max_total_s=600, provers="", try0_s=0, nitpick_s=0)
        mgr._jobs()["other"] = other_job
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(job.task, 5.0)
        return job

    asyncio.run(go())
    assert other_job.error is None and other_job.cancelled is False
