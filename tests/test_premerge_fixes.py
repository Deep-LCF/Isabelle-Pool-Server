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
        status_code = 200  # the arbiter reads the answer's status (round 2 B1)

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
    from server.app.api.v1.schemas.execution_models import CommandResponse  # pylint: disable=import-outside-toplevel

    problems = []
    if "gate" in CommandResponse.model_fields:
        problems.append("big-step's schema still has `gate`")
    if (importlib.util.find_spec("server.app.services") is not None  # the package went too
            and importlib.util.find_spec("server.app.services.gate_scan") is not None):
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
    from server.app.smallstep.theory_parsing import strip_theory_comments  # pylint: disable=import-outside-toplevel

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

    from server.app.sessions.session_class import MemoryAwareSession  # pylint: disable=import-outside-toplevel

    s = MemoryAwareSession(session_id=uuid.uuid4(), session_theories=[], loaded_theories=["x"],
                           dependency_key="k", wrapper_theory=None, session_field="HOL",
                           backend=_Backend(), task_group="default")
    s.acquire_lease(lease)
    s.fill_queries.fill_probe_at_command = lambda *a, **k: (time.sleep(1.0) or {  # type: ignore[method-assign]
        "ok": True, "subgoals": 1, "goal": "A", "shape": "atom", "split": 1, "try0": ""})
    s.fill_queries.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True, "subgoals": 1, "results": ["No proof found"]}
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s


def test_g3_a_probe_past_the_cancel_wait_is_said_and_its_helper_released_later(monkeypatch) -> None:
    """Agent F's scale model (re-audit N1): the wait scaled to 0.3 s against a 1 s probe, as
    210 s against 225 s for try0_s 30, nitpick_s 60. First the real bound itself."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.api.v1.routes.fill import fill_cancel  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.gateway.backend_waits import report_call_wait_s, reset_wait_s  # pylint: disable=import-outside-toplevel
    from server.app.sessions.session_manager import SessionManager  # pylint: disable=import-outside-toplevel
    from server.app.core.budgets import fill_probe_wait_s  # pylint: disable=import-outside-toplevel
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
        sm.fill.start_fill(primary, text="lemma a: A sorry\nlemma b: B sorry\n", commands=cmds, timeout_s=30,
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


# ----- G4: a split skeleton's leaves start on the line after the split `sorry` -------------------

def _proved(method: str) -> Dict[str, Any]:
    return {"found": True, "subgoals": 1, "results": ["outcome=some", f"method={method}"]}


_NO_PROOF = {"found": True, "subgoals": 1, "results": ["No proof found"]}
_CONJ = {"ok": True, "subgoals": 1, "goal": "C & D", "shape": "conj", "split": 2, "try0": ""}


def _split_session(replies: Dict[Any, Any], probes: Dict[int, Dict[str, Any]], reload_cmds: list) -> Any:
    """Agent F's fake (re-audit): probe answers per host, hammer answers per (host, subgoal[,
    isar]), the second pass's reload answered with ``reload_cmds``."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from test_fill_job import _Session  # pylint: disable=import-outside-toplevel

    class _SplitSession(_Session):
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def __init__(self) -> None:
            super().__init__(replies)
            self.loaded: list = []
            self.last_chunk_report = None
            self.active = 0

        def _acquire_request(self) -> None:
            self.active += 1

        def _release_request(self) -> None:
            self.active -= 1

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        @property
        def in_use(self) -> bool:
            return self.active > 0

        def fill_probe_at_command(self, index: int, *a: Any) -> Dict[str, Any]:
            return probes.get(index, {"ok": True, "subgoals": 1, "goal": "A", "shape": "atom",
                                      "split": 1, "try0": ""})

        def sledgehammer_at_command(self, index: int, subgoal: int, timeout_s: int, max_proofs: int,
                                    provers: str, isar: bool = False) -> Any:
            self.calls.append((index, subgoal, isar))
            return replies.get((index, subgoal, isar)) or replies.get((index, subgoal)) or _NO_PROOF

        def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:  # FILL2-10
            return {"checked": True, "skip_proof": False, "oracles": [], "rests_on": [], "error": None}

        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            self.loaded.append(text)
            self.last_chunk_report = {"report": {"commands": reload_cmds}}
            return SimpleNamespace(success=True)

    return _SplitSession()


def run_split_job(session: Any, text: str, cmds: list) -> Dict[str, Any]:
    """A whole fill job through ``start_fill`` (try0 on, no nitpick), to its status body."""
    from test_fill_job import _JobMgr  # pylint: disable=import-outside-toplevel

    mgr = _JobMgr()

    async def go() -> Any:
        job = mgr.fill.start_fill(session, text=text, commands=cmds, timeout_s=20, max_total_s=600,
                             provers="", try0_s=5, nitpick_s=0)
        await asyncio.wait_for(job.task, 10.0)
        return mgr.fill.fill_status(session.session_id)

    return asyncio.run(go())


def test_g4_the_text_s_own_subgoal_sorry_on_the_split_line_takes_no_leaf() -> None:
    """Agent F's test (re-audit N2): one-line apply style, the text's own `subgoal sorry` before
    the split `sorry` on the same line."""
    from test_fill_job import _cmd  # pylint: disable=import-outside-toplevel

    line = 'lemma L: "A \\<and> (C \\<and> D)" apply (rule conjI) subgoal sorry subgoal sorry done'
    c1, c2 = line.index("sorry") + 1, line.index("sorry", line.index("sorry") + 1) + 1
    cmds = [_cmd(0, "lemma", 1), _cmd(1, "apply", 1), _cmd(2, "subgoal", 1), _cmd(3, "sorry", 1, col=c1),
            _cmd(4, "subgoal", 1), _cmd(5, "sorry", 1, col=c2), _cmd(6, "done", 1)]
    # after pass 1 the second sorry (goal C & D) is the skeleton: its leaves on lines 2, 3
    reload_cmds = [_cmd(0, "lemma", 1), _cmd(1, "apply", 1), _cmd(2, "subgoal", 1), _cmd(3, "sorry", 1, col=c1),
                   _cmd(4, "subgoal", 1), _cmd(5, "apply", 1), _cmd(6, "subgoal", 2), _cmd(7, "sorry", 2, col=9),
                   _cmd(8, "subgoal", 3), _cmd(9, "sorry", 3, col=9), _cmd(10, "done", 4), _cmd(11, "done", 4)]
    s = _split_session({(6, 1): _proved("by simp"), (8, 1): _proved("by auto")}, {4: _CONJ}, reload_cmds)
    body = run_split_job(s, line + "\n", cmds)
    rows = body["results"]
    assert rows[1]["outcome"] == "proved", rows[1]
    assert "subgoal by simp\nsubgoal by auto" in body["patched_text"], body["patched_text"]


# ----- G6: two answers that said the wrong thing (the rest of G6 is docs) -----------------------

from test_memory_api import api  # noqa: E402,F401  pylint: disable=unused-import,wrong-import-position


def test_g6_a_reset_load_s_output_does_not_say_the_document_is_unchanged(api, monkeypatch) -> None:  # noqa: F811
    """Re-audit z4 P1: a timed-out `report: false` load answered `state: reset`, but its `output`
    (the step's own text) still ended "rolled back, the document is unchanged"."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.core.config import Server  # pylint: disable=import-outside-toplevel
    from test_memory_api import LEASE, SID, _Manager, _session  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True)
    s = _session()
    step_output = ("proof (prove)\ngoal (1 subgoal):\n 1. True\ntheorem a: True\n*** Command timed out "
                   "after 5000 ms (still running) — rolled back, the document is unchanged; retry with a "
                   "larger timeout")
    s.load_document = lambda *a, **k: SimpleNamespace(  # type: ignore[method-assign]
        success=False, output=step_output, error="Command timed out after 5000 ms", timed_out=True,
        inserted=True, in_node=False, execution_time=5.0)
    s.last_chunk_report = None
    body = api(_Manager(s)).put(f"/api/v1/sessions/{SID}/document", headers=LEASE, json={
        "text": 'theory T imports Main begin\nlemma a: "True" by (sleep 9)', "timeout": 5,
        "report": False}).json()
    assert (body["state"], body["retry"]) == ("reset", "larger_timeout"), body
    assert "unchanged" not in body["output"] and "empty" in body["output"], body["output"]
    assert body["output"].startswith("proof (prove)"), body["output"]  # the rest is kept


@pytest.mark.parametrize("allow_ml, mode", [(True, "build_permissive"), (False, "build_strict")])
def test_g6_big_step_s_mode_names_the_server_s_mode(monkeypatch, tmp_path, allow_ml: bool, mode: str) -> None:
    """Big-step's `mode` read `build_strict` in both modes (re-audit §3 G6)."""
    from server.app.core.config import Server  # pylint: disable=import-outside-toplevel
    from server.app.bigstep import build_verify  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", allow_ml)
    monkeypatch.setattr(build_verify, "_GLOBAL_THEORIES", frozenset({"Main"}))
    v = build_verify.BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    r = asyncio.run(v.verify(theory_name="T", theory_text="theory U imports Main begin\nend\n",
                             dependencies=["Main"], field="HOL", timeout=60))  # a name mismatch: no build
    assert r.mode == mode and r.theory_verified is False, r
