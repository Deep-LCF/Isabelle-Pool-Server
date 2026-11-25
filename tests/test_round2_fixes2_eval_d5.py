"""D5 of the second fix round (``BUILDER_BRIEF_ROUND2_FIXES2.md`` Part D; owner, 2026-11-23,
Q6 (iii); re-audit EVAL3-3): in T4 a cold build that ran out of its budget (``retry:
larger_timeout``) is counted in its own column (``cold.timed_out``; ``cold_timed_out`` in part A
and per variant), not as a rejection. Since C1 (the client waits ``timeout + 60 s``) the
timed-out answer arrives, and read as a rejection it made a file the session proved into T4's
safety finding (``in_session_only``, "target 0").

The reviewer's scratch test ``r3audit_EVAL/test_eval_r3.py::test_eval3_3``, inverted. No
server, no build."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "evaluation" / "training_metrics") not in sys.path:
    sys.path.insert(0, str(ROOT / "evaluation" / "training_metrics"))

from trainmetrics import analyze_t4, metrics_t4, run_t4  # noqa: E402

TIMED_OUT = {"success": False, "error": "isabelle build timed out after 1200.0s; nothing was "
             "verified: retry with a larger timeout", "retry": "larger_timeout",
             "state": "unchanged"}
REJECTED = {"success": False, "error": "*** Failed to finish proof", "retry": "change_input",
            "state": "unchanged"}


def _cold(status: int, body: Dict[str, Any]) -> Dict[str, Any]:
    class Builds:
        async def verify_bigstep_text(self, stem: str, text: str, **_kw: Any) -> Any:
            return httpx.Response(status, json=body, request=httpx.Request("POST", "http://x/b"))

    return asyncio.run(run_t4.cold_build(Builds(), "F", "x", heap="HOL", timeout_s=1200,
                                         sem=asyncio.Semaphore(1)))


def _part_a_row(cold: Dict[str, Any], proved: bool = True) -> Dict[str, Any]:
    return {"stem": "F", "blocks": 1, "in_session_proved": proved, "first_unproved": None,
            "cold": cold}


def test_d5_a_cold_timeout_is_no_rejection_and_counts_apart() -> None:
    """EVAL3-3 inverted: before, cold_verdict = False and part A said in_session_only 1."""
    assert run_t4.cold_verdict(200, TIMED_OUT) is None
    assert run_t4.cold_timed_out(200, TIMED_OUT) is True
    cold = _cold(200, TIMED_OUT)
    assert cold["accepted"] is None and cold["timed_out"] is True
    assert cold["refusal"] is not None and cold["refusal"]["retry"] == "larger_timeout"
    a = metrics_t4.summarize_t4([_part_a_row(cold)], [])["part_a"]
    assert a["judged"] == 0 and a["in_session_only"] == 0 and a["disagreements"] == []
    assert a["cold_timed_out"] == 1 and a["cold_unanswered"] == 0


@pytest.mark.parametrize("status,body,accepted,timed_out", [
    (200, {"success": True, "retry": "change_input"}, True, False),
    (200, REJECTED, False, False),
    (200, TIMED_OUT, None, True),
    (422, {"error": "invalid_request", "retry": "change_input",
           "detail": [{"loc": ["body", "theory"], "msg": "ML"}]}, False, False),
    (503, {"error": "memory_pressure", "retry": "unknown"}, None, False),
    (503, {"error": "bigstep_time_cut", "retry": "after_seconds"}, None, False),
], ids=["accepted", "rejected", "timed out", "strict refusal of the text", "memory 503",
        "time cut 503"])
def test_d5_the_three_cold_columns(status: int, body: Dict[str, Any], accepted: Optional[bool],
                                   timed_out: bool) -> None:
    cold = _cold(status, body)
    assert cold["accepted"] is accepted and cold["timed_out"] is timed_out, cold


def test_d5_no_answer_at_all_is_unanswered_not_timed_out() -> None:
    class NoAnswer:
        async def verify_bigstep_text(self, *_a: Any, **_kw: Any) -> Any:
            raise httpx.ReadTimeout("read timed out")

    cold = asyncio.run(run_t4.cold_build(NoAnswer(), "F", "x", heap="HOL", timeout_s=1,
                                         sem=asyncio.Semaphore(1)))
    assert cold["accepted"] is None and cold["timed_out"] is False
    a = metrics_t4.summarize_t4([_part_a_row(cold)], [])["part_a"]
    assert a["cold_unanswered"] == 1 and a["cold_timed_out"] == 0


def _b(variant: str, index: int, in_proved: bool, cold: Dict[str, Any]) -> Dict[str, Any]:
    return {"stem": "F", "index": index, "variant": variant, "applicable": True,
            "in_session": {"outcome": "proved" if in_proved else "failed", "proved": in_proved},
            "cold": cold}


def test_d5_part_b_counts_a_cold_timeout_in_its_own_column() -> None:
    ok = {"accepted": True, "timed_out": False}
    rows = [_b("unchanged", 0, True, ok), _b("unchanged", 1, True, ok),
            _b("sorry", 0, True, _cold(200, TIMED_OUT)),
            _b("sorry", 1, False, _cold(200, REJECTED))]
    b = metrics_t4.summarize_t4([], rows)["part_b"]["sorry"]
    assert b["cold_timed_out"] == 1 and b["in_session_only"] == 0 and b["safety_findings"] == []
    assert b["apart"] == 0 and b["both_reject"] == 1


def test_d5_a_record_that_says_timed_out_is_never_judged() -> None:
    """Whatever its ``accepted`` says (a record written by hand, or by another writer): a cold
    build marked ``timed_out`` is in its own column, never a rejection (mutant MD5-b)."""
    marked = {"accepted": False, "timed_out": True, "error": TIMED_OUT["error"]}
    a = metrics_t4.summarize_t4([_part_a_row(marked)], [])["part_a"]
    assert a["judged"] == 0 and a["in_session_only"] == 0 and a["cold_timed_out"] == 1
    rows = [_b("unchanged", 0, True, {"accepted": True, "timed_out": False}),
            _b("sorry", 0, True, marked)]
    b = metrics_t4.summarize_t4([], rows)["part_b"]["sorry"]
    assert b["in_session_only"] == 0 and b["cold_timed_out"] == 1 and b["apart"] == 0


def test_d5_a_record_from_before_the_column_keeps_its_reading() -> None:
    """Cells from 2026-11-21 to this change: ``accepted`` False, no ``timed_out``."""
    old = {"accepted": False, "error": TIMED_OUT["error"]}
    a = metrics_t4.summarize_t4([_part_a_row(old)], [])["part_a"]
    assert a["in_session_only"] == 1 and a["cold_timed_out"] == 0


def test_d5_the_report_shows_the_column() -> None:
    cold = _cold(200, TIMED_OUT)
    cell = {"manifest": {"rep": 0, "picks": [], "t4": {}},
            "part_a": [_part_a_row(cold)],
            "part_b": [_b("unchanged", 0, True, {"accepted": True, "timed_out": False}),
                       _b("sorry", 0, True, cold), _b("truncated", 0, True, cold),
                       _b("wrong_fact", 0, True, cold)]}
    text, rows = analyze_t4.snippet_t4(cell)
    assert "1 ran out of their budget" in text and "cold timed out" in text
    assert {r["variant"]: r["cold_timed_out"] for r in rows}["sorry"] == 1
    bt = analyze_t4.build_times(cell)
    assert bt["timed_out"] == 4 and bt["unanswered"] == 0
