"""The seventh round (round 2): the replacement round's re-audit findings, fixed test first
(`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`)."""
from __future__ import annotations

import re
from typing import Any
from pathlib import Path

from server.app.sorry_check import fill_lemmas
from server.app.sorry_check.fill_lemmas import Fact
from tests.test_round2_fixes6_a2 import GOAL, by_name, cmd

ROOT = Path(__file__).resolve().parent.parent


# ---- item 1, LEMMA8-2 / MCPREC8-6: Isabelle's skip-proof commands, not the word `sorry` alone ----

# lemma p: "(2::nat) + 2 = 4"   (1)
# proof -                        (2)
#   have u: "False" \<proof>     (3)   unused: the lemma's record is clean (harness LEMMA8 P1)
#   show ?thesis by simp         (4)
# qed                            (5)
PROOF_SYMBOL = [cmd(0, "lemma", 1, GOAL), cmd(1, "proof", 2, "prf_block"), cmd(2, "have", 3, "prf_goal", 3),
                cmd(3, "\\<proof>", 3, "qed", 19), cmd(4, "show", 4, "prf_asm_goal", 3),
                cmd(5, "by", 4, "qed", 16), cmd(6, "qed", 5, "qed_block")]


def test_an_unused_proof_symbol_leaves_its_lemma_resting_on_sorry() -> None:
    """`\\<proof>` is the same skip-proof command as `sorry` (Pure.thy); the report names it
    `\\<proof>` (live, 2026-11-24). An Isabelle build rejects it (method.ML:155-158), so the lemma is
    not proved although its record is clean."""
    got = by_name(fill_lemmas.verdicts(PROOF_SYMBOL, _recs(Fact("p", 0, [], [], None), names={0: ["p"]})))
    assert got["p"]["verdict"] == fill_lemmas.RESTS
    assert got["p"]["sorry_lines"] == [3]


def test_the_skip_proof_commands_are_ips_stricts_one_list() -> None:
    """One source: the Python set equals IPS_Strict.ML's `cheat_commands` (the strict mode's list
    of Isabelle's skip-proof commands), read from the ML file."""
    src = (ROOT / "server/repl/src/ml/IPS_Strict.ML").read_text(encoding="utf-8")
    m = re.search(r"val cheat_commands = \[(.*?)\];", src)
    assert m is not None
    ml = re.findall(r'"([^"]*)"', m.group(1))
    assert set(ml) == set(fill_lemmas.SKIP_PROOF_COMMANDS)


# ---- item 2, LEMMA8-1: the split pass checks leaves against the submitted text (owner D2) ----------

from tests import test_isolation_round as tir  # noqa: E402
from tests.test_round2_fixes6_a3 import NONE, Sess, clean, run_job, sorried  # noqa: E402
from tests.test_round2_fixes6_a3 import cmd as rcmd  # noqa: E402

SPLIT_TEXT = 'lemma x: "X" sorry\nlemma s: "C & D" sorry\n'
SPLIT_CMDS = [rcmd(0, "lemma", 1), rcmd(1, "sorry", 1, 14), rcmd(2, "lemma", 2), rcmd(3, "sorry", 2, 18)]
# the split pass's reload: the submitted text with only s's skeleton in (x keeps its sorry)
SPLIT_PASS2 = {"success": True, "commands": [
    rcmd(0, "lemma", 1), rcmd(1, "sorry", 1, 14), rcmd(2, "lemma", 2), rcmd(3, "apply", 2, 18),
    rcmd(4, "subgoal", 3), rcmd(5, "sorry", 3, 9), rcmd(6, "subgoal", 4), rcmd(7, "sorry", 4, 9),
    rcmd(8, "done", 5)]}
SPLIT_FINAL = {"success": True, "commands": [
    rcmd(0, "lemma", 1), rcmd(1, "by", 1, 14), rcmd(2, "lemma", 2), rcmd(3, "sorry", 2, 18)]}


def _leaf_hammer(s: Any, i: int, _g: int, _isar: bool) -> Any:
    if not s.pass2:
        return ({"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]} if i == 0 else NONE)
    return {"found": True, "subgoals": 1, "results": ["Try this: using x by simp (1 ms)"]}


def test_the_split_pass_reloads_the_submitted_text_with_only_the_split_skeletons() -> None:
    """A leaf is checked where every other target still holds its `sorry`, as a pass-1 row is: a
    leaf that uses x (proved by this job in pass 1) rests on x's sorry and is not proved. No row
    depends on another row's proof, so the final load cannot leave a leaf on a dropped proof."""
    sess = Sess({(0, "by simp"): clean(), (4, "using x by simp"): sorried("x"),
                 (6, "using x by simp"): sorried("x")},
                [SPLIT_PASS2, SPLIT_FINAL],
                probes={2: tir.CONJ, ("p2", 4): tir.ATOM, ("p2", 6): tir.ATOM}, hammer=_leaf_hammer)
    job = run_job(sess, SPLIT_TEXT, SPLIT_CMDS, split=True)
    reload = sess.texts[0]
    assert 'lemma x: "X" sorry' in reload, reload  # x's pass-1 proof is not in the split pass's text
    assert "subgoal sorry" in reload, reload  # s's skeleton is
    body = job.to_dict()
    x, s = body["results"]
    assert x["outcome"] == "proved"
    assert all(lf["outcome"] != "proved" for lf in s["leaves"]), s["leaves"]
    assert all(lf["rests_on"] == ["x"] for lf in s["leaves"]), s["leaves"]
    assert "using x by simp" not in body["patched_text"]


# ---- item 4, ROW8-2 / LEMMA8-4: another oracle than skip_proof (owner D3) ---------------------------

from server.app.sorry_check import fill_checks  # noqa: E402


def test_a_step_resting_on_eval_is_proved_and_names_the_oracle() -> None:
    """`by eval` (permissive mode): Isabelle accepts it and records the oracle; the row is proved,
    the oracle named (owner D3). skip_proof still refuses."""
    v = fill_checks.step_verdict(clean(oracles=["Code_Evaluation.holds_by_evaluation"]))
    assert v.proved and v.outcome == "proved"
    assert v.oracles == ["Code_Evaluation.holds_by_evaluation"]
    both = fill_checks.step_verdict(clean(skip_proof=True, oracles=["skip_proof", "eval"], rests_on=["bad"]))
    assert not both.proved and both.outcome == "rests_on_sorry"


def test_a_fill_row_resting_on_eval_is_proved_with_its_oracle_in_the_body() -> None:
    sess = Sess({(0, "by eval"): clean(oracles=["Code_Evaluation.holds_by_evaluation"])},
                [{"success": True, "commands": [rcmd(0, "lemma", 1), rcmd(1, "by", 1, 14)]}],
                probes={0: dict(tir.ATOM, try0="by eval")}, hammer=lambda *a: NONE)
    job = run_job(sess, 'lemma e: "(2::nat) + 2 = 4" sorry\n',
                  [rcmd(0, "lemma", 1), rcmd(1, "sorry", 1, 29)], try0_s=1)
    (row,) = job.to_dict()["results"]
    assert row["outcome"] == "proved", row
    assert row["oracles"] == ["Code_Evaluation.holds_by_evaluation"], row


def test_a_lemma_resting_on_eval_is_proved_and_names_the_oracle() -> None:
    got = by_name(fill_lemmas.verdicts(PROOF_SYMBOL[:1] + [cmd(1, "by", 1, "qed", 14)],
                                       _recs(Fact("p", 0, ["Code_Evaluation.holds_by_evaluation"], [], None),
                                             names={0: ["p"]})))
    assert got["p"]["verdict"] == fill_lemmas.PROVED
    assert got["p"]["oracles"] == ["Code_Evaluation.holds_by_evaluation"]
    assert got["p"]["error"] is None


# ---- item 5, LEMMA8-6: a late result changes the lemmas only when it changed patched_text ------------

from types import SimpleNamespace  # noqa: E402

from server.app.fill import fill_final  # noqa: E402


def _ended_job() -> SimpleNamespace:
    return SimpleNamespace(final_check={"status": "confirmed", "loads": 1, "reason": None, "cause": None,
                                        "document_holds_patched_text": True, "note": "holds"},
                           lemmas=[{"name": "a", "line": 1, "verdict": "proved", "rests_on": [],
                                    "sorry_lines": [], "oracles": [], "error": None}])


def test_a_late_result_that_is_no_proof_changes_nothing() -> None:
    job = _ended_job()
    fill_final.after_end(job, SimpleNamespace(outcome="skipped", replacement=None,
                                              target=SimpleNamespace(line=2)))
    assert job.lemmas is not None and job.final_check["document_holds_patched_text"] is True
    assert job.final_check["cause"] is None


def test_a_late_proof_nulls_the_lemmas_with_a_cause_the_lsp_words() -> None:
    pytest = __import__("pytest")
    pytest.importorskip("mcp")
    from mcp_servers.lsp import fill_advice  # pylint: disable=import-outside-toplevel
    job = _ended_job()
    fill_final.after_end(job, SimpleNamespace(outcome="proved", replacement="by simp",
                                              target=SimpleNamespace(line=2)))
    fc = job.final_check
    assert job.lemmas is None and fc["document_holds_patched_text"] is False
    assert fc["cause"] == "late_proof" and "line 2" in fc["reason"]
    said = " ".join(fill_advice._lemma_advice({"status": "done", "lemmas": None, "final_check": fc},  # pylint: disable=protected-access
                                              fc)[0])
    assert "no reason given" not in said and "line 2" in said


# ---- item 3, LEMMA8-3 / LEMMA8-5 / MCPREC8-1 / RMV8-1 / RMV8-2: `cannot_be_read` says why (owner D4) --

from server.app.sorry_check.fill_lemmas import Records  # noqa: E402


def _recs(*rows: Fact, names: Any, complete: bool = True) -> Records:
    """A record as ``lemma_records`` reads it: the facts, and each goal statement's names as
    Isabelle's statement grammar reads them (by the report index of the statement's command)."""
    return Records(list(rows), complete, None, names)


def _advice(lemmas: Any) -> str:
    pytest = __import__("pytest")
    pytest.importorskip("mcp")
    from mcp_servers.lsp import fill_advice  # pylint: disable=import-outside-toplevel
    body = {"status": "done", "lemmas": lemmas, "final_check": {"status": "confirmed", "cause": None}}
    return " ".join(fill_advice._lemma_advice(body, body["final_check"])[0])  # pylint: disable=protected-access


# lemma fa: "A & B"           (1)
#   apply (rule conjI)        (2)
#   apply simp                (3)
#   done                      (4)   fails: a goal is left; `done` never forks, so no fact is stored
# lemma ok: "C" by simp       (5)
DONE_FAILS = [cmd(0, "lemma", 1, GOAL), cmd(1, "apply", 2, "prf_script"), cmd(2, "apply", 3, "prf_script"),
              cmd(3, "done", 4, "qed_script", 3, "failed", "Failed to finish proof\nAt command \"done\""),
              cmd(4, "lemma", 5, GOAL), cmd(5, "by", 5, "qed", 18)]


def test_a_named_lemma_whose_proof_failed_is_named_and_says_failed_proof() -> None:
    """LEMMA8-3: `fa` stores no fact (its `done` failed). Isabelle's grammar names it, and its
    report holds the failed command: `cannot_be_read`, cause `failed_proof`, Isabelle's error."""
    got = by_name(fill_lemmas.verdicts(DONE_FAILS, _recs(Fact("ok", 4, [], [], None),
                                                         names={0: ["fa"], 4: ["ok"]})))
    fa = got["fa"]
    assert (fa["line"], fa["verdict"], fa["cause"]) == (1, "cannot_be_read", "failed_proof")
    assert fa["error"] == "Failed to finish proof"
    assert (got["ok"]["verdict"], got["ok"]["cause"]) == ("proved", None)
    said = _advice(list(got.values()))
    assert "`fa` (line 1)" in said and "unnamed" not in said


def test_a_lemma_given_up_by_oops_says_failed_proof() -> None:
    """LEMMA8-3: `oops` (Isabelle's `qed_global` kind) forgets the proof: no fact, no error."""
    oops = [cmd(0, "lemma", 1, GOAL), cmd(1, "apply", 2, "prf_script"), cmd(2, "oops", 3, "qed_global")]
    (got,) = fill_lemmas.verdicts(oops, _recs(names={0: ["g"]})) or []
    assert (got["name"], got["verdict"], got["cause"]) == ("g", "cannot_be_read", "failed_proof")
    assert "oops" in got["error"]


def test_an_unnamed_lemma_says_unnamed_and_the_lsp_says_name_it() -> None:
    """LEMMA8-5 / MCPREC8-1: an unnamed lemma stores no fact; the LSP must not tell the agent a
    proof failed (it would loop), but to name it."""
    unnamed = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 20)]
    (got,) = fill_lemmas.verdicts(unnamed, _recs(names={0: []})) or []
    assert (got["name"], got["verdict"], got["cause"]) == (None, "cannot_be_read", "unnamed")
    said = _advice([got])
    assert "name it" in said.lower() and "Fix that proof" not in said and "failed" not in said


def test_a_record_that_could_not_be_read_says_read_failed() -> None:
    unnamed = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 20)]
    (got,) = fill_lemmas.verdicts(unnamed, Records([], False, "the query timed out", None)) or []
    assert (got["verdict"], got["cause"]) == ("cannot_be_read", "read_failed")
    assert "the query timed out" in got["error"]
    (cut,) = fill_lemmas.verdicts(unnamed, _recs(names={0: ["k"]}, complete=False)) or []
    assert (cut["name"], cut["cause"]) == ("k", "read_failed") and "incomplete" in cut["error"]
    said = _advice([got])
    assert "could not read" in said and "Fix that proof" not in said


def test_a_failed_proof_inside_a_stored_lemma_says_failed_proof() -> None:
    recs = _recs(Fact("d", 0, [], [], "Failed to apply initial proof method"), names={0: ["d"]})
    (got,) = fill_lemmas.verdicts([cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 14)], recs) or []
    assert (got["cause"], got["error"]) == ("failed_proof", "Failed to apply initial proof method")
    said = _advice([got])
    assert "Fix that proof" in said


def test_a_statement_is_called_by_the_names_isabelles_grammar_reads() -> None:
    """`lemma foo: shows a: … and b: …`: the names in Isabelle's order, not the facts' sorted."""
    report = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 40)]
    recs = _recs(Fact("a", 0, [], [], None), Fact("b", 0, [], [], None), Fact("foo", 0, [], [], None),
                 names={0: ["foo", "a", "b"]})
    (got,) = fill_lemmas.verdicts(report, recs) or []
    assert (got["name"], got["verdict"]) == ("foo, a, b", "proved")


def test_a_fact_with_no_binding_place_is_never_placed_by_matching_the_text() -> None:
    """RMV8-1: the stand-in that placed a fact on a statement by its name in the text is gone; a
    fact is placed only by the report index of the command that bound it (Isabelle's record)."""
    import inspect  # pylint: disable=import-outside-toplevel
    assert not hasattr(fill_lemmas, "_placed") and not hasattr(fill_lemmas, "_source")
    assert list(inspect.signature(fill_lemmas.verdicts).parameters) == ["commands", "records"]
    report = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 14)]
    (got,) = fill_lemmas.verdicts(report, _recs(Fact("a", None, ["skip_proof"], [], None), names={0: ["a"]})) or []
    assert got["verdict"] == "cannot_be_read" and got["rests_on"] == []


def test_the_record_carries_each_statements_names() -> None:
    class _S:
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def fact_records(self, _budget: float) -> Any:
            return {"ok": True, "complete": True,
                    "facts": [{"fact": "Scratch.a", "name": "a", "index": 0, "oracles": [], "rests_on": [],
                               "error": None}],
                    "statements": [{"index": 0, "line": 1, "kind": GOAL, "names": ["a"]},
                                   {"index": 2, "line": 2, "kind": GOAL, "names": []}]}
    recs = fill_lemmas.lemma_records(_S())
    assert recs == Records([Fact("a", 0, [], [], None)], True, None, {0: ["a"], 2: []})


def test_one_goal_kind_isabelles_goal_statement_kind() -> None:
    """RMV8-2: Scala lists the statements by Isabelle's goal-statement kind (Keyword.THY_GOAL_STMT),
    the kind the Python verdicts read from the report; no field nobody reads."""
    scala = (ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala").read_text(encoding="utf-8")
    json_ = scala[scala.index("def fact_records_json("):scala.index("def fill_check_budget_ms(")]
    assert "Keyword.THY_GOAL_STMT" in json_ and "theory_goal_kinds" not in json_
    assert fill_lemmas.GOAL_KIND == "thy_goal_stmt"
    for gone in ('"command" ->',):
        assert gone not in json_


# ---- item 10, ROW8-4: the two row reasons read once ----------------------------------------------


def test_a_row_that_could_not_be_read_says_could_not_be_read_once() -> None:
    v = fill_checks.step_verdict({"checked": False, "skip_proof": False, "oracles": [], "rests_on": [],
                                  "error": "could not be read: Failed to finish proof"})
    assert v.why == "could not be read: Failed to finish proof"
    other = fill_checks.step_verdict({"checked": False, "error": "the check timed out"})
    assert other.why == "could not be checked for sorry (the check timed out)"


def test_one_sorry_oracle_name() -> None:
    from server.app.strict import strict_steps  # pylint: disable=import-outside-toplevel
    assert fill_checks.SORRY_ORACLE is strict_steps.SORRY_ORACLE


# ---- item 10, END8-4: a close's own answer says the closed session's document holds no patched_text --


def test_a_closes_answer_says_its_document_holds_no_patched_text() -> None:
    from server.app.api.v1.routes import sessions  # pylint: disable=import-outside-toplevel
    told = {"fill_job": {"status": "done", "final_check": {"status": "confirmed", "document_holds_patched_text": True,
                                                           "note": "the session's document holds patched_text"}},
            "note": sessions.FILL_CANCELLED_NOTE}
    out = sessions.closed_answer(told)
    fc = out["fill_job"]["final_check"]
    assert fc["document_holds_patched_text"] is False and "closed" in fc["note"]
    assert sessions.closed_answer({}) == {}


# ---- item 10, LEMMA8-9: the test gaps (mutants L9, F1, F9, C2 lived) -----------------------------

from tests.test_round2_fixes6_a2 import FINAL, TWO, TWO_CMDS  # noqa: E402
from tests.test_round2_fixes6_a3 import hammer  # noqa: E402


def test_l9_a_reply_that_is_not_complete_is_read_as_not_complete() -> None:
    class _S:
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def fact_records(self, _budget: float) -> Any:
            return {"ok": True, "complete": False, "facts": [], "statements": []}
    assert fill_lemmas.lemma_records(_S()).complete is False


def test_f1_a_proof_that_lands_during_the_final_load_keeps_the_lemmas_null() -> None:
    """The final load read the text before a late result changed patched_text: its record is not
    the record of patched_text, so no lemma verdict is given from it."""
    box: dict = {}

    class _Late(Sess):  # type: ignore[misc,valid-type]
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            out = super().load_document(text, *a, **k)
            box["job"].results[1].replacement = "by auto"  # a late result lands meanwhile
            return out

        def fact_records(self, budget_s: float) -> Any:
            return {"ok": True, "complete": True, "facts": [
                {"fact": "T.a", "name": "a", "index": 0, "oracles": [], "rests_on": [], "error": None}],
                "statements": [{"index": 0, "names": ["a"]}, {"index": 2, "names": ["b"]}]}

    sess = _Late({(0, "by simp"): clean()}, [FINAL], hammer=hammer({0: "by simp"}))

    async def go() -> Any:
        job = tir._start(tir._FMgr(), sess, TWO, TWO_CMDS)  # pylint: disable=protected-access
        box["job"] = job
        while job.status not in ("done", "cancelled", "error"):
            await __import__("asyncio").sleep(0.02)
        return job

    job = __import__("asyncio").run(go())
    assert sess.loads and job.to_dict()["lemmas"] is None


def test_f9_a_kept_proof_the_report_does_not_cover_is_kept_not_confirmed() -> None:
    final = {"success": True, "commands": [rcmd(0, "lemma", 1), rcmd(2, "lemma", 2), rcmd(3, "sorry", 2, 14)]}
    sess = Sess({(0, "by simp"): clean()}, [final], hammer=hammer({0: "by simp"}))
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "holds no command" in fc["reason"], fc
    (a, _b) = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is None and "by simp" in body["patched_text"]


def test_c2_an_answer_that_says_not_checked_is_no_verdict() -> None:
    v = fill_checks.step_verdict({"checked": False, "skip_proof": False, "oracles": [], "rests_on": []})
    assert not v.proved and v.outcome == "error"
