"""Round 2 fixes, Part A (reviewer's brief BUILDER_BRIEF_ROUND2_FIXES.md, 2026-11-21): decision 1
revised. The reviewer's scratch tests (``r2audit_MEM/snap/tests/test_mem2_scratch.py`` S1–S3,
S9, S9c; ``r2audit_FILL``; ``r2audit_BIG``) assert the behaviour found on ``d727f23``; here each is
copied with its assertion inverted.

A1 (H1): a pattern counts only at the head of an error message, never inside a printed goal;
``Interrupt`` only as the whole message. (The server-wide part of a memory error, the suspension,
was removed by the memory round, sub-decision ①; its tests went with it.)
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from server.app.memory import memory_error
from server.app.smallstep import success_checker
from server.app.smallstep.internal_models import SmallStepExecuteResult

from tests.bigstep.test_bigstep_answers import _BigStepManager, fake_build  # noqa: F401
from tests.memory.test_memory_api import LEASE, SID, api, poly_line  # noqa: F401  (fixture)
from tests.memory.test_memory_errors import _Job, _Manager, _other, _step, _undo_session


# An ordinary failed proof: Isabelle prints the goal in the error, and this goal quotes a string.
HONEST_FAIL = "Failed to finish proof⌂:\ngoal (1 subgoal):\n 1. error_text Oom = ''Out of memory''"


# An ordinary failed proof whose goal names a constant with the word `interrupt`.
INTERRUPT_GOAL = (
    "Failed to apply initial proof method⌂:\ngoal (1 subgoal):\n"
    " 1. interrupt_enabled s ⟹ handler_ok s"
)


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


# ---- A1: the matching rule -------------------------------------------------------------------


def test_a1_no_log_text_reader_remains():
    """A build's log carries the client's text: no log line decides memory (second fix round
    B1, MEM3-1); the log reader of A7 is gone."""
    assert not hasattr(success_checker, "log_memory_line")


# ---- A1: S1–S3 inverted: a quoted pattern is a plain failed proof ---------------------------


def test_a1_s1_an_honest_failed_proof_quoting_the_words_is_a_plain_failure(api):
    s, other, mgr = _two_clients()
    s.canned_step = SmallStepExecuteResult(
        success=False,
        error=HONEST_FAIL,
        subgoals=[],
        execution_time=0.1,
        in_node=True,
        inserted=True,
    )
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body
    assert s.backend.raw.calls == []  # kept, as any failed permissive step
    _untouched(mgr, other)


def test_a1_s1b_the_same_failure_in_a_chunk_is_a_plain_failure(api):
    s, other, mgr = _two_clients()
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
                    "messages": [{"sev": "error", "text": HONEST_FAIL}],
                },
            ],
        },
        "execution_time": 0.2,
    }
    r = api(mgr).post(
        f"/api/v1/sessions/{SID}/verify_chunk",
        json={"chunk": "lemma x: \"error_text Oom = ''Out of memory''\" by simp"},
        headers=LEASE,
    )
    assert r.status_code == 200 and r.json()["retry"] == "change_input", r.json()
    _untouched(mgr, other)


def test_a1_s1c_a_memory_error_below_critical_resets_no_other_kept_run():
    s, other, mgr = _two_clients("ok")
    other.background_since = time.time() - 5

    async def run() -> Any:
        exc = await memory_error.failed(
            mgr, what="a step", state=memory_error.State.UNCHANGED, error_text=OOM
        )
        await asyncio.sleep(0.2)
        return exc

    exc = asyncio.run(run())
    assert exc.status == 503 and "suspension" not in exc.extra()
    assert "Only this call" in str(exc)
    assert other.backend.raw.calls == [] and other.background_since is not None
    _untouched(mgr, other)


def test_a1_s2_a_goal_naming_interrupt_at_the_critical_tier_is_a_plain_failure(api):
    s, other, mgr = _two_clients("critical")
    mgr.memory.last_state = "critical"
    s.canned_step = SmallStepExecuteResult(
        success=False,
        error=INTERRUPT_GOAL,
        subgoals=[],
        execution_time=0.1,
        in_node=True,
        inserted=True,
    )
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["retry"] == "change_input", r.json()
    _untouched(mgr, other)


# ---- A1: a real memory error: only the failing call below critical, everyone at critical -----


def test_a1_a_real_memory_error_at_ok_affects_only_the_failing_call(api):
    s, other, mgr = _two_clients("ok")
    poly_line(s)  # Poly/ML's own line decides it
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1, in_node=True, inserted=True
    )
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "rolled_back" and s.backend.raw.calls == ["rollback"]
    assert "suspension" not in body
    _untouched(mgr, other)


# ---- A2 (MEM2-2): the timeout exclusion on every classifier call ----------------------------


def test_a2_s9_a_timed_out_report_false_load_at_critical_is_a_timeout(api):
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
    r = api(mgr).put(
        f"/api/v1/sessions/{SID}/document",
        json={"text": "theory T imports Main begin lemma x: True by auto end", "report": False},
        headers=LEASE,
    )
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
    import server.app.smallstep.session as sess_mod  # noqa: PLC0415
    from server.app.errors import SessionError  # noqa: PLC0415
    from tests.memory.test_memory_api import _session  # noqa: PLC0415

    s = _session()
    hdr = type(
        "Hdr",
        (),
        {
            "timed_out": lambda self: True,
            "in_node": lambda self: False,
            "inserted": lambda self: True,
        },
    )()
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


# ---- B1 (M1): which memory ran out: memory_scope ---------------------------------------------


def _scope_of_step(api: Any, tier: str, memory_facts: Any = None) -> dict:
    s, other, mgr = _two_clients(tier)
    if memory_facts is not None:  # the pool's memory policy reads its facts here
        mgr.memory_policy.memory_facts = memory_facts
    poly_line(s)
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1
    )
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


def test_b1_an_admission_refusal_is_container():
    from server.app.errors import MemoryPressure  # noqa: PLC0415

    body = MemoryPressure("no room", facts={"state": "critical"}).extra()
    assert body["memory_scope"] == "container"


def test_b1_the_scope_is_documented_for_callers():
    """Each scope is worded for the agent by the MCP's one source of scope words."""
    from mcp_servers.common.memory_facts import SCOPE_TEXT  # noqa: PLC0415

    assert set(SCOPE_TEXT) == {"prover_cap", "container", "gateway", "unknown"}, SCOPE_TEXT
    assert "fail again" in SCOPE_TEXT["prover_cap"] and "frees" in SCOPE_TEXT["container"]


# ---- B2 (M2): what the call used, and where to look ------------------------------------------


def test_b2_a_memory_answer_carries_the_provers_last_probe_and_its_age(api):
    s, other, mgr = _two_clients("ok")
    s.prover.ml_heap = {"size_heap": 1536 * 1024 * 1024}
    s.prover.rss_bytes = 2048 * 1024 * 1024
    s.prover.mem_sampled_at = s.prover.heap_sampled_at = s.prover.rss_sampled_at = (
        time.time() - 12.0
    )  # each reading's time (B6)
    poly_line(s)
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1
    )
    body = _step(api(mgr)).json()
    assert body["heap_mb"] == 1536.0 and body["rss_mb"] == 2048.0, body
    assert 11.0 <= body["probe_age_s"] <= 30.0, body
    assert body["check"] == "/api/v1/memory", body


def test_b2_a_probe_without_readings_says_null_and_every_memory_answer_names_the_check(api):
    from server.app.errors import MemoryPressure  # noqa: PLC0415

    s, other, mgr = _two_clients("ok")
    poly_line(s)
    s.canned_step = SmallStepExecuteResult(
        success=False, error=OOM, subgoals=[], execution_time=0.1
    )
    s.prover.mem_sampled_at = 0.0
    body = _step(api(mgr)).json()  # the request's hook probes after the step: no heap reading
    assert body["heap_mb"] is None and body["rss_mb"] is None, body
    assert body["check"] == "/api/v1/memory"
    assert (
        MemoryPressure("no room", facts={"state": "critical"}).extra()["check"] == "/api/v1/memory"
    )


# ---- B3 (M3): GET /api/v1/memory says whether the server would admit a call now --------------


def _memory_manager(used_mb: float, limit_mb: float = 14336.0) -> Any:
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415
    from tests.memory.test_external_pressure import _monitor, _snap  # noqa: PLC0415

    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory.read = lambda: _snap(used_mb, limit_mb)  # type: ignore[method-assign]
    sm.memory_management_enabled = True
    return sm


def _memory_get(sm: Any) -> dict:
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from server.app.api.v1.deps import get_session_manager  # noqa: PLC0415
    from server.app.main import app  # noqa: PLC0415

    app.dependency_overrides[get_session_manager] = lambda: sm
    try:
        return TestClient(app, raise_server_exceptions=False).get("/api/v1/memory").json()
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


def test_b3_with_room_the_endpoint_says_admit():
    sm = _memory_manager(2000)
    body = _memory_get(sm)
    adm = body["admission"]
    snap = sm.memory.read()
    for field, fact in adm["sessions"].items():
        assert fact == {"admit": True, "reason": None}, (field, fact)
    assert adm["build"]["admit"] is sm.memory_policy.admits_build(snap) is True
    assert "HOL" in adm["sessions"], adm


def test_b3_with_no_room_the_endpoint_says_refuse_as_admission_would():
    sm = _memory_manager(12800)  # 89 %: above the 85 % threshold
    body = _memory_get(sm)
    snap = sm.memory.read()
    for field, fact in body["admission"]["sessions"].items():
        assert fact == {"admit": False, "reason": "memory"}, field
    assert sm.memory.can_admit(snap) is False and body["admission"]["build"]["admit"] is False


# ---- F2 (L9): Poly/ML's out-of-store line, read from the prover's stderr ---------------------


STORE = "Run out of store - interrupting threads"


def _with_store_line(s: Any, line: str = STORE) -> None:
    s.prover.store_lines_since = lambda since: [line]  # type: ignore[method-assign]


def test_f2_a_failed_step_whose_prover_printed_the_line_is_a_memory_error(api):
    s, other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_step = SmallStepExecuteResult(
        success=False,
        error="Interrupt",
        subgoals=[],
        execution_time=0.1,
        in_node=True,
        inserted=True,
    )
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["memory_scope"] == "prover_cap" and STORE in body["detail"], body
    assert body["state"] == "rolled_back" and s.backend.raw.calls == ["rollback"]


def test_f2_a_prover_that_died_after_the_line_answers_as_a_memory_error(api, tmp_path, monkeypatch):
    from server.app.core import procfs  # noqa: PLC0415

    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc-empty"))
    (tmp_path / "proc-empty").mkdir()
    s, other, mgr = _two_clients("ok")
    s.prover.record_pid("999")
    s.prover.record_heap("size_heap=1")  # pid known, process gone
    _with_store_line(s, "Failed to recover - exiting")
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "discarded" and body["retry"] == "unknown", body  # Q4 (a)
    assert body["memory_scope"] == "prover_cap" and "Failed to recover" in body["detail"], body
    assert mgr.discarded == [SID]


def test_f2_a_dead_prover_without_the_line_keeps_its_answer(api, tmp_path, monkeypatch):
    from server.app.core import procfs  # noqa: PLC0415

    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc-empty"))
    (tmp_path / "proc-empty").mkdir()
    s, other, mgr = _two_clients("ok")
    s.prover.record_pid("999")
    s.prover.record_heap("size_heap=1")
    s.prover.store_lines_since = lambda since: []  # type: ignore[method-assign]
    body = _step(api(mgr)).json()
    assert body.get("error_kind") == "prover_died", body
