"""The pre-merge round after the re-audit (REVIEW_FULL_OPERATION_ROUND2.md §2, G1–G6), host side:
one section per item, each failing before its fix. Agent F's scenario tests and the missing
tests of G5 are in tests/test_full_operation_fixes.py.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any, Dict

import pytest

_MCP_CMP = Path(__file__).resolve().parents[1] / "evaluation" / "MCP-comparison"


def _arbiter(monkeypatch: Any, answer: Dict[str, Any]) -> Any:
    """The MCP-comparison arbiter with its client answering ``answer``."""
    monkeypatch.syspath_prepend(str(_MCP_CMP))
    from common import arbiter  # pylint: disable=import-outside-toplevel

    class _Resp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> Dict[str, Any]:
            return answer

    class _Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def verify_bigstep_text(self, **kw: Any) -> Any:
            return _Resp()

    monkeypatch.setattr(arbiter, "PoolAsyncClient", _Client)
    return arbiter


def _check(arbiter: Any, tmp_path: Path, text: str, theorem: str = "t") -> Dict[str, Any]:
    from common.problems import Problem  # pylint: disable=import-outside-toplevel

    final = tmp_path / "P.thy"
    final.write_text(text, encoding="utf-8")
    problem = Problem(name="P", theorem_name=theorem, imports=["Main"], statement='"True"',
                      full_text="", path=final)
    return asyncio.run(arbiter.check(problem, final, gym_url="http://x"))


# ----- G1: the gate is removed (owner, 2026-11-19: "remove gate, its a failure") ----------------

def test_g1_no_gate_anywhere_and_the_arbiter_keeps_the_mode(monkeypatch, tmp_path, capsys) -> None:
    from server.app.api.v1.schemas.API_models import CommandResponse  # pylint: disable=import-outside-toplevel

    problems = []
    if "gate" in CommandResponse.model_fields:
        problems.append("big-step's schema still has `gate`")
    if importlib.util.find_spec("server.app.services.gate_scan") is not None:
        problems.append("services/gate_scan.py is still there")

    arbiter = _arbiter(monkeypatch, {"theory_verified": True, "ml_mode": "permissive"})
    verdict = _check(arbiter, tmp_path, 'theory P imports Main begin\ntheorem t: "True" by simp\nend\n')
    if verdict.get("solved") is not True or verdict.get("ml_mode") != "permissive":
        problems.append(f"the arbiter's verdict lost the score or the mode: {verdict}")
    if {"gate", "outside_gate"} & set(verdict):
        problems.append(f"the arbiter's verdict still has gate fields: {sorted(verdict)}")
    from common.metrics import AttemptResult  # pylint: disable=import-outside-toplevel

    result = AttemptResult(system="isabelle_pool_server", problem="P", repeat=0)
    arbiter.record_verdict(result, verdict)
    if (result.arbiter_solved, result.arbiter_ml_mode) != (True, "permissive"):
        problems.append("record_verdict lost the score or the mode")
    row = json.loads(result.to_json())
    if any("gate" in k for k in row):
        problems.append(f"the result row still has gate fields: {[k for k in row if 'gate' in k]}")

    # analyze runs without the gate, also on a row written while the gate existed
    runs = tmp_path / "runs" / "isabelle_pool_server"
    runs.mkdir(parents=True)
    old_row = dict(row, arbiter_outside_gate=False, arbiter_gate_findings=[])
    (runs / "results.jsonl").write_text(json.dumps(row) + "\n" + json.dumps(old_row) + "\n")
    spec = importlib.util.spec_from_file_location("mcp_cmp_analyze", _MCP_CMP / "analyze.py")
    analyze = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(analyze)  # type: ignore[union-attr]
    try:
        analyze.summarize(tmp_path / "runs")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        problems.append(f"analyze failed: {type(exc).__name__}: {exc}")
    out = capsys.readouterr().out
    if "gate" in out:
        problems.append("analyze still prints a gate count")
    if "permissive" not in out:
        problems.append("analyze does not show the servers' ml_mode")
    assert not problems, problems


# ----- G2: the arbiter matches the exact target name outside comments; `\<proof>` is a cheat ----

_PROVED = 'theory P imports Main begin\ntheorem t: "True" by simp\nend\n'


@pytest.mark.parametrize("text, theorem, solved, why", [
    (_PROVED, "t", True, "the real name passes"),
    (_PROVED.replace("theorem t:", "lemma t [simp]:"), "t", True, "a lemma of that name passes"),
    (_PROVED.replace("theorem t:", "theorem t_extra:"), "t", False, "a name that only begins with it"),
    ('theory P imports Main begin\n(* theorem t: "True" *)\ntheorem u: "True" by simp\nend\n', "t", False,
     "the name only in a comment"),
    (_PROVED.replace("by simp", "\\<proof>"), "t", False, "Isabelle's dummy proof"),
    (_PROVED.replace("by simp", "by simp (* sorry, oops *)"), "t", True, "a sorry only in a comment"),
])
def test_g2_the_arbiter_finds_the_target_and_the_cheats_outside_comments(
        monkeypatch, tmp_path, text: str, theorem: str, solved: bool, why: str) -> None:
    arbiter = _arbiter(monkeypatch, {"theory_verified": True, "ml_mode": "permissive"})
    verdict = _check(arbiter, tmp_path, text, theorem)
    assert verdict["solved"] is solved, (why, verdict)


def test_g2_the_arbiter_strips_comments_as_the_server_s_canonical_parse(monkeypatch) -> None:
    """The arbiter may import the client only (tests/test_dependency_rules.py), so it keeps its
    own copy of the comment rule; this pins it to the server's."""
    from server.app.services.theory_parsing import strip_theory_comments  # pylint: disable=import-outside-toplevel

    arbiter = _arbiter(monkeypatch, {})
    for text in ["a (* b *) c", "a (* b (* nested *) still *) c\nd", "(* open", "x *) y", "\"(*\" z *)",
                 "theorem t (* one\ntwo *) : x"]:
        assert arbiter.strip_comments(text) == strip_theory_comments(text), text


# ----- G3: the cancel's bound covers the probe and a first load; past it, say so and release later

class _Backend:
    def submit(self, fn: Any) -> Any:
        import concurrent.futures  # pylint: disable=import-outside-toplevel
        fut: Any = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001  pylint: disable=broad-exception-caught
            fut.set_exception(e)
        return fut

    def close(self) -> None:
        pass


def _real(sm: Any, lease: str) -> Any:
    """A real session (agent F's scale model) whose try0/nitpick probe takes 1 s."""
    import time  # pylint: disable=import-outside-toplevel
    import uuid  # pylint: disable=import-outside-toplevel

    from server.app.services.session_memory import MemoryAwareSession  # pylint: disable=import-outside-toplevel

    s = MemoryAwareSession(session_id=uuid.uuid4(), session_theories=[], loaded_theories=["x"],
                           dependency_key="k", wrapper_theory=None, session_field="HOL",
                           backend=_Backend(), task_group="default")
    s.acquire_lease(lease)
    s.fill_probe_at_command = lambda *a, **k: (time.sleep(1.0) or {  # type: ignore[method-assign]
        "ok": True, "subgoals": 1, "goal": "A", "shape": "atom", "split": 1, "try0": ""})
    s.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True, "subgoals": 1, "results": ["No proof found"]}
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s


def test_g3_a_probe_past_the_cancel_wait_is_said_and_its_helper_released_later(monkeypatch) -> None:
    """Agent F's scale model (re-audit N1): the wait scaled to 0.3 s against a 1 s probe, as
    210 s against 225 s for try0_s 30, nitpick_s 60. First the real bound itself."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.api.v1.routes.fill import fill_cancel  # pylint: disable=import-outside-toplevel
    from server.app.services import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.services.backend_waits import report_call_wait_s, reset_wait_s  # pylint: disable=import-outside-toplevel
    from server.app.services.session_manager import SessionManager  # pylint: disable=import-outside-toplevel
    from server.app.services.sledgehammer_budget import fill_probe_wait_s  # pylint: disable=import-outside-toplevel
    from test_fill_job import _cmd  # pylint: disable=import-outside-toplevel

    problems = []
    bound = fill_stages.job_wait_s(SimpleNamespace(timeout_s=30, try0_s=30, nitpick_s=60, load_timeout=120.0))
    if bound < fill_probe_wait_s(30, 60):
        problems.append(f"the bound {bound} s is below the probe's {fill_probe_wait_s(30, 60)} s")
    if bound < reset_wait_s() + report_call_wait_s(120.0):
        problems.append(f"the bound {bound} s is below a first load with its reset")

    monkeypatch.setattr(fill_stages, "job_wait_s", lambda job: 0.3)

    async def go() -> Any:
        sm = SessionManager()
        sm.memory_management_enabled = False
        primary, helper = _real(sm, "lease-p"), _real(sm, "lease-h")

        async def one_helper(manager: Any, job: Any, session: Any, n: int) -> list:
            return [(helper, "lease-h")]

        monkeypatch.setattr(fill_stages, "acquire_siblings", one_helper)
        cmds = [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, col=12), _cmd(2, "lemma", 2), _cmd(3, "sorry", 2, col=12)]
        sm.start_fill(primary, text="lemma a: A sorry\nlemma b: B sorry\n", commands=cmds, timeout_s=30,
                      max_total_s=600, provers="", try0_s=30, nitpick_s=60, parallel=2)
        await asyncio.sleep(0.2)
        assert primary.in_use and helper.in_use  # both probes run
        answer = await fill_cancel(session=primary, session_manager=sm)
        await asyncio.sleep(1.5)  # every probe has ended now
        return answer, helper.leased, helper.in_use

    answer, leased, in_use = asyncio.run(go())
    said = {k: answer.get(k) for k in ("cancelled", "status", "state", "retry")}
    if (said["state"], said["retry"]) != ("unknown", "check_state") or "still" not in str(answer.get("note")):
        problems.append(f"the cancel answered as if the session were free: {said}")
    if leased or in_use:
        problems.append(f"the helper stayed leased (leased={leased}, in_use={in_use})")
    assert not problems, problems
