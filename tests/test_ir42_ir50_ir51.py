"""Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), through the real routes over
stubbed backends:

- IR-42: a document's post-report probe failure masked the strict verdict: the answer said
  `success: true, error_kind: probe_failed` after check_document had reset the document
  (reviewer R's `agR_u1`). The verdict now comes first.
- IR-50: a step or chunk rolled back after its reads answered the discarded text's
  `subgoals`, `proof_open` and `pending_qed`.
- IR-51: "could not run" errors carried the Java stack trace.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from server.app.services.internal_models import SmallStepExecuteResult
from server.app.core.config import Server
from server.app.services import strict_steps as ss
from tests.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401

OK_CMD = {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []}
ORACLE = "unnamed\t0\nsorry\t0\noracle\tT.x\tHOL.some_oracle"
NOT_RUN = RuntimeError("Timeout waiting for the strict_after query\n\tat py4j.Gateway.invoke(Gateway.java:282)")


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
def test_ir42_the_strict_verdict_wins_over_a_probe_failure(api: Any, strict: None, after: Any) -> None:  # noqa: F811
    s = _session()
    calls = _stub(s, after)
    s.last_chunk_report = {"report": {"success": True, "timed_out": False, "proof_open": None,
                                      "pending_qed": None, "probe_error": "Timeout …",
                                      "commands": [OK_CMD]}}
    r = api(_Manager(s)).put(f"/api/v1/sessions/{SID}/document", headers=LEASE,
                             json={"text": "theory T imports Main begin\nlemma x: True by simp",
                                   "report": True})
    body = r.json()
    assert calls.count(("reset",)) == 1
    assert body["success"] is False and "reset" in body["error"], body
    assert "py4j" not in body["error"]  # IR-51: the first line only


def test_ir50_a_step_rolled_back_after_its_reads_answers_no_subgoals(api: Any, strict: None) -> None:  # noqa: F811
    s = _session()
    s.canned_step = SmallStepExecuteResult(success=True, output="ok", subgoals=["1. False"],
                                           execution_time=0.1)
    calls = _stub(s, ORACLE)
    r = api(_Manager(s)).post(f"/api/v1/sessions/{SID}/commands", headers=LEASE,
                              json={"command": "lemma x: False by some_oracle"})
    body = r.json()
    assert ("rollback",) in calls and body["success"] is False, body
    assert body["subgoals"] == []


def test_ir50_a_chunk_rolled_back_after_its_report_has_no_open_proof(api: Any, strict: None) -> None:  # noqa: F811
    s = _session()
    s.canned_chunk = {"report": {"success": True, "timed_out": False, "proof_open": True,
                                 "pending_qed": True, "commands": [OK_CMD]},
                      "execution_time": 0.1}
    calls = _stub(s, ORACLE)
    r = api(_Manager(s)).post(f"/api/v1/sessions/{SID}/verify_chunk", headers=LEASE,
                              json={"chunk": "lemma x: False by some_oracle"})
    body = r.json()
    assert ("rollback",) in calls and body["success"] is False, body
    assert body["proof_open"] is False and body["pending_qed"] is False


def test_ir51_the_first_line_of_an_exception() -> None:
    assert ss._first_line(NOT_RUN) == "Timeout waiting for the strict_after query"  # pylint: disable=protected-access
    assert ss._first_line(RuntimeError()) == "RuntimeError"  # pylint: disable=protected-access
