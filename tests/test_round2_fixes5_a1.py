"""Fifth fix round A1 (SORRY6-1, SORRY6-2; owner, 2026-11-24, Q1 (b): keep as Isabelle shows it).

SORRY6-1 is a known limit, not a fix: Isabelle2026 reads what a theorem rests on only as a whole
(``Thm.proof_body_of`` and ``Thm.thm_deps`` consolidate the whole derivation and raise when any node
failed: thm.ML:829-837, 1186-1191; proofterm.ML:274-283, 1998-2000), so a goal or block level that
holds a proof that failed reads as "a proof that failed", and a sorry there is not seen until the
failed proof is fixed. The reviewer's harness cases (a)-(d) are recorded in the forked mode (a
session's document) with their controls, and asserted here: they document the accepted behaviour.
The reviewer's scratch tests ``test_sorry6_1_…`` (fakes by reading) now read REPL.ML's own recorded
answers; ``test_sorry6_2_…`` are inverted for the files of this item (REPL.ML, client/execution.py).
"""
from __future__ import annotations

import inspect
from pathlib import Path

from client.execution import ExecutionMixin
from tests import test_isolation_round as tir
from tests.test_fill_check_walk import _record
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_round2_fixes4_a3 import answer_of

ROOT = Path(__file__).resolve().parents[1]
C = tir._cmd  # pylint: disable=protected-access

A = "SORRY6-1 forked: a failed case 1, a sorry rule, the step uses its hypothesis"
A_CONTROL = "SORRY6-1 control forked: case 1 proved, a sorry rule, the step uses its hypothesis"
B = "SORRY6-1 forked: consider sorry, a failed case a, case b uses b"
B_CONTROL = "SORRY6-1 control forked: consider sorry, case a proved, case b uses b"
C_CASE = "SORRY6-1 forked: a failed obtain and an obtain sorry at one level"
D = "SORRY6-1 forked: a sorry case a, a failed case b, case c clean"
FAILED = "check=ok | prior=a proof that failed"


def test_sorry6_1_the_record_reads_a_level_with_a_failed_proof_as_a_whole() -> None:
    """(a)-(d), forked: the sorry rule's premise, the consider's case fact and the obtain's fact
    are not seen beside a failed proof, and ``prior`` names only the failure (also (d), which
    holds a sorry case too). The interactive check offers (a) and (b)."""
    rec = _record()
    for label in (A, B, C_CASE, D):
        assert rec[label] == FAILED, (label, rec[label])
    assert rec[f"tip {A}"] == ""
    assert rec[f"checked {A}"] == "clean=\tusing 2 by simp"
    assert rec[f"checked {B}"] == "clean=\tusing b by simp"


def test_sorry6_1_the_controls_without_the_failure_are_refused() -> None:
    """The same texts with the earlier case proved: the premise rests on the rule (decision 4),
    so the limit is the failure's, not the rule's."""
    rec = _record()
    assert rec[A_CONTROL] == "sorry_hyp=2\tline:10\tScratch.my_ind\tmy_ind | prior=my_ind", rec[A_CONTROL]
    assert rec[f"checked {A_CONTROL}"] == "rests_on_sorry=assumption 2\tusing 2 by simp"
    assert rec[B_CONTROL].startswith("sorry_hyp=b\tline:12\t?\t?"), rec[B_CONTROL]


# --- the reviewer's scratch tests (r6audit_SORRY), on REPL.ML's own recorded answers ------------

TEXT = ('lemma my_ind: "P (0::nat) ==> (!!n. P n ==> P (Suc (Suc n))) ==> P m" sorry\n'
        'lemma l: "(m::nat) + 0 = m"\nproof (induct m rule: my_ind)\n'
        '  case 1 show ?case by (rule conjI)\nnext\n  case (2 n) show ?case sorry\nqed\n')
CMDS = [C(0, "lemma", 1), C(1, "sorry", 1, 72), C(2, "lemma", 2), C(3, "proof", 3),
        C(4, "case", 4, 3), C(5, "show", 4, 10), C(6, "by", 4, 20), C(7, "next", 5),
        C(8, "case", 6, 3), C(9, "show", 6, 14), C(10, "sorry", 6, 25), C(11, "qed", 7)]
PATCHED = {"success": True, "commands": CMDS[:10] + [C(10, "using", 6, 25), C(11, "by", 6, 33),
                                                     C(12, "qed", 7)]}


def test_sorry6_1_a_case_premise_of_a_sorry_rule_reads_proved_beside_a_failed_sibling() -> None:
    """Accepted (owner Q1 (b)): the row is proved and confirmed, ``lemma_rests_on`` says only "a
    proof that failed"; the rule (my_ind) is not named until case 1 is fixed."""
    ans = answer_of(_record()[A])
    sess = _CheckSess({(9, "using 2 by simp"): ans}, final={(9, "using 2 by simp"): ans},
                      probes={1: tir.ATOM, 9: dict(tir.ATOM, try0="using 2 by simp")},
                      hammer=_hammer({}), reload_report=PATCHED)
    body = _run_job(sess, TEXT, CMDS, try0_s=1).to_dict()
    rule, row = body["results"]
    assert rule["outcome"] != "proved"  # my_ind stays sorry
    assert row["outcome"] == "proved" and row["method"] == "using 2 by simp", row
    assert row["confirmed"] is True and body["final_check"]["status"] == "confirmed", body["final_check"]
    assert row["rests_on"] == [] and row["lemma_rests_on"] == ["a proof that failed"], row


OBTAIN_TEXT = ('lemma e: "EX n. n < (0::nat)"\nproof -\n'
               '  obtain j :: nat where hj: "j = j" by (rule conjI)\n'
               '  obtain k :: nat where hk: "k < 0" sorry\n  show ?thesis using hk sorry\nqed\n')
OBTAIN_CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "obtain", 3, 3), C(3, "by", 3, 39),
               C(4, "obtain", 4, 3), C(5, "sorry", 4, 39), C(6, "show", 5, 3), C(7, "using", 5, 16),
               C(8, "sorry", 5, 25), C(9, "qed", 6)]
OBTAIN_PATCHED = {"success": True, "commands": OBTAIN_CMDS[:8] + [C(8, "by", 5, 25), C(9, "qed", 6)]}


def test_sorry6_1b_an_obtain_sorry_fact_reads_proved_beside_a_failed_obtain() -> None:
    """Accepted (owner Q1 (b)): the level holds a failed obtain, so it reads as a whole."""
    ans = answer_of(_record()[C_CASE])
    sess = _CheckSess({(7, "by blast"): ans}, final={(7, "by blast"): ans},
                      probes={5: tir.ATOM, 7: dict(tir.ATOM, try0="by blast")},
                      hammer=_hammer({}), reload_report=OBTAIN_PATCHED)
    body = _run_job(sess, OBTAIN_TEXT, OBTAIN_CMDS, try0_s=1).to_dict()
    obtain_k, row = body["results"]
    assert obtain_k["outcome"] != "proved"  # `k < 0` stays sorry
    assert row["outcome"] == "proved" and row["confirmed"] is True, row
    assert row["rests_on"] == [] and row["lemma_rests_on"] == ["a proof that failed"], row


# --- SORRY6-2: the statements, inverted (REPL.ML, client/execution.py) ---------------------------

ML = ROOT / "server/repl/src/ml/REPL.ML"


def _limits() -> str:
    ml = ML.read_text(encoding="utf-8")
    start = ml.index("Known limits: the ONE list")
    return " ".join(ml[start:ml.index("The proof's commands run as Isar transitions", start)].split())


def test_sorry6_2_repl_ml_no_longer_claims_a_per_node_reading() -> None:
    ml = ML.read_text(encoding="utf-8")
    assert "without joining a forked proof (thm.ML:1190-1195)" not in ml
    assert "(an error only when the proof\n     itself uses a fact whose proof failed)" not in ml
    assert "never makes the check fail" not in ml
    assert "src/Tools/induct.ML rulifies only its own connectives" not in ml
    flat = " ".join(ml.split())
    assert "thm.ML:829-837, 1186-1191" in flat and "proofterm.ML:274-283, 1998-2000" in flat


def test_sorry6_2_repl_ml_holds_the_one_known_limits_list() -> None:
    """EVAL6-4: one list. It names SORRY6-1 (and how the sorry surfaces once fixed), the failed
    obtain (C8), the earlier sibling's sorry only without a failure, the obtain chain (SORRY6-4),
    the chance-equal case premise, the forked blanket assumptions (RV6-1) and the schematic goal."""
    limits = _limits()
    for words in ("(1) A goal or block level that holds a proof that failed",
                  'lemma_rests_on: ["a proof that failed"]', "Once the failed proof is fixed",
                  "`used_sorry` and `oracles`", "A fact of an `obtain` whose own proof failed",
                  "only when no proof in that goal failed", "(6) A fact that an `obtain` or a `consider` derives",
                  "(9) An assumption EQUAL to a case premise", "(10) In a session's document a local `by`",
                  "(11) A host goal with schematic variables"):
        assert words in limits, words


def test_sorry6_2_the_client_points_to_the_one_list_and_drops_the_unconditional_sibling_claim() -> None:
    doc = inspect.getdoc(ExecutionMixin.fill_sorries) or ""
    flat = " ".join(doc.split())
    assert "an earlier sibling's ``sorry``;" not in flat  # it holds only when no proof there failed
    assert "an earlier sibling's ``sorry`` when no proof in that goal failed" in flat
    assert "Known limits, not seen" not in flat  # no second list
    assert "server/repl/src/ml/REPL.ML" in flat and "Known limits" in flat
