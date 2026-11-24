"""FILL2-10 (round 2 fixes E4; owner, 2026-11-21: "a lemma should never be proven by some lemma
that contains sorry"): the fill job checks every proof it finds against Isabelle's record of the
theorem's dependencies before a row says ``proved``.

Part 1, the plumbing: ``Session.fill_check_at_command`` asks the backend (Scala
``Document_Utils.fill_check_at_command_json``, the ML query ``isabelle_pool_server_fill_check``)
and parses its answer. The ML check itself was run offline against a HOL theory (the M2 case, a
``[simp]`` sorry lemma used by ``simp``/``auto``, unnamed lemmas, Isar and apply proofs, local
facts by name and as ``this``, split leaves): claude-work evidence, not a host test, since the
host suite runs no Isabelle.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import uuid
from pathlib import Path

from server.app.services import backend_waits, sledgehammer_budget
from server.app.services.session_memory import MemoryAwareSession

ROOT = Path(__file__).resolve().parents[1]
REPL_ML = ROOT / "server/repl/src/ml/REPL.ML"
DOC_UTILS = ROOT / "server/repl/src/main/scala/repl/document_utils.scala"


class _Raw:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def fill_check_at_command(self, index, text, check_s):
        self.calls.append((index, text, check_s))
        return self.reply

    def mem_stats(self):
        return {}

    def exit(self):
        return None


class _Backend:
    def __init__(self, reply):
        self.raw = _Raw(reply)

    def submit(self, fn):
        fut = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001
            fut.set_exception(e)
        return fut

    def close(self):
        return None


def _session(reply):
    return MemoryAwareSession(
        session_id=uuid.uuid4(), session_theories=[], loaded_theories=["x"], dependency_key="k",
        wrapper_theory=None, session_field="HOL", backend=_Backend(reply), task_group="default")


def test_fill_check_at_command_passes_the_text_and_parses_the_walk():
    reply = {"checked": True, "sorry": ["Scratch.m2_false"], "sorry_local": [], "sorry_unnamed": False}
    s = _session(json.dumps(reply))
    out = s.fill_check_at_command(7, "using m2_false by auto", 30)
    assert out == reply
    assert s.backend.raw.calls == [(7, "using m2_false by auto", 30)]


def test_fill_check_at_command_bad_reply_is_no_check():
    out = _session("not json").fill_check_at_command(1, "by simp", 10)
    assert out["checked"] is False and out["error"]


def test_fill_check_budgets_agree_with_scala():
    """Python waits past the JVM's own budget (REPL-11): Scala adds the same 30 s margin."""
    scala = DOC_UTILS.read_text(encoding="utf-8")
    m = re.search(r"def fill_check_budget_ms\(check_s: Int\): Long = \(check_s\.toLong \+ (\d+)L\)", scala)
    assert m and float(m.group(1)) == sledgehammer_budget.FILL_CHECK_MARGIN_S
    assert backend_waits.fill_check_wait_s(30) > sledgehammer_budget.fill_check_budget_s(30)
    assert sledgehammer_budget.fill_check_s(1) == sledgehammer_budget.FILL_CHECK_MIN_S
    assert sledgehammer_budget.fill_check_s(1000, cap_s=300) == 300


def test_the_query_is_registered_where_scala_calls_it():
    ml = REPL_ML.read_text(encoding="utf-8")
    scala = DOC_UTILS.read_text(encoding="utf-8")
    assert 'name = "isabelle_pool_server_fill_check"' in ml
    assert '"isabelle_pool_server_fill_check_query"' in scala
    # the answer keys Scala reads are the ones ML writes
    for key in ("check=ok", "sorry=", "sorry_local=", "sorry_unnamed=1", "error="):
        assert key in ml


# ---- part 2: the fill job uses only proofs that rest on no sorry it did not prove ----------------

import asyncio  # noqa: E402
import time  # noqa: E402
from typing import Any, Callable, Dict, List, Optional  # noqa: E402

from server.app.services import fill_splits, fill_stages, session_ops  # noqa: E402
from tests import test_isolation_round as tir  # noqa: E402

RESTS = "rests_on_sorry"  # RESTS


def _fact(name: str) -> Dict[str, str]:
    return {"name": f"Scratch.{name}", "short": name}


def _answer(proves: List[str], rests: List[str] = ()) -> Dict[str, Any]:  # type: ignore[assignment]
    return {"checked": True, "sorry": [_fact(n) for n in rests], "sorry_local": [], "sorry_unnamed": False,
            "proves": [_fact(n) for n in proves], "proves_local": []}


class _CheckSess(tir._FSess):  # pylint: disable=protected-access
    """The isolation round's fill fake, whose check answers from a table keyed by (host, text):
    what Isabelle's walk would say of that proof there. It records each check and whether the
    session's operation was held while it ran."""

    def __init__(self, checks: Dict[Any, Dict[str, Any]], final: Optional[Dict[Any, Dict[str, Any]]] = None,
                 **kw: Any) -> None:
        super().__init__(**kw)
        self.checks_table, self.checks = checks, []  # type: ignore[var-annotated]
        self.final_table = final or {}  # the final check's answers in patched_text (A2), after a load

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        self.checks.append((index, text, session_ops.op_lock(self).locked()))
        if self.pass2 and (index, text) in self.final_table:
            return self.final_table[(index, text)]
        return self.checks_table.get((index, text)) or {"checked": False, "error": f"no answer for {text!r}"}


def _hammer(table: Dict[int, str]) -> Callable[..., Any]:
    def hammer(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        method = table.get(index)
        return {"found": True, "subgoals": 1,
                "results": [f"Try this: {method} (2 ms)"] if method else ["No proof found"]}
    return hammer


def _two(a: str, b: str) -> Any:
    text = f"{a}\n{b}\n"
    cmds = [tir._cmd(0, "lemma", 1), tir._cmd(1, "sorry", 1, a.index("sorry") + 1),  # pylint: disable=protected-access
            tir._cmd(2, "lemma", 2), tir._cmd(3, "sorry", 2, b.index("sorry") + 1)]  # pylint: disable=protected-access
    return text, cmds


def _run_job(sess: _CheckSess, text: str, cmds: List[Dict[str, Any]], **kw: Any) -> Any:
    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, text, cmds, **kw)  # pylint: disable=protected-access
        while job.status not in ("done", "cancelled", "error"):
            await asyncio.sleep(0.02)
        return job
    return asyncio.run(go())


def test_m2_a_proof_from_a_still_sorry_target_is_not_proved_and_names_it():
    """EVAL_D8b §12 M2 run 1: sledgehammer proved a later target `using m2_false by auto`,
    m2_false an earlier target that is false and still sorry; the row said `proved`."""
    text, cmds = _two('lemma m2_false: "(1::nat) = 2" sorry', 'lemma t: "(1::nat) = 2 | False" sorry')
    sess = _CheckSess({(2, "using m2_false by auto"): _answer(["t"], rests=["m2_false"])},
                      hammer=_hammer({2: "using m2_false by auto"}))
    job = _run_job(sess, text, cmds)
    body = job.to_dict()
    row = body["results"][1]
    assert row["outcome"] == RESTS and row["method"] is None
    assert "m2_false" in row["reason"] and row["rests_on"] == ["m2_false"]
    assert "using m2_false" not in body["patched_text"] and body["filled"] == 0
    assert sess.checks == [(2, "using m2_false by auto", True)]  # in the step's own operation


#: the report of ``lemma a: "A" by simp`` / ``lemma b: "B" using a by simp`` (the final check's load)
TWO_PATCHED = {"success": True, "commands": [
    tir._cmd(0, "lemma", 1), tir._cmd(1, "by", 1, 14), tir._cmd(2, "lemma", 2),  # pylint: disable=protected-access
    tir._cmd(3, "using", 2, 14), tir._cmd(4, "by", 2, 22)]}  # pylint: disable=protected-access


def test_a_proof_from_a_target_this_job_proved_is_proved_with_depends_on():
    text, cmds = _two('lemma a: "A" sorry', 'lemma b: "B" sorry')
    sess = _CheckSess({(0, "by simp"): _answer(["a"]), (2, "using a by simp"): _answer(["b"], rests=["a"])},
                      final={(2, "using a by simp"): _answer(["b"])},  # a is proved there
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM},
                      hammer=_hammer({2: "using a by simp"}), reload_report=TWO_PATCHED)
    job = _run_job(sess, text, cmds, try0_s=1)
    body = job.to_dict()
    a, b = body["results"]
    assert a["outcome"] == "proved" and a["stage"] == "try0" and a["depends_on"] == []
    assert b["outcome"] == "proved" and b["depends_on"] == [1] and "line 1" in b["reason"]
    assert a["confirmed"] is True and b["confirmed"] is True
    assert body["final_check"]["status"] == "confirmed" and body["final_check"]["document_holds_patched_text"]
    assert "using a by simp" in body["patched_text"] and body["filled"] == 2


def test_a_dropped_proof_drops_the_rows_that_rest_on_it_until_stable():
    """i = (a): a row counts as proved only while the target it rests on is proved in
    patched_text; here A's proof goes when its split is reverted (``unsplit``, as
    ``_unsplit_all`` does), B rests on A and C on B."""
    text = 'lemma a: "A" sorry\nlemma b: "B" sorry\nlemma c: "C" sorry\n'
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    targets = fs.extract_targets(tir.THREE_CMDS)  # pylint: disable=protected-access
    job = fs.FillJob(session_id="s", text=text, timeout_s=5, max_total_s=60.0, provers="", targets=targets)
    a, b, c = job.results
    a.stage, a.outcome, a.replacement = fill_splits.STAGE_SPLIT, "proved", fill_splits.split_with_leaves(2, ["by simp", "by simp"])
    a.per_subgoal = [fs.StepResult(1, "none")]
    b.outcome, b.replacement, b.depends_on = "proved", "using a by simp", [a.target.index]
    c.outcome, c.replacement, c.depends_on = "proved", "using b by simp", [b.target.index]
    fill_splits.unsplit(a, "the job was cancelled")
    fill_stages.close_rows(job)
    rows = job.to_dict()["results"]
    assert [r["outcome"] for r in rows] == ["none", RESTS, RESTS]
    assert "line 1" in rows[1]["reason"] and "line 2" in rows[2]["reason"]
    assert "using a by simp" not in job.patched_text()[0] and "using b by simp" not in job.patched_text()[0]


def test_a_simp_sorry_lemma_that_try0_s_auto_picks_up_is_caught():
    text, cmds = _two('lemma bad [simp]: "f x = 0" sorry', 'lemma t: "f 3 = 0" sorry')
    sess = _CheckSess({(2, "by auto"): _answer(["t"], rests=["bad"])},
                      probes={0: tir.ATOM, 2: dict(tir.ATOM, try0="by auto")}, hammer=_hammer({}))
    job = _run_job(sess, text, cmds, try0_s=1)
    body = job.to_dict()
    row = body["results"][1]
    assert row["outcome"] != "proved" and row["method"] is None
    assert "bad" in row["reason"] and row["rests_on"] == ["bad"]
    assert "by auto" not in body["patched_text"]
    assert [c[:2] for c in sess.checks] == [(2, "by auto")] and all(c[2] for c in sess.checks)
    assert any(call[1] == 2 for call in sess.calls)  # the hammer still had its turn


def test_a_proof_whose_check_could_not_run_is_not_proved():
    text, cmds = _two('lemma a: "A" sorry', 'lemma b: "B" sorry')
    sess = _CheckSess({}, hammer=_hammer({0: "by blast"}))  # no answer: the check failed
    job = _run_job(sess, text, cmds)
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "error" and row["method"] is None and "could not be checked" in row["reason"]


def test_a_multi_subgoal_replacement_is_checked_once_as_patched():
    text = 'lemma a: "A & B"\n  apply (rule conjI)\n  sorry\n'
    cmds = [tir._cmd(0, "lemma", 1), tir._cmd(1, "apply", 2), tir._cmd(2, "sorry", 3, 3)]  # pylint: disable=protected-access

    def hammer(_s: Any, index: int, g: int, _isar: bool) -> Any:
        return {"found": True, "subgoals": 2, "results": [f"Try this: by {'simp' if g == 1 else 'auto'} (1 ms)"]}

    composed = "apply simp\napply auto\ndone"
    sess = _CheckSess({(1, composed): _answer(["a"])}, hammer=hammer)
    job = _run_job(sess, text, cmds)
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "proved" and row["method"] == composed
    assert sess.checks == [(1, composed, True)]


def test_a_late_proof_after_a_cancel_is_judged_by_its_own_check():
    """J1 keeps the proof of the step a cancel waited for; its check ran in that step's operation,
    so a late proof that rests on a sorry is not counted either."""
    def slow(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.3)
        return {"found": True, "subgoals": 1, "results": ["Try this: using b by simp (1 ms)"]}

    text, cmds = _two('lemma a: "A" sorry', 'lemma b: "B" sorry')
    sess = _CheckSess({(0, "using b by simp"): _answer(["a"], rests=["b"])}, hammer=slow)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, text, cmds)  # pylint: disable=protected-access
        await asyncio.sleep(0.1)
        await mgr.cancel_job(sess.session_id, sess)
        await asyncio.sleep(0.05)
        return job

    job = asyncio.run(go())
    row = job.to_dict()["results"][0]
    assert row["outcome"] != "proved" and row["method"] is None and "b" in row["rests_on"]
    assert "using b by simp" not in job.patched_text()[0]


def test_a_later_stage_s_own_reason_does_not_hide_the_refused_lemma():
    text, cmds = _two('lemma bad [simp]: "f x = 0" sorry', 'lemma t: "f 3 = 0" sorry')

    def broken(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        return {"found": False, "subgoals": 1, "error": "the provers failed (stand-in)"}

    sess = _CheckSess({(2, "by auto"): _answer(["t"], rests=["bad"])},
                      probes={0: tir.ATOM, 2: dict(tir.ATOM, try0="by auto")}, hammer=broken)
    row = _run_job(sess, text, cmds, try0_s=1).to_dict()["results"][1]
    # try0's proof was a candidate the final check refused: not proved, rests_on_sorry (third fix
    # round A1: "dropped, it becomes rests_on_sorry with the reason"); the later stage's own
    # reason is still there
    assert row["outcome"] == "rests_on_sorry" and "the provers failed" in row["reason"]
    assert "bad" in row["reason"] and row["rests_on"] == ["bad"] and row["confirmed"] is False


# ---- part 3: sledgehammer leaves out the facts that rest on sorry, but the job's proved targets ---


def test_the_job_keeps_its_proved_targets_among_sledgehammer_s_facts():
    text, cmds = _two('lemma a: "A" sorry', 'lemma b: "B" sorry')
    sess = _CheckSess({(0, "by simp"): _answer(["a"]), (2, "using a by simp"): _answer(["b"], rests=["a"])},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM},
                      hammer=_hammer({2: "using a by simp"}))
    _run_job(sess, text, cmds, try0_s=1)
    assert sess.keeps == [["a"]]  # b's step: a is proved, so sledgehammer may use it


def test_session_passes_keep_to_the_backend_as_one_string():
    from tests.test_fill_stage1a import _session as stage1a_session  # pylint: disable=import-outside-toplevel
    s = stage1a_session(json.dumps({"found": True, "subgoals": 1, "results": []}))
    s.sledgehammer_at_command(3, 1, 10, 1, "", keep=["a", "h1"])
    assert s.backend.raw.keep == "a h1"
    s.sledgehammer_at_command(3, 1, 10, 1, "")
    assert s.backend.raw.keep == ""  # none: only the default `del:` of every sorry fact


def test_the_fill_hammer_has_del_and_the_interactive_one_does_not():
    """``del:`` is the fill job's (part 2 of E4); the interactive answers are checked instead,
    so a caller still sees a suggestion that rests on sorry, listed apart (ii = (a))."""
    ml = REPL_ML.read_text(encoding="utf-8")
    fill = ml[ml.index("fun sledgehammer_fill"):ml.index("fun shape_of")]
    tip = ml[ml.index("fun sledgehammer_results"):ml.index("fun sledgehammer_fill")]
    assert "(sorry_fact_override keep bwd_state)" in fill
    assert "Sledgehammer_Fact.no_fact_override" in tip
    assert 'val keep = (case drop 5 args' in ml


# ---- part 4: the interactive answers follow the same rule (owner, ii = (a)) -----------------------

from server.app.services import success_checker as sc  # noqa: E402

M2_LINES = [  # what REPL.ML's checked sledgehammer query prints for the M2 goal
    "simp: Try this: using m2_false by simp (0.3 ms)", "metis: Try this: by (metis m2_false) (2 ms)",
    "outcome=some",
    "rests_on_sorry=m2_false\tusing m2_false by simp", "rests_on_sorry=m2_false\tby (metis m2_false)"]


def test_a_suggestion_resting_on_sorry_is_no_success_and_listed_apart():
    outcome, method = sc.classify_sledgehammer(M2_LINES)
    assert (outcome, method) == ("rests_on_sorry", None)
    resting = sc.sledgehammer_resting(M2_LINES)
    assert resting == [{"method": "using m2_false by simp", "lemmas": ["m2_false"], "assumptions": [], "reason": None},
                       {"method": "by (metis m2_false)", "lemmas": ["m2_false"], "assumptions": [], "reason": None}]
    shown, _fields = sc.sledgehammer_fields(M2_LINES)
    # owner Q3 (second fix round A5, SORRY3-6 inverted): a proof resting on sorry leaves the
    # printed list too; it stays only in rests_on_sorry
    assert shown == []


def test_a_clean_suggestion_still_wins_and_the_others_are_listed():
    lines = M2_LINES[:2] + ["Try this: by simp (1 ms)", "outcome=some", "method=by simp", M2_LINES[3]]
    assert sc.classify_sledgehammer(lines) == ("proved", "by simp")
    assert [r["method"] for r in sc.sledgehammer_resting(lines)] == ["using m2_false by simp"]


def test_found_proofs_that_could_not_be_checked_are_no_success():
    lines = ["Try this: by (metis foo) (> 1.0 s, timed out)", "outcome=some",
             "unchecked=Timeout after 10.0s\tby (metis foo)"]
    assert sc.classify_sledgehammer(lines) == ("error", None)
    assert "could not be checked" in sc.sledgehammer_resting(lines)[0]["reason"]


def test_the_routes_say_why_a_found_proof_is_no_success():
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel
    from server.app.dependencies import get_session_manager  # pylint: disable=import-outside-toplevel
    from server.app.main import app  # pylint: disable=import-outside-toplevel
    from tests import test_fill_stage1a as t1  # pylint: disable=import-outside-toplevel

    app.dependency_overrides[get_session_manager] = lambda: t1._Manager(  # pylint: disable=protected-access
        t1._Session(M2_LINES, at={"found": True, "results": list(M2_LINES)}))  # pylint: disable=protected-access
    try:
        client = TestClient(app, raise_server_exceptions=False)
        tip = client.post(f"/api/v1/sessions/{t1.SID}/sledgehammer", json={"timeout_s": 5},
                          headers=t1.LEASE).json()
        at = client.post(f"/api/v1/sessions/{t1.SID}/sledgehammer_at",
                         json={"line": 3, "subgoal": 1, "timeout_s": 5}, headers=t1.LEASE).json()
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    assert tip["success"] is False and tip["outcome"] == "rests_on_sorry" and tip["method"] is None
    assert tip["rests_on_sorry"][0] == {"method": "using m2_false by simp", "lemmas": ["m2_false"], "assumptions": [], "reason": None}
    assert "m2_false" in tip["error"] and (tip["state"], tip["retry"]) == ("unchanged", "change_input")
    assert at["found"] is False and at["outcome"] == "rests_on_sorry" and at["method"] is None
    assert at["rests_on_sorry"][1]["method"] == "by (metis m2_false)" and "m2_false" in at["error"]
    # owner Q3 (A5, SORRY3-6 inverted): the printed lists never offer a proof resting on sorry
    for shown in (tip["suggestions"], [tip["raw_output"]], at["results"]):
        assert not any("m2_false" in s for s in shown), shown


def test_a5_a_clean_suggestion_is_shown_and_the_resting_ones_are_not():
    lines = ["simp: Try this: using m2_false by simp (0.3 ms)", "e: Try this: using foo by auto (2 ms)",
             "metis: Try this: by (metis m2_false) (> 1.0 s, timed out)", "Try this: by auto (1 ms)",
             "outcome=some", "method=using foo by auto",
             "rests_on_sorry=m2_false\tusing m2_false by simp", "rests_on_sorry=m2_false\tby (metis m2_false)",
             "unchecked=Timeout after 10.0s\tby auto"]
    shown, fields = sc.sledgehammer_fields(lines)
    assert shown == ["e: Try this: using foo by auto (2 ms)"]  # a clean one; "by auto" could not be checked
    assert fields["method"] == "using foo by auto"
    assert sc.classify_sledgehammer(lines) == ("proved", "using foo by auto")


def test_the_interactive_query_checks_each_found_method():
    ml = REPL_ML.read_text(encoding="utf-8")
    tip = ml[ml.index("fun sledgehammer_results"):ml.index("fun sledgehammer_fill")]
    assert "checked_outcome_lines outcome i state (! methods) printed" in tip


# ---- part 6: the LSP MCP's advice --------------------------------------------------------------


def test_the_lsp_advice_names_the_sorry_lemmas_and_the_job_s_own_proofs():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    rows = [
        {"index": 4, "line": 3, "outcome": "none", "method": None, "reason": None, "rests_on": [], "depends_on": []},
        {"index": 9, "line": 5, "outcome": RESTS, "method": None, "rests_on": ["m2_false"], "depends_on": [],
         "reason": "sledgehammer found a proof (using m2_false by auto) that rests on m2_false, which "
                   "still contains sorry; it is not used"},
        {"index": 12, "line": 7, "outcome": "proved", "method": "by simp", "reason": None,
         "rests_on": [], "depends_on": []},
        {"index": 15, "line": 9, "outcome": "proved", "method": "using a by simp", "rests_on": [],
         "depends_on": [12], "reason": "rests on this job's own proof of the sorry at line 7; ..."},
    ]
    for row in rows:  # the fifth fix round's C3 fields: each row was tried, nothing was cut
        row.update(tried=True, cut_by=None, final_check_refused=False)
    body = {"status": "done", "n": 4, "filled": 2, "results": rows, "patched_text": "", "error": None}
    out = fill_tools.shape(body, continuing=False)
    text = " ".join(out["advice"])
    assert "[5]" in text and "m2_false" in text and "not used" in text
    assert "Line(s) [9]" in text and "[7]" in text  # depends_on in lines, as agents act
    assert out["results"][3]["depends_on"] == [7]
    by_hand = next(a for a in out["advice"] if a.startswith("Still `sorry`"))
    assert "[3]" in by_hand and "5" not in by_hand  # line 5 needs m2_false proved first


# ---- review fixes: the split pass's own document; the cancel's wait --------------------------------


def test_a_leaf_s_local_lemma_is_never_matched_to_a_first_pass_target_by_its_key():
    """The split pass reloads another text: a command index and offsets of the first pass name
    nothing there, so a leaf's local culprit with the same key is not that target's proof."""
    from server.app.services import fill_checks  # pylint: disable=import-outside-toplevel
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    targets = fs.extract_targets(tir.THREE_CMDS)  # pylint: disable=protected-access
    job = fs.FillJob(session_id="s", text="", timeout_s=5, max_total_s=60.0, provers="", targets=targets)
    first = job.results[0]
    pass1 = {"checked": True, "sorry": [], "sorry_local": [], "sorry_unnamed": False, "proves": [],
             "proves_local": [{"name": "h", "key": "cmd:10;offset:6;end_offset:7"}]}
    assert fill_checks.judge(job, first, pass1, "by simp", "try0") is None
    first.outcome, first.replacement = "proved", "by simp"
    leaf = fs.TargetResult(target=fs.SorryTarget(index=10, host_index=9, line=4, node_line=4, col=12,
                                                 end_col=17, host_kind="subgoal"))
    job.leaf_results = [leaf]
    pass2 = {"checked": True, "sorry": [], "sorry_unnamed": False, "proves": [], "proves_local": [],
             "sorry_local": [{"name": "h", "key": "cmd:10;offset:6;end_offset:7"}]}
    why = fill_checks.judge(job, leaf, pass2, "using h by simp", "sledgehammer")
    assert why is not None and "h" in why and leaf.rests_on == ["h"] and leaf.depends_on == []
    # the same key in the first pass's document is that target's proof
    second = job.results[1]
    assert fill_checks.judge(job, second, dict(pass2), "using h by simp", "sledgehammer") is None
    assert second.depends_on == [first.target.index]


def test_a_cancel_waits_for_the_check_in_the_step_s_operation(monkeypatch):
    """The step's operation holds the session for the hammer and then the check (audit F11's
    bound); the first load's term is set aside here, since its reset allowance is larger."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel
    from server.app.services.backend_waits import fill_check_wait_s  # pylint: disable=import-outside-toplevel
    from server.app.services.sledgehammer_budget import fill_check_s, http_wait_at_s  # pylint: disable=import-outside-toplevel
    for name in ("reset_wait_s", "report_call_wait_s", "read_wait_s"):
        monkeypatch.setattr(fill_stages, name, lambda *a, **k: 0.0)
    job = SimpleNamespace(timeout_s=30, try0_s=5, nitpick_s=10, load_timeout=1.0)
    assert fill_stages.job_wait_s(job) >= http_wait_at_s(30) + fill_check_wait_s(fill_check_s(30))
