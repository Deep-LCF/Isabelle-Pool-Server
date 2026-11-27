"""Second fix round, Part F (the safety net; the reviewer's NET re-audit, 2026-11-23). Its GC
tests (F1-F3, F6 M6c) went with the GC pass (the memory round, sub-decision ②)."""
from __future__ import annotations

from types import SimpleNamespace

import asyncio
import time
from typing import Any, List

from server.app.sessions.session_manager import SessionManager
from tests import test_isolation_round as tir


# ---- F1 (NET3-2) ---------------------------------------------------------------------------


# ---- F2 (NET3-3) ---------------------------------------------------------------------------


# ---- F3 (NET3-1) ---------------------------------------------------------------------------


# ---- F4 (NET3-4, NET3-11) ------------------------------------------------------------------

from server.app.memory import memory_error, oom_ranking, prover_records, safety_net  # noqa: E402
from tests.test_memory_api import api  # noqa: E402,F401  (fixture)
from tests.test_round2_fixes_net import PROVER_A, _Sess, client, proc  # noqa: E402,F401


def _out_of_store() -> List[dict]:
    return [a for a in safety_net.actions() if a["kind"] == "out_of_store"]


def test_f4_a_line_a_call_read_is_in_the_safety_nets_facts(api):  # noqa: F811
    """The reviewer's test_net3_4, inverted."""
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_fixes_memory import STORE, _step, _two_clients, _with_store_line  # noqa: PLC0415
    safety_net.reset()
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_step = SmallStepExecuteResult(success=False, error="Interrupt", subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    r = _step(api(mgr))
    assert r.status_code == 503 and r.json()["memory_scope"] == "prover_cap"
    got = _out_of_store()
    assert len(got) == 1 and got[0]["line"] == STORE and got[0]["session_id"] == str(s.session_id)


class _RawLines:
    def __init__(self, out: str) -> None:
        self.out = out
        self.asked: List[int] = []

    def store_lines_since(self, ms: int) -> str:
        self.asked.append(ms)
        return self.out


def test_f4_the_entry_keeps_the_lines_own_time_and_is_recorded_once():
    from server.app.memory.session_memory import ProverMemory  # noqa: PLC0415
    safety_net.reset()
    s = SimpleNamespace(status=None)  # a session stand-in, with its prover's memory
    s.prover = ProverMemory(s)
    s.session_id = "sess-1"
    s.backend = type("B", (), {"raw": _RawLines("1700000000000\tRun out of store - interrupting threads")})()
    assert prover_records.read_store(s, 1.0).line == "Run out of store - interrupting threads"
    assert prover_records.read_store(s, 1.0).line == "Run out of store - interrupting threads"
    got = _out_of_store()
    assert len(got) == 1, got  # read twice, recorded once
    assert got[0]["line_at"] == 1700000000.0 and got[0]["session_id"] == "sess-1"


def _keys(x: Any) -> List[str]:
    if isinstance(x, dict):
        return [k for k, v in x.items() for k in [k, *_keys(v)]]
    if isinstance(x, list):
        return [k for v in x for k in _keys(v)]
    return []


def test_f4_no_pid_in_the_memory_facts(proc, client):  # noqa: F811
    """NET3-11: the ladder's entries name the class and the value, never a process id."""
    safety_net.reset()
    assert oom_ranking.rank_session(_Sess(PROVER_A, leased=True))
    body = client.get("/api/v1/memory").json()
    assert [a for a in body["safety_net"]["actions"] if a["kind"] == "oom_score_adj"]
    assert "pid" not in _keys(body), body["safety_net"]


# ---- F5 (NET3-10) --------------------------------------------------------------------------


def test_f5_the_turnkey_image_keeps_the_code_defaults_lease_age():
    """The turnkey image set 600 s while .env.example and the code say 7200 (round 2 fixes F5)."""
    import re  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415
    root = Path(__file__).resolve().parents[1]
    from server.app.core.config import ServerSettings  # noqa: PLC0415
    code = str(ServerSettings.model_fields["MAX_LEASE_AGE"].default)
    for place in ("deploy/Dockerfile.export", ".env.example"):
        got = re.findall(r"ISABELLE_MAX_LEASE_AGE=(\d+)", (root / place).read_text())
        assert got and all(v == code for v in got), (place, got)


# ---- F6: F2's seven surviving mutants (NET3-8) ---------------------------------------------

from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: E402
from tests.test_memory_api import LEASE, SID  # noqa: E402
from tests.test_round2_fixes_memory import STORE, _step, _two_clients, _with_store_line  # noqa: E402

PLAIN = SmallStepExecuteResult(success=False, error="Interrupt", subgoals=[], execution_time=0.1,
                               in_node=True, inserted=True)  # below critical: no memory error
FAILED_CHUNK = {"report": {"success": False, "timed_out": False, "commands": [
    {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []},
    {"i": 1, "line": 2, "kind": "by", "status": "failed",
     "messages": [{"sev": "error", "text": "Interrupt"}]}]}, "execution_time": 0.2}
DOC = {"text": "theory T imports Main begin lemma x: True by auto end"}


def _chunk(client: Any) -> Any:
    return client.post(f"/api/v1/sessions/{SID}/verify_chunk", json={"chunk": "lemma x: True by auto"},
                       headers=LEASE)


def _load(client: Any) -> Any:
    return client.put(f"/api/v1/sessions/{SID}/document", json=DOC, headers=LEASE)


def _dead_prover(s: Any, tmp_path: Any, monkeypatch: Any) -> None:
    from server.app.memory import memory_monitor as mm  # noqa: PLC0415
    (tmp_path / "proc-empty").mkdir()
    monkeypatch.setattr(mm, "_PROC_ROOT", str(tmp_path / "proc-empty"))
    s.prover.record_pid("999"); s.prover.record_heap("size_heap=1")  # pid known, process gone


def test_f6_m2a_a_line_from_before_the_call_does_not_count(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    before = time.time() - 60
    s.prover.store_lines_since = lambda since: [STORE] if since <= before else []  # type: ignore
    s.canned_step = PLAIN
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["success"] is False, r.json()  # a plain failure


def test_f6_m2b_the_jvm_is_asked_in_milliseconds():
    from server.app.memory.session_memory import ProverMemory  # noqa: PLC0415
    s = SimpleNamespace(status=None)  # a session stand-in, with its prover's memory
    s.prover = ProverMemory(s)
    raw = _RawLines("")
    s.backend = type("B", (), {"raw": raw})()
    assert s.prover.store_lines_since(1700000000.5) == [] and raw.asked == [1700000000500]


def test_f6_m2c_a_failed_chunk_whose_prover_printed_the_line_is_a_memory_error(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_chunk = FAILED_CHUNK
    r = _chunk(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["memory_scope"] == "prover_cap" and STORE in body["detail"], body


def test_f6_m2d_a_failed_load_whose_prover_printed_the_line_is_a_memory_error(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_step = PLAIN
    r = _load(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["state"] == "reset" and STORE in body["detail"], body


def test_f6_m2e_a_chunk_whose_prover_died_after_the_line_is_a_memory_error(api, tmp_path, monkeypatch):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _dead_prover(s, tmp_path, monkeypatch)
    _with_store_line(s, "Failed to recover - exiting")
    body = _chunk(api(mgr)).json()
    assert body.get("error") == "memory_pressure" and body["state"] == "discarded", body
    assert mgr.discarded == [SID]


def test_f6_m2f_a_load_whose_prover_died_after_the_line_is_a_memory_error(api, tmp_path, monkeypatch):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _dead_prover(s, tmp_path, monkeypatch)
    _with_store_line(s, "Failed to recover - exiting")
    body = _load(api(mgr)).json()
    assert body.get("error") == "memory_pressure" and body["state"] == "discarded", body
    assert mgr.discarded == [SID]


def test_f6_m2i_a_step_that_succeeded_is_no_memory_error_whatever_stderr_says(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)  # Poly/ML recovered: the step's own answer stands
    s.canned_step = SmallStepExecuteResult(success=True, error=None, subgoals=[], execution_time=0.1,
                                           in_node=True, inserted=True)
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["success"] is True, r.json()
