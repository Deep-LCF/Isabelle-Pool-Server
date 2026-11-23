"""D6 of the round-2 fixes (``BUILDER_BRIEF_ROUND2_FIXES.md`` Part D): re-audit EVAL2-4. T4's
cold verdict reads ``retry`` as the MCP-comparison arbiter does: a 200 ``check_unavailable``
(``retry: safe``) is no cold verdict, not a rejection (before, it showed as a false
``in_session_only`` safety finding).

The reviewer's scratch test ``r2audit_EVAL/test_eval_r2.py::E4``, inverted; the server is the
real app through ``TestClient`` (the isolation round's fake session manager); no Isabelle."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import pytest
from fastapi.testclient import TestClient

from server.app.main import app
from tests.test_isolation_round import world  # noqa: F401  pylint: disable=unused-import

ROOT = Path(__file__).resolve().parents[1]
OK_TEXT = 'theory Ta imports Main begin\ntheorem t: "True" by simp\nend\n'


def _tm(monkeypatch: Any) -> Any:
    monkeypatch.syspath_prepend(str(ROOT / "evaluation" / "training_metrics"))
    from trainmetrics import metrics_t4, run_t4  # pylint: disable=import-outside-toplevel
    return metrics_t4, run_t4


def _answer(status: int, body: Dict[str, Any]) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", "http://x/b"))


def _cold(monkeypatch: Any, resp: httpx.Response) -> Dict[str, Any]:
    _m, run_t4 = _tm(monkeypatch)

    class Builds:
        async def verify_bigstep_text(self, stem: str, text: str, **_kw: Any) -> Any:
            return resp

    async def one() -> Any:
        return await run_t4.cold_build(Builds(), "Ta", "x", heap="HOL", timeout_s=60,
                                       sem=asyncio.Semaphore(1))

    return asyncio.run(one())


def test_d6_check_unavailable_is_no_cold_verdict(world: Any, monkeypatch: Any) -> None:
    """EVAL2-4 (scratch E4, inverted): the global-theory table cannot be read; the server
    answers 200 check_unavailable, retry safe. Part A must not count the file as proved
    in-session only."""
    from server.app.services import build_verify  # pylint: disable=import-outside-toplevel

    async def no_table(_bin: str) -> Any:
        raise RuntimeError("isabelle ips_global_theories did not answer in 120 s")

    monkeypatch.setattr(build_verify, "global_theories", no_table)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/api/v1/sessions/bigstep",
                           json={"theory_name": "Ta", "theory": OK_TEXT, "field": "HOL",
                                 "timeout": 60})
    assert resp.status_code == 200 and resp.json()["retry"] == "safe", resp.text
    cold = _cold(monkeypatch, _answer(200, resp.json()))
    assert cold["accepted"] is None, cold
    assert cold["refusal"] is not None and cold["refusal"]["retry"] == "safe"
    metrics_t4, _r = _tm(monkeypatch)
    row = {"stem": "Ta", "blocks": 1, "in_session_proved": True, "first_unproved": None,
           "cold": cold}
    part_a = metrics_t4.summarize_t4([row], [])["part_a"]
    assert part_a["in_session_only"] == 0 and part_a["cold_unanswered"] == 1, part_a


CASES = [  # (name, status, body, accepted)
    ("a success", 200, {"success": True, "theory_verified": True, "retry": "change_input"}, True),
    ("a failed proof", 200, {"success": False, "error": "Failed", "retry": "change_input"}, False),
    # its own column since round 5 (D5; owner Q6 (iii)), no rejection
    ("a build that had its whole budget", 200, {"success": False, "retry": "larger_timeout"}, None),
    ("check_unavailable", 200, {"success": False, "error_kind": "check_unavailable",
                                "retry": "safe"}, None),
    ("a failure with no retry (an old server)", 200, {"success": False, "error": "x"}, None),
    ("a strict refusal of the text", 422, {"error": "invalid_request", "retry": "change_input",
                                           "detail": [{"loc": ["body", "theory"], "msg": "ML"}]},
     False),
    ("a refusal of T4's own timeout", 422, {"error": "invalid_request", "retry": "change_input",
                                            "detail": [{"loc": ["body", "timeout"],
                                                        "msg": "<= 3600"}]}, None),
    ("theory_name_refused", 422, {"error": "theory_name_refused", "retry": "change_input",
                                  "detail": "global"}, None),
    ("503 memory_pressure", 503, {"error": "memory_pressure", "retry": "unknown"}, None),
    ("409 bigstep_busy", 409, {"error": "bigstep_busy", "retry": "after_seconds"}, None),
    ("a 409 that says theory_verified", 409, {"success": True, "retry": "after_seconds"}, None),
]


@pytest.mark.parametrize("name,status,body,accepted", CASES, ids=[c[0] for c in CASES])
def test_d6_the_cold_verdict_by_retry(monkeypatch: Any, name: str, status: int,
                                      body: Dict[str, Any], accepted: Optional[bool]) -> None:
    cold = _cold(monkeypatch, _answer(status, body))
    assert cold["accepted"] is accepted, (name, cold)
    assert (cold["refusal"] is None) == (accepted is not None), (name, cold)
