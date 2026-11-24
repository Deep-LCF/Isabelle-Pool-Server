"""Round 2 fixes, Part A (reviewer's brief BUILDER_BRIEF_ROUND2_FIXES.md, 2026-11-21): decision 1
revised. The reviewer's scratch tests (``r2audit_MEM/snap/tests/test_mem2_scratch.py`` S1–S3,
S9, S9c; ``r2audit_FILL``; ``r2audit_BIG``) assert the behaviour found on ``d727f23``; here each is
copied with its assertion inverted.

A1 (H1): the server-wide part of a suspension runs only when the memory tier is critical at that
moment, and a pattern counts only at the head of an error message, never inside a printed goal;
``Interrupt`` only as the whole message.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from server.app.services import memory_suspension
from server.app.services.internal_models import SmallStepExecuteResult
from server.app.services import success_checker
from server.app.services.success_checker import classify_error_kind
from tests.test_isolation_round2_bigstep import _BigStepManager, fake_build  # noqa: F401
from tests.test_memory_api import LEASE, SID, api  # noqa: F401  (fixture)
from tests.test_round2_decisions_memory import _Job, _Manager, _other, _step, _undo_session

# An ordinary failed proof: Isabelle prints the goal in the error, and this goal quotes a string.
HONEST_FAIL = ("Failed to finish proof⌂:\ngoal (1 subgoal):\n"
               " 1. error_text Oom = ''Out of memory''")
# An ordinary failed proof whose goal names a constant with the word `interrupt`.
INTERRUPT_GOAL = ("Failed to apply initial proof method⌂:\ngoal (1 subgoal):\n"
                  " 1. interrupt_enabled s ⟹ handler_ok s")
OOM = "Out of memory"


def _two_clients(tier: str = "ok"):
    s, other = _undo_session(), _other()
    mgr = _Manager(s, other)
    mgr.tier = tier
    mgr.jobs = {str(other.session_id): _Job()}  # the other client's fill job runs
    return s, other, mgr


def _untouched(mgr: Any, other: Any) -> None:
    job = mgr.jobs[str(other.session_id)]
    assert job.cancelled is False and job.error is None, job.error
    assert memory_suspension.suspended(other) is None


# ---- A1: the matching rule -------------------------------------------------------------------


def test_a1_a_pattern_counts_only_at_the_head_of_a_message():
    assert classify_error_kind("Out of memory") == "memory"
    assert classify_error_kind("*** Run out of store - interrupting threads") == "memory"
    assert classify_error_kind('exception Size raised (line 12 of "x.ML")') == "memory"
    assert classify_error_kind('Foo.thy:3:5: Out of memory') == "memory"
    assert classify_error_kind(HONEST_FAIL) is None
    assert classify_error_kind("Failed: ''Out of memory'' is not a fact") is None
    assert classify_error_kind("out of memory") is None  # Poly/ML's own spelling only


def test_a1_interrupt_counts_only_as_the_whole_message_at_critical():
    assert classify_error_kind("Interrupt", memory_state="critical") == "memory"
    assert classify_error_kind("Interrupt", memory_state="ok") is None
    assert classify_error_kind(INTERRUPT_GOAL, memory_state="critical") is None
    assert classify_error_kind("Undefined fact: interrupt_handler", memory_state="critical") is None


def test_a1_no_log_text_reader_remains():
    """A build's log carries the client's text: no log line decides memory (second fix round
    B1, MEM3-1); the log reader of A7 is gone."""
    assert not hasattr(success_checker, "log_memory_line")


# ---- A1: S1–S3 inverted: a quoted pattern is a plain failed proof ---------------------------


def test_a1_s1_an_honest_failed_proof_quoting_the_words_is_a_plain_failure(api):
    s, other, mgr = _two_clients()
    s.canned_step = SmallStepExecuteResult(success=False, error=HONEST_FAIL, subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body
    assert s.backend.raw.calls == []  # kept, as any failed permissive step
    _untouched(mgr, other)


def test_a1_s1b_the_same_failure_in_a_chunk_is_a_plain_failure(api):
    s, other, mgr = _two_clients()
    s.canned_chunk = {"report": {"success": False, "timed_out": False, "commands": [
        {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []},
        {"i": 1, "line": 2, "kind": "by", "status": "failed",
         "messages": [{"sev": "error", "text": HONEST_FAIL}]}]}, "execution_time": 0.2}
    r = api(mgr).post(f"/api/v1/sessions/{SID}/verify_chunk",
                      json={"chunk": "lemma x: \"error_text Oom = ''Out of memory''\" by simp"},
                      headers=LEASE)
    assert r.status_code == 200 and r.json()["retry"] == "change_input", r.json()
    _untouched(mgr, other)


def test_a1_s1c_a_memory_error_below_critical_resets_no_other_kept_run():
    s, other, mgr = _two_clients("ok")
    other.background_since = time.time() - 5

    async def run() -> Any:
        exc = await memory_suspension.failed(mgr, what="a step",
                                             state=memory_suspension.State.UNCHANGED,
                                             error_text=OOM)
        await asyncio.sleep(0.2)
        return exc

    exc = asyncio.run(run())
    assert exc.status == 503 and "suspension" not in exc.extra()
    assert "not critical" in str(exc) and "only this call" in str(exc)
    assert other.backend.raw.calls == [] and other.background_since is not None
    _untouched(mgr, other)


def test_a1_s2_a_goal_naming_interrupt_at_the_critical_tier_is_a_plain_failure(api):
    s, other, mgr = _two_clients("critical")
    mgr.memory.last_state = "critical"
    s.canned_step = SmallStepExecuteResult(success=False, error=INTERRUPT_GOAL, subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["retry"] == "change_input", r.json()
    _untouched(mgr, other)


def test_a1_s3_a_bigstep_whose_proof_fails_on_such_a_goal_is_unsolved(api, fake_build, tmp_path):
    s, other, _ = _two_clients()

    class _Big(_BigStepManager, _Manager):
        def __init__(self) -> None:
            _Manager.__init__(self, s, other)
            _BigStepManager.__init__(self, tmp_path)

    mgr = _Big()
    mgr.jobs = {str(other.session_id): _Job()}
    fake_build["rc"] = 1
    fake_build["err"] = ("*** " + HONEST_FAIL.replace("\n", "\n*** ") +
                         "\n*** At command \"by\" (line 3 of \"Foo.thy\")\n").encode()
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    r = _post(api(mgr))
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body
    _untouched(mgr, other)


# ---- A1: a real memory error: only the failing call below critical, everyone at critical -----


def test_a1_a_real_memory_error_at_ok_affects_only_the_failing_call(api):
    s, other, mgr = _two_clients("ok")
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "rolled_back" and s.backend.raw.calls == ["rollback"]
    assert "suspension" not in body and memory_suspension.suspended(s) is None
    _untouched(mgr, other)


def test_a1_a_real_memory_error_at_critical_suspends_every_session(api):
    s, other, mgr = _two_clients("critical")
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["suspension"]["cause"].startswith("a step"), body
    assert "memory error" in (mgr.jobs[str(other.session_id)].error or "")
    assert memory_suspension.suspended(other) is not None


# ---- A2 (MEM2-2): the timeout exclusion on every classifier call ----------------------------


def test_a2_s9_a_timed_out_report_false_load_at_critical_is_a_timeout(api):
    s, other, mgr = _two_clients("critical")
    mgr.memory.last_state = "critical"
    s.canned_step = SmallStepExecuteResult(success=False, subgoals=[], execution_time=30.0,
                                           error="Interrupt", timed_out=True, inserted=True)
    r = api(mgr).put(f"/api/v1/sessions/{SID}/document",
                     json={"text": "theory T imports Main begin lemma x: True by auto end",
                           "report": False}, headers=LEASE)
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "larger_timeout", body
    _untouched(mgr, other)


def test_a2_s9c_a_timed_out_theory_header_at_critical_is_no_memory_error(api):
    from server.app.errors import SessionError  # noqa: PLC0415
    s, other, mgr = _two_clients("critical")
    mgr.memory.last_state = "critical"

    def header(*a: Any, **k: Any) -> Any:
        err = SessionError("theory header failed: Interrupt")
        err.timed_out = True  # the header step's own flag
        raise err

    s.enter_thy = header  # type: ignore[method-assign]
    r = api(mgr).post(f"/api/v1/sessions/{SID}/enter_theory/T", headers=LEASE)
    assert r.status_code != 503 and r.json().get("error") != "memory_pressure", r.json()
    _untouched(mgr, other)


def test_a2_the_header_step_carries_its_timeout_flag(monkeypatch):
    """``enter_thy`` puts the header step's own ``timed_out`` on its error."""
    import server.app.services.session as sess_mod  # noqa: PLC0415
    from server.app.errors import SessionError  # noqa: PLC0415
    from tests.test_memory_api import _session  # noqa: PLC0415
    s = _session()
    hdr = type("Hdr", (), {"timed_out": lambda self: True, "in_node": lambda self: False,
                           "inserted": lambda self: True})()
    s.backend.raw.enter_thy = lambda name: None
    s.step = lambda *a, **k: hdr  # type: ignore[method-assign]
    monkeypatch.setattr(s, "_result_error", lambda r: "Interrupt" if r is hdr else None)
    monkeypatch.setattr(sess_mod, "begun_with", lambda *a, **k: False)
    monkeypatch.setattr(sess_mod, "is_syntax_successful", lambda r: r is not hdr)
    try:
        s.enter_thy("T", imports=["Main"])
    except SessionError as exc:
        assert getattr(exc, "timed_out", None) is True, vars(exc)
    else:
        raise AssertionError("the header did not fail")


# ---- A3 (1-ii (a), MEM2-3): a new lease clears the session's suspension mark ------------------


def test_a3_s5_a_clean_start_for_a_new_lease_clears_the_suspension():
    from server.app.services import clean_start  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _suspended  # noqa: PLC0415
    s = _undo_session()
    mgr = _Manager(s)
    _suspended(mgr, s)
    new_lease = getattr(clean_start, "new_lease", None)
    assert new_lease is not None, "clean_start has no new-lease step"
    new_lease(mgr, s)
    assert memory_suspension.suspended(s) is None


def test_a3_a_marked_session_acquired_by_another_lease_runs_its_first_call_at_critical(api):
    """Released and acquired by another lease (the manager's own acquire path): the new
    holder's first adding call at critical runs the normal path, not the suspension's 503."""
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _suspended  # noqa: PLC0415
    s = _undo_session()
    mgr = _Manager(s)
    mgr.tier = "critical"
    _suspended(mgr, s)
    s.release_lease(s.lease_id) if s.leased else None
    real = SessionManager.__new__(SessionManager)
    real._lru = mgr._lru  # type: ignore[attr-defined]
    real.build_dependency_key = lambda *a, **k: s.dependency_key  # type: ignore[method-assign]
    got = SessionManager._find_and_lease_session_locked(real, lease_id="lease-1")
    assert got is s and memory_suspension.suspended(s) is None
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["success"] is True, r.json()


# ---- A7 (BIG2-2): a build killed by signal 9 is no verdict; the whole log is read -------------


def _big_mgr(tmp_path: Any, tier: str = "ok") -> Any:
    s, other, _ = _two_clients(tier)

    class _Big(_BigStepManager, _Manager):
        def __init__(self) -> None:
            _Manager.__init__(self, s, other)
            _BigStepManager.__init__(self, tmp_path)

    mgr = _Big()
    mgr.tier = tier
    mgr.jobs = {str(other.session_id): _Job()}
    return mgr, other


def test_a7_a_build_that_exits_137_is_no_verdict_and_suspends_nothing_at_ok(api, fake_build,
                                                                             tmp_path):
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    mgr, other = _big_mgr(tmp_path, "ok")
    fake_build["rc"] = 137
    fake_build["err"] = b"Foo FAILED\n"
    r = _post(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "unchanged" and body["retry"] == "unknown", body
    assert "signal 9" in body["detail"] or "KILL" in body["detail"], body
    assert "suspension" not in body
    _untouched(mgr, other)


def test_a7_a_memory_line_in_the_log_alone_is_no_memory_error(api, fake_build, tmp_path):
    """The log is client-shaped text: a memory line in it decides nothing (second fix round
    B1, MEM3-1); the build is a plain failure unless a process fact says memory."""
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    mgr, other = _big_mgr(tmp_path, "ok")
    fake_build["rc"] = 1
    fake_build["err"] = ("*** Run out of store - interrupting threads\n" +
                         "*** some later output line\n" * 400).encode()
    r = _post(api(mgr))
    assert r.status_code == 200 and r.json().get("error_kind") is None, r.json()
    _untouched(mgr, other)


# ---- B1 (M1): which memory ran out: memory_scope ---------------------------------------------


def _scope_of_step(api: Any, tier: str, **mgr_attrs: Any) -> dict:
    s, other, mgr = _two_clients(tier)
    for k, v in mgr_attrs.items():
        setattr(mgr, k, v)
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1)
    r = _step(api(mgr))
    assert r.status_code == 503, r.json()
    return r.json()


def test_b1_a_prover_at_its_own_cap_below_critical_is_prover_cap(api):
    assert _scope_of_step(api, "ok")["memory_scope"] == "prover_cap"
    assert _scope_of_step(api, "warning")["memory_scope"] == "prover_cap"


def test_b1_a_memory_error_at_critical_is_container(api):
    assert _scope_of_step(api, "critical")["memory_scope"] == "container"


def test_b1_a_tier_that_cannot_be_read_is_unknown(api):
    def no_facts(*a: Any, **k: Any) -> dict:
        raise OSError("no memory reading")
    assert _scope_of_step(api, "ok", memory_facts=no_facts)["memory_scope"] == "unknown"


def test_b1_a_build_killed_by_signal_9_is_container(api, fake_build, tmp_path):
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    mgr, _other_s = _big_mgr(tmp_path, "ok")
    fake_build["rc"] = 137
    fake_build["err"] = b"Foo FAILED\n"
    assert _post(api(mgr)).json()["memory_scope"] == "container"


def test_b1_an_admission_refusal_is_container():
    from server.app.errors import MemoryPressure  # noqa: PLC0415
    body = MemoryPressure("no room", facts={"state": "critical"}).extra()
    assert body["memory_scope"] == "container"


def test_b1_the_scope_is_documented_for_callers():
    from server.app.services import memory_suspension as ms  # noqa: PLC0415
    doc = getattr(ms, "SCOPES", {})
    assert set(doc) == {"prover_cap", "container", "unknown"}, doc
    assert "fails again" in doc["prover_cap"] and "frees" in doc["container"]


def test_b1_heap_busy_says_unknown(monkeypatch):
    import time as _t  # noqa: PLC0415

    from server.app.core.config import Heap  # noqa: PLC0415
    from tests.test_round2_decisions import _heap_client, _heap_post  # noqa: PLC0415
    monkeypatch.setattr(Heap, "ADMISSION_WAIT_S", 0.2, raising=False)
    client, _started, app = _heap_client(lambda kind: _t.sleep(1.0))
    try:
        body = _heap_post(client).json()
    finally:
        app.dependency_overrides.clear()
    assert body["error"] == "heap_busy" and body["memory_scope"] == "unknown", body


# ---- B2 (M2): what the call used, and where to look ------------------------------------------


def test_b2_a_memory_answer_carries_the_provers_last_probe_and_its_age(api):
    s, other, mgr = _two_clients("ok")
    s.ml_heap = {"size_heap": 1536 * 1024 * 1024}
    s.rss_bytes = 2048 * 1024 * 1024
    s.mem_sampled_at = s.heap_sampled_at = s.rss_sampled_at = time.time() - 12.0  # each reading's time (B6)
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1)
    body = _step(api(mgr)).json()
    assert body["heap_mb"] == 1536.0 and body["rss_mb"] == 2048.0, body
    assert 11.0 <= body["probe_age_s"] <= 30.0, body
    assert body["check"] == "/api/v1/memory", body


def test_b2_a_probe_without_readings_says_null_and_every_memory_answer_names_the_check(api):
    from server.app.errors import MemoryPressure  # noqa: PLC0415
    s, other, mgr = _two_clients("ok")
    s.canned_step = SmallStepExecuteResult(success=False, error=OOM, subgoals=[],
                                           execution_time=0.1)
    s.mem_sampled_at = 0.0
    body = _step(api(mgr)).json()  # the request's hook probes after the step: no heap reading
    assert body["heap_mb"] is None and body["rss_mb"] is None, body
    assert body["check"] == "/api/v1/memory"
    assert MemoryPressure("no room", facts={"state": "critical"}).extra()["check"] == "/api/v1/memory"


# ---- B5 (3-i): bigstep_busy for the memory check says unknown, as heap_busy does ---------------


def test_b5_bigstep_busy_for_the_memory_check_says_unknown(fake_build, tmp_path):
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from server.app.dependencies import get_session_manager  # noqa: PLC0415
    from server.app.main import app  # noqa: PLC0415
    from tests.test_isolation_round2_bigstep import (OK_MEMORY, _manager, _slow_check,  # noqa: PLC0415
                                                     _text)
    sm = _manager([OK_MEMORY], 1, tmp_path)
    _slow_check(sm, {1}, seconds=1.0)
    app.dependency_overrides[get_session_manager] = lambda: sm
    try:
        big = TestClient(app, raise_server_exceptions=False).post(
            "/api/v1/sessions/bigstep", json={"theory_name": "A", "theory": _text("A"), "timeout": 0.3})
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    bb = big.json()
    assert big.status_code == 409 and bb["error"] == "bigstep_busy", bb
    assert bb["retry"] == "unknown" and "retry_after_s" not in bb, bb
    assert big.headers.get("retry-after") is None
    assert bb["memory_scope"] == "unknown" and bb["check"] == "/api/v1/memory", bb
    assert "memory admission check" in bb["detail"] and "retry later" not in bb["detail"], bb


def test_b5_the_slot_and_lock_reasons_keep_after_seconds():
    from server.app.errors import Retry  # noqa: PLC0415
    from server.app.services.build_verify import _busy  # noqa: PLC0415
    for why in ("slot", "lock", "start"):
        exc = _busy(why, 1.0)
        assert exc.retry is Retry.AFTER_SECONDS and exc.retry_after_s == 5, why


# ---- B3 (M3): GET /api/v1/memory says whether the server would admit a call now --------------


def _memory_manager(used_mb: float, limit_mb: float = 14336.0) -> Any:
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_memory_batch3 import _monitor, _snap  # noqa: PLC0415
    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.read = lambda: _snap(used_mb, limit_mb)  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    return sm


def _memory_get(sm: Any) -> dict:
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from server.app.dependencies import get_session_manager  # noqa: PLC0415
    from server.app.main import app  # noqa: PLC0415
    app.dependency_overrides[get_session_manager] = lambda: sm
    try:
        return TestClient(app, raise_server_exceptions=False).get("/api/v1/memory").json()
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


def test_b3_with_room_the_endpoint_says_admit_with_its_headroom():
    sm = _memory_manager(2000)
    body = _memory_get(sm)
    adm = body["admission"]
    snap = sm.memory.read()
    for field, fact in adm["sessions"].items():
        assert fact["admit"] is sm.admits_session(snap, field), field
        assert fact["headroom_mb"] > 0, (field, fact)
    assert adm["build"]["admit"] is sm.admits_build(snap) is True
    assert {"HOL", "HOL-Library", "HOL-Analysis"} <= set(adm["sessions"]), adm


def test_b3_with_no_room_the_endpoint_says_refuse_as_admission_would():
    sm = _memory_manager(12800)  # 89 %: above the 85 % threshold
    body = _memory_get(sm)
    snap = sm.memory.read()
    for field, fact in body["admission"]["sessions"].items():
        assert fact["admit"] is False and sm.admits_session(snap, field) is False, field
        assert fact["headroom_mb"] <= 0
    assert body["admission"]["build"]["admit"] is False


def test_b3_a_suspension_shows_with_its_marked_sessions():
    sm = _memory_manager(2000)
    s = _undo_session()
    sm._lru[s.session_id] = s
    from tests.test_round2_decisions_memory import _suspended  # noqa: PLC0415
    _suspended(sm, s)
    sm.list_sessions = lambda **k: [{"session_id": str(s.session_id)}]  # type: ignore[method-assign]
    body = _memory_get(sm)
    sus = body["suspension"]
    assert sus["active"] is True and sus["sessions_marked"] == 1 and sus["cause"], sus
    assert body["sessions"][0]["suspended"] is True
    assert "marked" not in sus  # the ids live on the rows, not in the summary


# ---- B4 (M5, MEM2-10): a create right after a close is admitted on one reading ---------------


def test_b4_a_create_right_after_a_close_is_admitted_on_one_reading():
    """The cgroup still shows a session that was just closed (accounting lags the prover's
    exit); its memory counts as free until the reading shows it, so the create is admitted on
    its one reading, with no re-read and no wait."""
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_memory_batch3 import _FakeGateway, _monitor, _snap  # noqa: PLC0415
    from tests.test_memory_api import _session  # noqa: PLC0415
    from tests.test_memory_batch3 import mp  # noqa: PLC0415
    import uuid as _uuid  # noqa: PLC0415

    old = mp.SESSION_ESTIMATES_MB.copy()
    mp.SESSION_ESTIMATES_MB["HOL"] = 2048
    try:
        sm = SessionManager()
        sm.memory = _monitor()
        sm.memory.read = lambda: _snap(11500, 14336)  # type: ignore[method-assign]  # 80 %: +2 GB is refused
        sm.memory_management_enabled = True
        sm.gateway = _FakeGateway()
        sm._ensure_gateway = lambda: None  # type: ignore[method-assign]

        class _Thy:
            created_files: list = []

            def gen_file(self, name: str, deps: Any) -> Any:
                return type("R", (), {"data": f"{name}.thy", "err": None})()

        sm.thy_init = _Thy()
        closing = _session()
        closing.session_id = _uuid.uuid4()
        closing.rss_bytes = 3000 * 1024 * 1024  # its last RSS reading
        closing.acquire_lease("L0")
        sm._lru[closing.session_id] = closing
        sm.close_session(closing.session_id, lease_id="L0")
        reads: list = []
        real = sm._relieve_memory_pressure

        def relieve(where: str, extra: int = 0) -> Any:
            reads.append(where)
            return real(where, extra)

        sm._relieve_memory_pressure = relieve  # type: ignore[method-assign]

        async def create() -> Any:
            try:
                return await sm._create_session(["Main"], "HOL", lease_id="L1")
            except Exception as exc:  # pylint: disable=broad-exception-caught
                return exc

        got = asyncio.run(create())
        assert type(got).__name__ == "MemoryAwareSession", got
        assert len(reads) == 1, reads
        got.close()
    finally:
        mp.SESSION_ESTIMATES_MB.clear()
        mp.SESSION_ESTIMATES_MB.update(old)


def test_b4_the_ledger_ends_when_the_prover_is_gone_or_its_bound_passes(monkeypatch):
    """Since the fifth fix round (B1, owner Q4): a credit ends when its prover exits, or at its
    bound."""
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_memory_batch3 import _monitor, _snap  # noqa: PLC0415
    from tests.test_round2_fixes5_memory import live_table, with_prover  # noqa: PLC0415
    table = live_table(monkeypatch)
    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.last_snapshot = _snap(11500, 14336)
    s = with_prover(_undo_session(), table)
    s.rss_bytes = 3000 * 1024 * 1024
    sm.note_release(s)
    assert sm.pending_release_bytes(_snap(11500, 14336)) == s.rss_bytes
    table.discard(s.ml_pid)
    assert sm.pending_release_bytes(_snap(11500, 14336)) == 0  # the prover is gone
    with_prover(s, table)
    sm.note_release(s)
    import server.app.services.memory_policy as mpol  # noqa: PLC0415
    monkeypatch.setattr(mpol.time, "time", lambda: 10 ** 10)
    assert sm.pending_release_bytes(_snap(11500, 14336)) == 0  # past its bound


# ---- F2 (L9): Poly/ML's out-of-store line, read from the prover's stderr ---------------------


STORE = "Run out of store - interrupting threads"


def _with_store_line(s: Any, line: str = STORE) -> None:
    s.store_lines_since = lambda since: [line]  # type: ignore[method-assign]


def test_f2_a_failed_step_whose_prover_printed_the_line_is_a_memory_error(api):
    s, other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_step = SmallStepExecuteResult(success=False, error="Interrupt", subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["memory_scope"] == "prover_cap" and STORE in body["detail"], body
    assert body["state"] == "rolled_back" and s.backend.raw.calls == ["rollback"]


def test_f2_a_prover_that_died_after_the_line_answers_as_a_memory_error(api, tmp_path, monkeypatch):
    from server.app.services import memory_monitor as mm  # noqa: PLC0415
    monkeypatch.setattr(mm, "_PROC_ROOT", str(tmp_path / "proc-empty"))
    (tmp_path / "proc-empty").mkdir()
    s, other, mgr = _two_clients("ok")
    s.record_mem_stats({"pid": "999", "size_heap": "1"})  # pid known, process gone
    _with_store_line(s, "Failed to recover - exiting")
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "discarded" and body["retry"] == "unknown", body  # Q4 (a)
    assert body["memory_scope"] == "prover_cap" and "Failed to recover" in body["detail"], body
    assert mgr.discarded == [SID]


def test_f2_a_dead_prover_without_the_line_keeps_its_answer(api, tmp_path, monkeypatch):
    from server.app.services import memory_monitor as mm  # noqa: PLC0415
    monkeypatch.setattr(mm, "_PROC_ROOT", str(tmp_path / "proc-empty"))
    (tmp_path / "proc-empty").mkdir()
    s, other, mgr = _two_clients("ok")
    s.record_mem_stats({"pid": "999", "size_heap": "1"})
    s.store_lines_since = lambda since: []  # type: ignore[method-assign]
    body = _step(api(mgr)).json()
    assert body.get("error_kind") == "prover_died", body
