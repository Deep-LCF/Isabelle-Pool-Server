"""The seventh round (round 2): the replacement round's re-audit findings, fixed test first
(`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`)."""
from __future__ import annotations

import re
from typing import Any
from pathlib import Path

from server.app.services import fill_lemmas
from server.app.services.fill_lemmas import Fact
from tests.test_round2_fixes6_a2 import GOAL, by_name, cmd, facts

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
    got = by_name(fill_lemmas.verdicts(PROOF_SYMBOL, facts(Fact("p", 0, [], [], None))))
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

from server.app.services import fill_checks  # noqa: E402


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
                                       facts(Fact("p", 0, ["Code_Evaluation.holds_by_evaluation"], [], None))))
    assert got["p"]["verdict"] == fill_lemmas.PROVED
    assert got["p"]["oracles"] == ["Code_Evaluation.holds_by_evaluation"]
    assert got["p"]["error"] is None


# ---- item 5, LEMMA8-6: a late result changes the lemmas only when it changed patched_text ------------

from types import SimpleNamespace  # noqa: E402

from server.app.services import fill_final  # noqa: E402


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
