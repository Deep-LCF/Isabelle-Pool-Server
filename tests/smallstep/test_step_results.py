"""What a step, a chunk and a document load report: the verdict comes from the messages' severity, a
command-less report carries the header's error, a probe failure after the report fails the chunk,
and a step rolled back after its reads answers no subgoals."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, List

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.execution_models import CommandRequest
from server.app.core.config import Repl, Server, Timeouts
from server.app.gateway import backend_waits as bw
from server.app.smallstep.internal_models import SmallStepExecuteResult
from server.app.smallstep.success_checker import (
    get_error_message,
    get_warning_message,
    is_syntax_successful,
    result_messages,
)
from tests.memory.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401  (fixture)

# REPL-25 (decision D9, D9-empty, I-4 (d)): a step's verdict comes from the severity of its
# own commands' messages and their PIDE status, not from text heuristics.


def _result(messages, statuses=("ok",)):
    return SimpleNamespace(
        messages_json=lambda: json.dumps(list(messages)),
        statuses_json=lambda: json.dumps(list(statuses)),
    )


def test_a_warning_only_step_succeeds() -> None:
    r = _result([{"sev": "warning", "text": "Ignoring duplicate rewrite rule: ..."}])
    assert is_syntax_successful(r) and get_error_message(r) == ""
    assert get_warning_message(r).startswith("Ignoring duplicate")


def test_a_warning_then_an_error_fails() -> None:
    r = _result(
        [{"sev": "warning", "text": "w"}, {"sev": "error", "text": "Failed to finish proof"}],
        statuses=("failed",),
    )
    assert not is_syntax_successful(r) and get_error_message(r) == "Failed to finish proof"


def test_a_failed_command_without_an_error_message_fails() -> None:
    r = _result([], statuses=("ok", "failed"))
    assert not is_syntax_successful(r)
    assert "PIDE status failed" in get_error_message(r)


def test_a_warning_text_that_looks_like_an_error_is_still_a_warning() -> None:
    """The old text heuristic is off the verdict path: severity alone decides."""
    r = _result([{"sev": "warning", "text": "*** Introduced fixed type variable(s): 'a"}])
    assert is_syntax_successful(r)


def test_no_result_has_no_messages_and_is_no_success() -> None:
    assert result_messages(None) == [] and not is_syntax_successful(None)


def test_a_blank_command_is_a_422() -> None:
    for blank in ("", "   ", "\n\t"):
        with pytest.raises(ValidationError, match="blank"):
            CommandRequest(command=blank)


# REPL-26: a report that ends with no commands carries the header's error, and the route
# answers success=false with it (not probe_failed: there is no probe_error).


def test_a_command_less_report_with_an_error_fails_with_that_error(api):  # noqa: F811
    s = _session()
    s.canned_chunk = {
        "report": {
            "timed_out": False,
            "success": False,
            "commands": [],
            "error": 'Bad theory name "Wrong_Name" for file …',
        },
        "execution_time": 0.1,
    }
    body = (
        api(_Manager(s))
        .post(
            f"/api/v1/sessions/{SID}/verify_chunk",
            json={"chunk": "theory Wrong_Name imports Main begin"},
            headers=LEASE,
        )
        .json()
    )
    assert body["success"] is False and "Wrong_Name" in body["error"]
    assert body["error_kind"] != "probe_failed"


# Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), through the real routes over
# stubbed backends:
#
# - IR-42: a document's post-report probe failure masked the strict verdict: the answer said
#   `success: true, error_kind: probe_failed` after check_document had reset the document
#   (reviewer R's `agR_u1`). The verdict now comes first.
# - IR-50: a step or chunk rolled back after its reads answered the discarded text's
#   `subgoals`, `proof_open` and `pending_qed`.
# - IR-51: "could not run" errors carried the Java stack trace.

OK_CMD = {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []}


ORACLE = "unnamed\t0\nsorry\t0\noracle\tT.x\tHOL.some_oracle"


NOT_RUN = RuntimeError(
    "Timeout waiting for the strict_after query\n\tat py4j.Gateway.invoke(Gateway.java:282)"
)


@pytest.fixture
def strict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)


def _stub(s: Any, after: Any) -> List[tuple]:
    raw = s.backend.raw
    calls: List[tuple] = []

    def strict_after(strict: bool, door: str, token: str, budget_ms: int) -> str:
        calls.append(("after", door))
        if isinstance(after, Exception):
            raise after
        return str(after)

    raw.strict_before = lambda text, strict, token, budget_ms: "fact\tT.old"
    raw.strict_after = strict_after
    raw.reset = lambda: calls.append(("reset",))
    s.rollback = lambda: calls.append(("rollback",))
    return calls


@pytest.mark.parametrize("after", [ORACLE, NOT_RUN], ids=["oracle_fact", "check_not_run"])
def test_ir42_the_strict_verdict_wins_over_a_probe_failure(
    api: Any,
    strict: None,
    after: Any,  # noqa: F811
) -> None:
    s = _session()
    calls = _stub(s, after)
    s.last_chunk_report = {
        "report": {
            "success": True,
            "timed_out": False,
            "proof_open": None,
            "pending_qed": None,
            "probe_error": "Timeout …",
            "commands": [OK_CMD],
        }
    }
    r = api(_Manager(s)).put(
        f"/api/v1/sessions/{SID}/document",
        headers=LEASE,
        json={"text": "theory T imports Main begin\nlemma x: True by simp", "report": True},
    )
    body = r.json()
    assert calls.count(("reset",)) == 1
    assert body["success"] is False and "reset" in body["error"], body
    assert "py4j" not in body["error"]  # IR-51: the first line only


def test_ir50_a_step_rolled_back_after_its_reads_answers_no_subgoals(
    api: Any,
    strict: None,  # noqa: F811
) -> None:
    s = _session()
    s.canned_step = SmallStepExecuteResult(
        success=True, output="ok", subgoals=["1. False"], execution_time=0.1
    )
    calls = _stub(s, ORACLE)
    r = api(_Manager(s)).post(
        f"/api/v1/sessions/{SID}/commands",
        headers=LEASE,
        json={"command": "lemma x: False by some_oracle"},
    )
    body = r.json()
    assert ("rollback",) in calls and body["success"] is False, body
    assert body["subgoals"] == []


def test_ir50_a_chunk_rolled_back_after_its_report_has_no_open_proof(
    api: Any,
    strict: None,  # noqa: F811
) -> None:
    s = _session()
    s.canned_chunk = {
        "report": {
            "success": True,
            "timed_out": False,
            "proof_open": True,
            "pending_qed": True,
            "commands": [OK_CMD],
        },
        "execution_time": 0.1,
    }
    calls = _stub(s, ORACLE)
    r = api(_Manager(s)).post(
        f"/api/v1/sessions/{SID}/verify_chunk",
        headers=LEASE,
        json={"chunk": "lemma x: False by some_oracle"},
    )
    body = r.json()
    assert ("rollback",) in calls and body["success"] is False, body
    assert body["proof_open"] is False and body["pending_qed"] is False


# REPL-11 (decision D1, D1-R2; D12 narrow): a post-report probe failure.
#
# verify_chunk rolls the chunk back and fails (error_kind probe_failed); a failed rollback
# leaves the state unknown and discards the session (session_poisoned); the document path
# keeps its report with proof_open null and probe_failed. The waits outlast the JVM's
# budgets. Stubs only; the live check is tests/live/test_seeds_second_server.py.


def _chunk(**report):
    return {"report": {"timed_out": False, "commands": [OK_CMD], **report}, "execution_time": 0.1}


def test_a_report_error_fails_the_chunk_although_every_command_is_ok(api):  # noqa: F811
    s = _session()
    s.canned_chunk = _chunk(success=True, error="something went wrong after the report")
    body = (
        api(_Manager(s))
        .post(
            f"/api/v1/sessions/{SID}/verify_chunk",
            json={"chunk": "lemma x: True by simp"},
            headers=LEASE,
        )
        .json()
    )
    assert body["success"] is False and body["error"].startswith("something went wrong")


def test_a_rolled_back_chunk_is_probe_failed_and_retryable(api):  # noqa: F811
    s = _session()
    s.canned_chunk = _chunk(
        success=False,
        proof_open=False,
        pending_qed=False,
        error="post-report probe failed: Timeout …; the chunk was rolled back and can be retried",
        probe_error="Timeout …",
        state_unknown=False,
    )
    mgr = _Manager(s)
    body = (
        api(mgr)
        .post(
            f"/api/v1/sessions/{SID}/verify_chunk",
            json={"chunk": "lemma x: True by simp"},
            headers=LEASE,
        )
        .json()
    )
    assert body["success"] is False and body["error_kind"] == "probe_failed"
    assert "rolled back" in body["error"] and mgr.discarded == []
    assert len(body["commands"]) == 1  # the report is kept


def test_a_failed_rollback_discards_the_session_as_poisoned(api):  # noqa: F811
    s = _session()
    s.canned_chunk = _chunk(
        success=False,
        error="post-report probe failed: X; rolling the chunk "
        "back failed too, so the session state is unknown",
        probe_error="X",
        state_unknown=True,
    )
    mgr = _Manager(s)
    body = (
        api(mgr)
        .post(
            f"/api/v1/sessions/{SID}/verify_chunk",
            json={"chunk": "lemma x: True by simp"},
            headers=LEASE,
        )
        .json()
    )
    assert body["success"] is False and body["error_kind"] == "session_poisoned"
    assert "state is unknown" in body["error"]
    assert mgr.discarded == [SID]


def test_the_document_path_passes_null_through_with_probe_failed(api):  # noqa: F811
    s = _session()
    s.last_chunk_report = {
        "report": {
            "success": True,
            "proof_open": None,
            "pending_qed": None,
            "probe_error": "Timeout …",
            "commands": [OK_CMD],
        }
    }
    body = (
        api(_Manager(s))
        .put(
            f"/api/v1/sessions/{SID}/document",
            json={"text": "theory T imports Main begin\nlemma x: True by simp", "report": True},
            headers=LEASE,
        )
        .json()
    )
    assert body["error_kind"] == "probe_failed"
    assert body["report"]["proof_open"] is None and body["report"]["probe_error"]


def test_the_waits_outlast_the_jvm_budgets() -> None:
    assert bw.probe_budget_ms() == Repl.SUBGOALS_TIMEOUT_S * 1000
    assert bw.report_call_wait_s(30.0) == (
        30.0 + 2 * (Repl.SUBGOALS_TIMEOUT_S + 2 * bw.SNAPSHOT_WAIT_S) + Timeouts.BACKEND_GRACE_S
    )  # IR-57
    assert {"verify_chunk", "step_chunk_report", "sync_document"} <= set(bw.WAITS)
