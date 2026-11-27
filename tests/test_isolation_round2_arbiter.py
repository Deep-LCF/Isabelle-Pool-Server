"""The follow-up round to the isolation and results round (reviewer's brief 2026-11-20,
``BUILDER_BRIEF_ISOLATION_ROUND2.md``), Part B1: the comparison arbiter decides solved, unsolved
or no verdict from the server's answer, by its ``retry`` (the caller contract), not from the HTTP
status alone (re-audit FILL-5, FILL-6). The FILL tests are the reviewer's scratch tests
(``reaudit_FILL/test_fill_reaudit.py``) with their assertions inverted; the server is the real app
through ``TestClient`` with the previous round's fake session manager. No Isabelle, no server."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import pytest
from fastapi.testclient import TestClient

from server.app.main import app
from tests.test_isolation_round import world  # noqa: F401  pylint: disable=unused-import

_MCP_CMP = Path(__file__).resolve().parents[1] / "evaluation" / "MCP-comparison"
OK_TEXT = 'theory P imports Main begin\ntheorem t: "True" by simp\nend\n'
CHEAT = 'theory P imports Main begin\naxiomatization where ax: "False"\ntheorem t: "True" using ax by simp\nend\n'


def _modules(monkeypatch: Any) -> Any:
    monkeypatch.syspath_prepend(str(_MCP_CMP))
    from common import arbiter  # pylint: disable=import-outside-toplevel
    from common.metrics import AttemptResult  # pylint: disable=import-outside-toplevel
    from common.problems import Problem  # pylint: disable=import-outside-toplevel
    return arbiter, AttemptResult, Problem


def _verdict_for(monkeypatch: Any, tmp_path: Path, text: str, answer: Any) -> Dict[str, Any]:
    """``arbiter.check`` on ``text`` with the client faked: it returns ``answer`` (an
    ``httpx.Response``) or raises it (an exception)."""
    arbiter, _ar, Problem = _modules(monkeypatch)

    class _Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def verify_bigstep_text(self, **kw: Any) -> Any:
            if isinstance(answer, BaseException):
                raise answer
            return answer

    monkeypatch.setattr(arbiter, "PoolAsyncClient", _Client)
    final = tmp_path / "P.thy"
    final.write_text(text, encoding="utf-8")
    problem = Problem(name="P", theorem_name="t", imports=["Main"], statement='"True"',
                      full_text="", path=final)
    return asyncio.run(arbiter.check(problem, final, gym_url="http://x"))


def _summary_row(monkeypatch: Any, tmp_path: Path, capsys: Any, verdicts: list) -> list:
    arbiter, AttemptResult, _p = _modules(monkeypatch)
    rows = []
    for i, v in enumerate(verdicts):
        r = AttemptResult(system="isabelle_pool_server", problem="P", repeat=i)
        arbiter.record_verdict(r, v)
        rows.append(r)
    runs = tmp_path / "runs" / "isabelle_pool_server"
    runs.mkdir(parents=True)
    (runs / "results.jsonl").write_text("".join(r.to_json() + "\n" for r in rows))
    spec = importlib.util.spec_from_file_location("mcp_cmp_analyze_r2", _MCP_CMP / "analyze.py")
    analyze = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(analyze)  # type: ignore[union-attr]
    capsys.readouterr()
    analyze.summarize(tmp_path / "runs")
    out = capsys.readouterr().out
    row = next(l for l in out.splitlines() if l.startswith("| isabelle_pool_server |"))
    return [c.strip() for c in row.strip("|").split("|")][2:6]  # attempts, no verdict, pass@1, solved


def _answer(status: int, body: Optional[Dict[str, Any]] = None, raw: Optional[bytes] = None) -> httpx.Response:
    req = httpx.Request("POST", "http://x/api/v1/sessions/bigstep")
    if raw is not None:
        return httpx.Response(status, content=raw, request=req)
    return httpx.Response(status, json=body or {}, request=req)


# --- FILL-5: a strict server's refusal of a cheat is a verdict on the text -------------------


def test_b1_a_strict_refusal_of_a_cheat_is_unsolved(world: Any, monkeypatch: Any, tmp_path: Path,
                                                    capsys: Any) -> None:
    from server.app.core.config import Server  # pylint: disable=import-outside-toplevel
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/api/v1/sessions/bigstep",
                           json={"theory_name": "P", "theory": CHEAT, "field": "HOL", "timeout": 60})
    assert resp.status_code == 422 and resp.json()["retry"] == "change_input", resp.text
    verdict = _verdict_for(monkeypatch, tmp_path, CHEAT, _answer(422, resp.json()))
    print("\nB1 strict cheat:", {k: verdict.get(k) for k in ("solved", "no_verdict", "error")})
    assert verdict["solved"] is False and verdict["no_verdict"] is False
    cells = _summary_row(monkeypatch, tmp_path, capsys,
                         [verdict, {"solved": True, "ml_mode": "strict"}])
    assert cells == ["2", "0", "0.50", "1"]  # the cheat counts against pass@1


# --- FILL-6: the server's own 200 "no verdict" answers are no verdict --------------------------


async def _frozen(_bin: str = "") -> Any:
    return frozenset({"Main", "Pure"})


def test_b1_a_200_answer_that_is_no_verdict_is_recorded_as_no_verdict(world: Any, monkeypatch: Any,
                                                                       tmp_path: Path) -> None:
    from server.app.bigstep import build_verify  # pylint: disable=import-outside-toplevel
    from server.app.smallstep.internal_models import BigStepExecuteResult  # noqa: PLC0415

    async def no_table(_bin: str) -> Any:
        raise RuntimeError("isabelle ips_global_theories did not answer in 120 s")

    async def oom(self: Any, **kw: Any) -> Any:
        return BigStepExecuteResult(success=False, error="Out of memory: Run out of store",
                                    execution_time=1.0, mode="build", theory_verified=False,
                                    error_kind="memory")  # a process fact said so (B1, MEM3-1)

    sm, _sess = world

    async def no_admit(*_a: Any, **_k: Any) -> None:
        return None

    seen = {}
    with TestClient(app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(build_verify, "global_theories", no_table)
        seen["check_unavailable"] = client.post("/api/v1/sessions/bigstep", json={
            "theory_name": "P", "theory": OK_TEXT, "field": "HOL", "timeout": 60})
        monkeypatch.setattr(build_verify, "global_theories", _frozen)
        monkeypatch.setattr(build_verify.BuildVerifier, "_run_build", oom)
        monkeypatch.setattr(sm.memory_policy, "build_admit", no_admit, raising=False)
        seen["memory"] = client.post("/api/v1/sessions/bigstep", json={
            "theory_name": "P", "theory": OK_TEXT, "field": "HOL", "timeout": 60})
    for name, resp in seen.items():
        body = resp.json()
        verdict = _verdict_for(monkeypatch, tmp_path, OK_TEXT, _answer(resp.status_code, body))
        print(f"\nB1 {name}: server {resp.status_code} error_kind={body.get('error_kind')} "
              f"retry={body.get('retry')} -> solved={verdict['solved']} no_verdict={verdict['no_verdict']}")
        assert verdict["solved"] is False and verdict["no_verdict"] is True
    assert seen["check_unavailable"].status_code == 200
    assert seen["check_unavailable"].json()["error_kind"] == "check_unavailable"
    # a build that ran out of memory: 503 memory_pressure, retry unknown (round 2 decision 1)
    assert seen["memory"].status_code == 503
    assert seen["memory"].json()["error"] == "memory_pressure"
    assert seen["memory"].json()["retry"] == "unknown"


# --- One case per retry value, and the answers with none ---------------------------------------

CASES = [  # (name, answer, solved, no_verdict)
    ("solved", _answer(200, {"success": True, "theory_verified": True, "ml_mode": "strict"}), True, False),
    ("200 change_input", _answer(200, {"success": False, "theory_verified": False,
                                       "error": "Failed to finish proof", "retry": "change_input"}), False, False),
    ("200 larger_timeout", _answer(200, {"success": False, "error": "timed out after 900s",
                                         "retry": "larger_timeout"}), False, False),
    ("422 change_input", _answer(422, {"error": "invalid_request", "detail": "axiomatization",
                                       "state": "unchanged", "retry": "change_input"}), False, False),
    ("200 safe", _answer(200, {"success": False, "error_kind": "check_unavailable", "retry": "safe"}), False, True),
    ("200 after_seconds", _answer(200, {"success": False, "error_kind": "memory", "retry": "after_seconds"}), False, True),
    ("409 after_seconds", _answer(409, {"error": "bigstep_busy", "detail": "…", "state": "unchanged",
                                        "retry": "after_seconds", "retry_after_s": 5}), False, True),
    ("503 after_seconds", _answer(503, {"error": "memory_pressure", "detail": "…", "state": "unchanged",
                                        "retry": "after_seconds"}), False, True),
    ("503 bigstep_time_cut", _answer(503, {"error": "bigstep_time_cut", "detail": "…", "state": "unchanged",
                                           "retry": "after_seconds", "build_s": 1.0, "waited_s": 9.0}), False, True),
    ("404 new_session", _answer(404, {"error": "session_gone", "detail": "…", "state": "discarded",
                                      "retry": "new_session"}), False, True),
    ("504 check_state", _answer(504, {"error": "backend_timeout", "detail": "…", "state": "unknown",
                                      "retry": "check_state"}), False, True),
    # A failed answer with no `retry` ("500 no retry", "200 unreadable") stops the run since
    # the owner's E9 (b), 2026-11-20: tests/test_round2_decisions_eval.py. `retry: never` (a
    # path the server does not serve) stops it too since decision 9, 2026-11-21:
    # tests/test_round2_fixes_eval_d2.py.
    ("timeout", httpx.ReadTimeout("read timed out"), False, True),
    ("connection error", httpx.ConnectError("connection refused"), False, True),
]


@pytest.mark.parametrize("name,answer,solved,no_verdict", CASES, ids=[c[0] for c in CASES])
def test_b1_each_answer_by_its_retry(monkeypatch: Any, tmp_path: Path, name: str, answer: Any,
                                     solved: bool, no_verdict: bool) -> None:
    verdict = _verdict_for(monkeypatch, tmp_path, OK_TEXT, answer)
    assert (verdict["solved"], bool(verdict.get("no_verdict"))) == (solved, no_verdict), (name, verdict)
    if not solved:
        assert verdict["error"]  # every unsolved verdict says why
