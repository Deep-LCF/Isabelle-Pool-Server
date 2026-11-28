"""REPL-11 (decision D1, D1-R2; D12 narrow): a post-report probe failure.

verify_chunk rolls the chunk back and fails (error_kind probe_failed); a failed rollback
leaves the state unknown and discards the session (session_poisoned); the document path
keeps its report with proof_open null and probe_failed. The waits outlast the JVM's
budgets. Stubs only; the live check is tests/live/test_seeds_second_server.py."""

from __future__ import annotations

import asyncio

from tests.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401  (fixture)

from mcp_servers.stepwise.pool import SessionPool
from server.app.core.config import Repl, Timeouts
from server.app.gateway import backend_waits as bw

OK_CMD = {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []}


def _chunk(**report):
    return {"report": {"timed_out": False, "commands": [OK_CMD], **report}, "execution_time": 0.1}


def test_a_report_error_fails_the_chunk_although_every_command_is_ok(api):  # noqa: F811
    s = _session()
    s.canned_chunk = _chunk(success=True, error="something went wrong after the report")
    body = api(_Manager(s)).post(f"/api/v1/sessions/{SID}/verify_chunk",
                                 json={"chunk": "lemma x: True by simp"}, headers=LEASE).json()
    assert body["success"] is False and body["error"].startswith("something went wrong")


def test_a_rolled_back_chunk_is_probe_failed_and_retryable(api):  # noqa: F811
    s = _session()
    s.canned_chunk = _chunk(success=False, proof_open=False, pending_qed=False,
                            error="post-report probe failed: Timeout …; the chunk was rolled back and can be retried",
                            probe_error="Timeout …", state_unknown=False)
    mgr = _Manager(s)
    body = api(mgr).post(f"/api/v1/sessions/{SID}/verify_chunk",
                         json={"chunk": "lemma x: True by simp"}, headers=LEASE).json()
    assert body["success"] is False and body["error_kind"] == "probe_failed"
    assert "rolled back" in body["error"] and mgr.discarded == []
    assert len(body["commands"]) == 1  # the report is kept


def test_a_failed_rollback_discards_the_session_as_poisoned(api):  # noqa: F811
    s = _session()
    s.canned_chunk = _chunk(success=False, error="post-report probe failed: X; rolling the chunk "
                            "back failed too, so the session state is unknown",
                            probe_error="X", state_unknown=True)
    mgr = _Manager(s)
    body = api(mgr).post(f"/api/v1/sessions/{SID}/verify_chunk",
                         json={"chunk": "lemma x: True by simp"}, headers=LEASE).json()
    assert body["success"] is False and body["error_kind"] == "session_poisoned"
    assert "state is unknown" in body["error"]
    assert mgr.discarded == [SID]


def test_the_document_path_passes_null_through_with_probe_failed(api):  # noqa: F811
    s = _session()
    s.last_chunk_report = {"report": {"success": True, "proof_open": None, "pending_qed": None,
                                      "probe_error": "Timeout …", "commands": [OK_CMD]}}
    body = api(_Manager(s)).put(
        f"/api/v1/sessions/{SID}/document",
        json={"text": "theory T imports Main begin\nlemma x: True by simp", "report": True},
        headers=LEASE).json()
    assert body["error_kind"] == "probe_failed"
    assert body["report"]["proof_open"] is None and body["report"]["probe_error"]


def test_the_waits_outlast_the_jvm_budgets() -> None:
    assert bw.probe_budget_ms() == Repl.SUBGOALS_TIMEOUT_S * 1000
    assert bw.report_call_wait_s(30.0) == (30.0 + 2 * (Repl.SUBGOALS_TIMEOUT_S + 2 * bw.SNAPSHOT_WAIT_S)
                                           + Timeouts.BACKEND_GRACE_S)  # IR-57
    assert {"verify_chunk", "step_chunk_report", "sync_document"} <= set(bw.WAITS)


class _BatchClient:
    closed: list = []

    async def acquire_session(self, theories, field, reuse_dirty=True, **kw):
        return {"session_id": "s1", "lease_id": "L1"}

    async def enter_theory(self, sid, name, imports=None, lease_id=None):
        return {"success": True}

    async def verify_chunk(self, sid, chunk, timeout=None, lease_id=None):
        return {"success": False, "timed_out": False, "commands": [{"status": "ok"}],
                "execution_time": 0.1, "error": "rolled back", "proof_open": False,
                "used_sorry": False}

    async def close_session(self, sid, lease_id=None):
        return {}


def test_verify_batch_copies_error_proof_open_and_used_sorry() -> None:
    pool = SessionPool()
    pool._client = _BatchClient()  # pylint: disable=protected-access
    (item,) = asyncio.run(pool.verify_batch([{"name": "A", "chunk": "lemma a: True by simp"}],
                                            max_parallel=1, timeout=5.0, owner="c"))
    assert item["error"] == "rolled back" and item["proof_open"] is False
    assert item["used_sorry"] is False and item["success"] is False
