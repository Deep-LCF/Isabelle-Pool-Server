"""The seventh round's closing pass (owner, 2026-11-25: "a"): the four Mediums of the round's own
new code that need no new rule (re-audit `claude-work/2026-11-25-review-round2-fixes7/REAUDIT.md`
§3): FILL9-1 and FILL9-2 (late-proof paths), ENDMCP9-1 (the LSP's proved line for another
oracle), RMVREC9-1 / FILL9-3 (D2's advice against a statement's names). Each test failed first;
the reviewers' scratch tests (``SP/r9audit_FILL/``, ``SP/r9audit_RMVREC/``) inverted."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest

from server.app.fill import fill_final, fill_stages
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess
from tests.test_fill_sorry_fix2 import _ans
from tests.sorry_check.test_fill_lemmas import GOAL

NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
C = tir._cmd  # pylint: disable=protected-access


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _lsp() -> Any:
    pytest.importorskip("mcp")
    from mcp_servers.lsp import fill_advice  # pylint: disable=import-outside-toplevel
    return fill_advice


# ---- FILL9-1: a late proof during the final load's lock wait says late_proof -----------------------


def test_fill9_1_a_late_proof_during_the_final_loads_lock_wait_says_why(monkeypatch: Any) -> None:
    """A DELETE meets a step that outlasts the cancel's wait; the step ends while the final load
    waits for the session's lock. The load read the plan's text, not patched_text: no lemma
    verdict, and `final_check.cause: late_proof` with the line, never "no reason given"."""
    fill_advice = _lsp()
    monkeypatch.setattr(fill_stages, "job_wait_s", lambda _job: 0.1)

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 4:
            time.sleep(0.8)
            return {"found": True, "subgoals": 1, "results": ["Try this: by blast (1 ms)"]}
        return NONE

    report = {"success": True, "commands": [C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2),
                                            C(3, "sorry", 2, 14), C(4, "lemma", 3), C(5, "sorry", 3, 14)]}
    for c in report["commands"]:
        c["keyword_kind"] = GOAL if c["kind"] == "lemma" else "qed"
    sess = _CheckSess({(0, "by simp"): _ans(), (4, "by blast"): _ans()},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                      hammer=hammer, reload_report=report)
    sess.fill_queries.fact_records = lambda _b: {"ok": True, "complete": True, "facts": [], "statements": []}  # type: ignore[attr-defined]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        await mgr.fill.cancel_job(sess.session_id, sess, final=True)  # the DELETE
        await _until(lambda: job.results[2].replacement is not None)
        return job

    job = asyncio.run(go())
    body = job.to_dict()
    fc = body["final_check"]
    assert body["lemmas"] is None
    assert fc["cause"] == "late_proof" and "line 3" in fc["reason"], fc
    assert fc["document_holds_patched_text"] is False
    said = " ".join(fill_advice._lemma_advice(body, fc)[0])  # pylint: disable=protected-access
    assert "no reason given" not in said and "line 3" in said


# ---- FILL9-2: a late proof after a final check that did not run keeps that check's cause -----------


@pytest.mark.parametrize("cause", ["memory_critical", "max_total_s", "release"])
def test_fill9_2_a_late_proof_keeps_the_cause_of_a_check_that_did_not_run(cause: str) -> None:
    fill_advice = _lsp()
    fc = {"status": "not_run", "loads": 0, "reason": f"the final load did not run ({cause})", "cause": cause,
          "document_holds_patched_text": False, "note": "the session's document does not hold patched_text"}
    job = SimpleNamespace(final_check=dict(fc), lemmas=None)
    body = {"status": "cancelled", "lemmas": None, "final_check": dict(fc), "stopped_by": "cancel"}
    before = fill_advice._lemma_advice(body, body["final_check"])[0]  # pylint: disable=protected-access
    fill_final.after_end(job, SimpleNamespace(outcome="proved", replacement="by simp",
                                              target=SimpleNamespace(line=7)))
    assert job.final_check == fc  # no load ran: its cause still says why
    after = fill_advice._lemma_advice(dict(body, final_check=job.final_check), job.final_check)[0]  # pylint: disable=protected-access
    assert after == before


def test_fill9_2_a_late_proof_after_nothing_was_needed_says_no_load_checked_it() -> None:
    fc = {"status": "not_needed", "loads": 0, "reason": None, "cause": None,
          "document_holds_patched_text": True, "note": "the session's document holds patched_text"}
    job = SimpleNamespace(final_check=dict(fc), lemmas=None)
    fill_final.after_end(job, SimpleNamespace(outcome="proved", replacement="by simp",
                                              target=SimpleNamespace(line=7)))
    got = job.final_check
    assert got["cause"] == "late_proof" and "line 7" in got["reason"] and "no load" in got["reason"]
    assert "that load read" not in got["reason"] and got["document_holds_patched_text"] is False


# ---- ENDMCP9-1: a lemma proved on another oracle is told so ----------------------------------------


def test_endmcp9_1_a_lemma_proved_on_eval_is_named_with_its_oracle() -> None:
    fill_advice = _lsp()
    lemmas = [{"name": "ev", "line": 2, "verdict": "proved", "cause": None, "rests_on": [], "sorry_lines": [],
               "oracles": ["holds_by_evaluation"], "error": None},
              {"name": "c", "line": 4, "verdict": "proved", "cause": None, "rests_on": [], "sorry_lines": [],
               "oracles": [], "error": None}]
    body = {"status": "done", "lemmas": lemmas, "final_check": {"status": "confirmed", "cause": None}}
    said = " ".join(fill_advice._lemma_advice(body, body["final_check"])[0])  # pylint: disable=protected-access
    assert "no oracle" not in said
    assert "holds_by_evaluation" in said and "`ev` (line 2" in said and "`c` (line 4)" in said


def test_endmcp9_1_the_fill_tool_text_does_not_say_no_oracle() -> None:
    _lsp()
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    src = " ".join(open(fill_tools.__file__, encoding="utf-8").read().split())
    assert "no sorry and no oracle in its record" not in src, "the description contradicts D3"


# ---- RMVREC9-1 / FILL9-3: D2's advice against each name a statement binds ---------------------------


def test_rmvrec9_1_a_row_resting_on_one_name_of_a_proved_statement_is_told_call_again() -> None:
    fill_advice = _lsp()
    rows = [{"line": 9, "outcome": "rests_on_sorry", "rests_on": ["foo"], "confirmed": None}]
    lemmas = [{"name": "foo, a, b", "line": 2, "verdict": "proved"}]
    (line,) = fill_advice._sorry_advice(rows, lemmas)  # pylint: disable=protected-access
    assert "this job proved foo" in line and "Prove those first" not in line


def test_fill9_3_a_name_no_lemma_verdict_names_is_not_told_it_still_holds_sorry_for_sure() -> None:
    """A local `have h` or a locale lemma `loc.x`: no lemma verdict carries that name, so the MCP
    cannot tell whether this job proved it; the advice says what the row shows (it rests on h in
    the submitted text) and both ways forward, never a flat "Prove those first"."""
    fill_advice = _lsp()
    rows = [{"line": 9, "outcome": "rests_on_sorry", "rests_on": ["h"], "confirmed": None}]
    lemmas = [{"name": "outer", "line": 2, "verdict": "proved"}]
    (line,) = fill_advice._sorry_advice(rows, lemmas)  # pylint: disable=protected-access
    assert "submitted text" in line and "patched_text" in line
    no_lemmas = fill_advice._sorry_advice(rows, None)  # pylint: disable=protected-access
    assert no_lemmas and "submitted text" in no_lemmas[0]


# ---- owner, 2026-11-25 ("a"): one rule for a late proof (CLOSE-1, CLOSE-2) ------------------------
# A late proof always clears the lemma verdicts and the document flag; it becomes the cause only
# when the record had none, and never replaces one.


def _late(fc: dict) -> Any:
    job = SimpleNamespace(final_check=dict(fc), lemmas=[{"name": "a"}])
    fill_final.after_end(job, SimpleNamespace(outcome="proved", replacement="by simp",
                                              target=SimpleNamespace(line=7)))
    return job


def test_close1_a_late_proof_after_a_memory_stop_clears_the_document_flag() -> None:
    fc = {"status": "not_run", "loads": 0, "reason": "stopped by a memory error", "cause": "memory_error",
          "document_holds_patched_text": True, "note": "the session's document holds patched_text"}
    job = _late(fc)
    got = job.final_check
    assert (got["cause"], got["reason"]) == ("memory_error", "stopped by a memory error")
    assert got["document_holds_patched_text"] is False and "line 7" in got["note"]
    assert job.lemmas is None


@pytest.mark.parametrize("cause,status,loads", [
    ("memory_error", "not_confirmed", 1), ("memory_critical", "not_confirmed", 1), ("max_total_s", "not_confirmed", 1),
    ("session_lost", "not_confirmed", 1), ("second_check", "not_confirmed", 2), ("load_failed", "not_confirmed", 1),
    ("job_error", "not_confirmed", 1), ("memory_critical", "not_run", 0), ("release", "not_run", 0)])
def test_close2_a_late_proof_never_replaces_a_cause(cause: str, status: str, loads: int) -> None:
    fc = {"status": status, "loads": loads, "reason": f"the final load ended ({cause})", "cause": cause,
          "document_holds_patched_text": True, "note": "holds"}
    got = _late(fc).final_check
    assert (got["status"], got["loads"], got["cause"], got["reason"]) == (status, loads, cause, fc["reason"])
    assert got["document_holds_patched_text"] is False


def test_close2_after_a_memory_error_the_lsp_still_advises_no_new_job() -> None:
    fill_advice = _lsp()
    fc = {"status": "not_confirmed", "loads": 1, "cause": "memory_error",
          "reason": "the load ran out of memory (Out of memory); the document was reset",
          "document_holds_patched_text": False, "note": "the session's document does not hold patched_text"}
    rows = [{"index": 3, "line": 2, "outcome": "rests_on_sorry", "rests_on": ["h"], "method": None, "reason": "r",
             "tried": True, "cut_by": None, "confirmed": None, "leaves": None, "per_subgoal": []},
            {"index": 5, "line": 7, "outcome": "proved", "rests_on": [], "method": "by simp", "reason": None,
             "tried": True, "cut_by": None, "confirmed": None, "leaves": None, "per_subgoal": []}]
    body = {"status": "cancelled", "n": 2, "done": 2, "filled": 1, "results": rows, "lemmas": None,
            "patched_text": "x", "error": None, "stopped_by": "cancel", "stopping": False, "final_check": dict(fc)}
    job = _late(fc)
    after = fill_advice.shape(dict(body, final_check=job.final_check), continuing=False)["advice"]
    assert not any("call isabelle_fill_sorries again" in a for a in after), after


def test_a_late_proof_with_no_cause_is_the_cause() -> None:
    ran = _late({"status": "confirmed", "loads": 1, "reason": None, "cause": None,
                 "document_holds_patched_text": True, "note": "holds"}).final_check
    assert ran["cause"] == "late_proof" and "after the final load" in ran["reason"]
    none = _late({"status": "not_needed", "loads": 0, "reason": None, "cause": None,
                  "document_holds_patched_text": True, "note": "holds"}).final_check
    assert none["cause"] == "late_proof" and "no load checked it" in none["reason"]


# ---- CLOSE-5: D2's advice for a split leaf -----------------------------------------------------------


def test_close5_a_split_leaf_resting_on_a_target_this_job_proved_gets_the_d2_line() -> None:
    _lsp()
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    def row(line: int, outcome: str, **kw: Any) -> Any:
        r = {"index": line + 10, "line": line, "outcome": outcome, "method": None, "reason": None, "rests_on": [],
             "tried": True, "cut_by": None, "confirmed": True, "stage": "hammer", "goal": None, "shape": None,
             "split": None, "nitpick": None, "leaves": None, "per_subgoal": []}
        r.update(kw)
        return r

    leaves = [{"leaf": 1, "outcome": "proved", "method": "by simp", "rests_on": [], "tried": True, "cut_by": None,
               "confirmed": True},
              {"leaf": 2, "outcome": "rests_on_sorry", "method": None, "rests_on": ["a"],
               "reason": "it rests on a, which still contains sorry", "tried": True, "cut_by": None,
               "confirmed": None}]
    rows = [row(1, "proved", method="by simp", stage="try0"),
            row(3, "split", method="apply (intro conjI)\nsubgoal by simp\nsubgoal sorry\ndone", stage="split",
                split={"k": 2, "proved": 1}, leaves=leaves, reason="split into 2 leaves, 1 proved")]
    lemmas = [{"name": "a", "line": 1, "verdict": "proved", "cause": None, "rests_on": [], "sorry_lines": [],
               "oracles": [], "error": None},
              {"name": "c", "line": 3, "verdict": "rests_on_sorry", "cause": None, "rests_on": [],
               "sorry_lines": [5], "oracles": [], "error": None}]
    body = {"status": "done", "n": 2, "done": 2, "filled": 1, "results": rows, "lemmas": lemmas,
            "patched_text": "t", "error": None, "stopped_by": None, "stopping": False,
            "final_check": {"status": "confirmed", "loads": 1, "reason": None, "cause": None,
                            "document_holds_patched_text": True, "note": None}}
    advice = fill_tools.shape(body, continuing=False)["advice"]
    (line,) = [a for a in advice if "this job proved a" in a]
    assert "3 (leaf 2)" in line
