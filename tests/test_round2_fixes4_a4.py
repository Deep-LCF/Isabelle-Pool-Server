"""Decision 4 for every rule that rests on sorry, in Isar and apply style (fourth fix round A4;
SORRY5-2, SORRY5-3, SORRY S2; owner, 2026-11-23, Q2 (a)).

What REPL.ML answers is in the offline record (``tests/fixtures/fill_check_walk.txt``; Isabelle2026
on the HOL heap, ``tests/ml_harness/``). The walk now
- climbs past a raw ``{ … }`` block (it is closed first, ``Proof.end_block``): a ``consider …
  sorry`` case fact used inside one is refused (SORRY5-2 (1));
- reads a case stated with ``∀``/``⟶`` rulified (``Object_Logic.rulify_term``): the hypothesis of
  a sorry rule ``ALL n. P n --> P (Suc n)``, assumed below ``intro allI impI``, is refused
  (SORRY5-2 (2));
- reads a ``subgoal premises p`` after ``apply (induct/cases rule: r)`` as a case premise of the
  main goal (SORRY5-2 (3));
- counts an assumption only when it EQUALS a case premise as instantiated in the enclosing goal
  (up to the case's parameters): an ``obtain``ed fact of the case block is no case premise
  (SORRY5-3; the rule's variables used to match any term).
"""
from __future__ import annotations

from tests import test_isolation_round as tir
from tests.test_fill_check_walk import _record
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_round2_fixes3_a3 import CONSIDER, CONSIDER_CMDS
from tests.test_round2_fixes4_a3 import answer_of

C = tir._cmd  # pylint: disable=protected-access

RAW = "raw block: consider sorry, case a, using a"
ALL_ISAR = "a sorry induction rule with ALL and -->, the step uses its hypothesis"
ALL_APPLY = "apply induct rule with ALL and -->: a sorry rule, subgoal premises"
APPLY_INDUCT = "apply induct rule: a sorry rule, subgoal premises"
APPLY_CASES = "apply cases rule: a sorry rule, subgoal premises"
OBTAINED = "a sorry induction rule, an obtained fact of the case is no case premise"


def test_sorry5_2_the_three_shapes_are_refused() -> None:
    rec = _record()
    # (1) a raw block: the climb goes on past it, to the goal the consider's rule entered
    assert rec[RAW] == "proves_local=h\tline:13 | sorry_hyp=a\tline:10\t?\t? | prior=an unnamed sorry"
    assert rec[f"tip {RAW}"] == "ips_hyp:a\tline:10"
    # (2) a rule stated with ALL and -->, in Isar and apply style
    assert rec[ALL_ISAR] == "sorry_hyp=ih\tline:14\tScratch.my_ind2\tmy_ind2 | prior=my_ind2"
    assert rec[ALL_APPLY] == "sorry_hyp=p\tline:10\tScratch.my_ind2\tmy_ind2 | prior=my_ind2"
    # (3) apply style: subgoal premises after induct rule: / cases rule:
    assert rec[APPLY_INDUCT] == "sorry_hyp=p\tline:9\tScratch.my_ind\tmy_ind | prior=my_ind"
    assert rec[APPLY_CASES] == "sorry_hyp=p\tline:8\tScratch.my_cases\tmy_cases | prior=my_cases"


def test_a4_controls_and_the_earlier_shapes_keep_their_answers() -> None:
    rec = _record()
    assert rec["raw block: consider proved, case a, using a"] == "proves_local=h\tline:13 | check=ok"
    assert rec["apply induct, a clean rule, subgoal premises"] == "check=ok"
    assert rec["proof (rule r), a sorry rule, fix and assume"] == \
        "sorry_hyp=ih\tline:11\tScratch.my_ind\tmy_ind | prior=my_ind"
    assert rec["a sorry induction rule, a have inside the case uses its hypothesis"] == \
        "proves_local=h\tline:11 | sorry_hyp=2\tline:10\tScratch.my_ind\tmy_ind | prior=my_ind"
    assert rec["consider sorry, case a, using a"] == "sorry_hyp=a\tline:10\t?\t? | prior=an unnamed sorry"
    assert rec["a sorry induction rule, the step uses its hypothesis"] == (
        "sorry_hyp=2\tline:10\tScratch.my_ind\tmy_ind | prior=my_ind")
    assert rec["induct, a sorry base case, the step uses its hypothesis"] == "check=ok | prior=an unnamed sorry"
    # f.induct after `termination sorry` (owner Q2 (a) names it)
    assert rec["f.induct after termination sorry, the step uses its hypothesis"] == (
        "sorry_hyp=2\tline:12\tScratch.g.induct\tg.induct | prior=g.induct")


def test_sorry5_3_an_obtained_fact_of_a_sorry_rule_s_case_is_no_case_premise() -> None:
    """Under a sorry induction rule, the clean proof uses a fact the case block obtained: it is
    no case premise (the rule's ``?P n`` used to match it), so the proof is clean; the lemma
    still rests on the rule."""
    assert _record()[OBTAINED] == "check=ok | prior=my_ind"


# --- the fill job, on REPL.ML's recorded answers --------------------------------------------------

def test_sorry5_2_a_case_fact_used_inside_a_raw_block_is_not_proved_by_the_fill_job() -> None:
    """The consider stays sorry; t2's proof uses the case fact inside a raw block. REPL.ML's
    answer (the record) names the case fact: the row is refused, as the same use without the
    block is (``test_round2_fixes3_a3``). Before, the answer was ``check=ok``: proved."""
    raw = answer_of(_record()[RAW])
    sess = _CheckSess({(8, "using a by simp"): raw}, final={(8, "using a by simp"): raw},
                      probes={2: tir.ATOM, 8: dict(tir.ATOM, try0="using a by simp"), 12: tir.ATOM},
                      hammer=_hammer({}), reload_report={"success": True, "commands": CONSIDER_CMDS})
    body = _run_job(sess, CONSIDER, CONSIDER_CMDS, try0_s=1).to_dict()
    t1, t2, _t3 = body["results"]
    assert t1["outcome"] != "proved"
    assert t2["outcome"] == "rests_on_sorry" and t2["method"] is None and "a" in t2["rests_on"], t2
    assert "case a\n    show ?thesis sorry" in body["patched_text"]


def test_sorry5_3_a_proof_from_an_obtained_fact_under_a_sorry_rule_is_proved_by_the_fill_job() -> None:
    """The row's proof uses only a fact the case block obtained: REPL.ML's answer (the record)
    is clean, so the row is proved; its lemma still rests on the rule. Before, the rule's
    wildcard matched the obtained fact and the row was refused."""
    text = ('lemma ih: "(m::nat) + 0 = m"\nproof (induct m rule: my_ind)\n  case 1 show ?case by simp\n'
            'next\n  case (2 n)\n  obtain k :: nat where hk: "k = 0" by blast\n  show ?case sorry\nqed\n')
    cmds = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "case", 3, 3), C(3, "show", 3, 10), C(4, "by", 3, 20),
            C(5, "next", 4), C(6, "case", 5, 3), C(7, "obtain", 6, 3), C(8, "by", 6, 43),
            C(9, "show", 7, 3), C(10, "sorry", 7, 14), C(11, "qed", 8)]
    patched = {"success": True, "commands": cmds[:10] + [C(10, "using", 7, 14), C(11, "by", 7, 23),
                                                         C(12, "qed", 8)]}
    obtained = answer_of(_record()[OBTAINED])
    sess = _CheckSess({(9, "using hk by simp"): obtained}, final={(9, "using hk by simp"): obtained},
                      probes={9: dict(tir.ATOM, try0="using hk by simp")},
                      hammer=_hammer({}), reload_report=patched)
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    row = body["results"][0]
    assert row["outcome"] == "proved" and row["method"] == "using hk by simp", row
    assert row["rests_on"] == [] and row["lemma_rests_on"] == ["my_ind"], row
    assert "show ?case using hk by simp" in body["patched_text"]
