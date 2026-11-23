"""What the lemma still rests on is read in ``patched_text`` (third fix round A3; SORRY4-3; owner,
2026-11-23, decision 4).

The reviewer's scratch tests (``r4audit_SORRY/snap/tests/test_r4audit_sorry.py``
``test_sorry4_3…``; ``test_sorry4_3b…`` is in ``tests/test_fill_check_walk.py``, on the recorded
walk), copied here and inverted. The final check re-reads ``prior`` for every kept row (mutant A3g:
no re-read), and a ``consider … sorry`` case fact is refused as an ``obtain … sorry`` fact is.
"""
from __future__ import annotations

from typing import Any, Dict

from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_fill_sorry_fix2 import _ans

C = tir._cmd  # pylint: disable=protected-access

A3TEXT = 'lemma a3: "(1::nat) = 1 & True"\n  apply (rule conjI)\n  subgoal sorry\n  sorry\n'
A3CMDS = [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3), C(3, "sorry", 3, 11), C(4, "sorry", 4, 3)]
A3PATCHED = {"success": True, "commands": [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3),
                                          C(3, "by", 3, 11), C(4, "by", 4, 3)]}


def _a3(final: Dict[Any, Dict[str, Any]]) -> Any:
    sess = _CheckSess({(2, "by simp"): _ans(), (3, "by simp"): _ans(proves=["a3"], prior=["an unnamed sorry"])},
                      final=final,
                      probes={2: dict(tir.ATOM, try0="by simp"), 3: dict(tir.ATOM, try0="by simp")},
                      hammer=_hammer({}), reload_report=A3PATCHED)
    return _run_job(sess, A3TEXT, A3CMDS, try0_s=1).to_dict(), sess


def test_sorry4_3_lemma_rests_on_is_read_again_in_patched_text() -> None:
    """t1 (``subgoal sorry``) and t2 (the last sorry) are both proved. t2's first check ran in the
    submitted text, where its host goal rested on t1's sorry; the final check reads t2 again in
    patched_text (its host there: the ``by`` that closed t1), where nothing is left: t2's lemma no
    longer rests on a sorry (kills A3g)."""
    body, sess = _a3({(3, "by simp"): _ans(proves=["a3"])})
    t1, t2 = body["results"]
    assert t1["outcome"] == t2["outcome"] == "proved" and "sorry" not in body["patched_text"]
    assert body["final_check"]["status"] == "confirmed"
    assert t2["lemma_rests_on"] == [] and "still rests on" not in str(t2["reason"])
    assert t1["confirmed"] is True and t2["confirmed"] is True
    assert (3, "by simp", True) in [c for c in sess.checks if sess.pass2]  # read in the final load


def test_a3_a_clean_row_whose_final_check_finds_a_sorry_is_dropped() -> None:
    """Integrity first: a row clean in its own text that the final check now finds resting on a
    sorry is dropped, as a dependent row is."""
    body, _sess = _a3({(3, "by simp"): _ans(proves=["a3"], rests=["x"])})
    t2 = body["results"][1]
    assert t2["outcome"] == "rests_on_sorry" and t2["method"] is None and t2["confirmed"] is False
    assert "x" in t2["rests_on"] and "by simp" not in body["patched_text"].split("\n")[3]


def test_a3_a_clean_row_whose_final_check_cannot_run_stays_proved_not_confirmed() -> None:
    body, _sess = _a3({(3, "by simp"): {"checked": False, "error": "Timeout after 10.0s"}})
    t1, t2 = body["results"]
    assert t2["outcome"] == "proved" and t2["confirmed"] is False
    assert t2["lemma_rests_on"] == ["an unnamed sorry"]  # not read again: the first pass's
    assert t1["confirmed"] is True


# --- decision 4: a consider … sorry case fact -------------------------------------------------------

CONSIDER = ('lemma q: "(1::nat) = 2"\nproof -\n  consider (a) "(1::nat) = 2" | (b) "False" sorry\n'
            '  then show ?thesis\n  proof cases\n    case a\n    show ?thesis sorry\n  next\n'
            '    case b\n    show ?thesis sorry\n  qed\nqed\n')
CONSIDER_CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "consider", 3, 3), C(3, "sorry", 3, 45),
                 C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "proof", 5, 3), C(7, "case", 6, 5),
                 C(8, "show", 7, 5), C(9, "sorry", 7, 18), C(10, "next", 8, 3), C(11, "case", 9, 5),
                 C(12, "show", 10, 5), C(13, "sorry", 10, 18), C(14, "qed", 11, 3), C(15, "qed", 12)]
#: REPL.ML's answer (the record: "consider sorry, case a, using a")
CASE_A = {"name": "a", "key": "line:10", "rests": ["?", "?"]}


def test_decision4_a_consider_case_fact_is_not_proved_while_the_consider_stays_sorry() -> None:
    """Nothing proves the consider (t1); t2's proof uses the case fact a: refused, as an obtain's
    fact is; it is a candidate, and the final check finds a still resting on the consider's sorry."""
    hyp = _ans(hyps=[CASE_A], prior=["an unnamed sorry"])
    sess = _CheckSess({(8, "using a by simp"): hyp}, final={(8, "using a by simp"): hyp},
                      probes={2: tir.ATOM, 8: dict(tir.ATOM, try0="using a by simp"), 12: tir.ATOM},
                      hammer=_hammer({}), reload_report={"success": True, "commands": CONSIDER_CMDS})
    body = _run_job(sess, CONSIDER, CONSIDER_CMDS, try0_s=1).to_dict()
    t1, t2, _t3 = body["results"]
    assert t1["outcome"] != "proved"
    assert t2["outcome"] == "rests_on_sorry" and t2["method"] is None and "a" in t2["rests_on"]
    assert "case a\n    show ?thesis sorry" in body["patched_text"]


def test_decision4_a_consider_case_fact_counts_once_the_job_proved_the_consider() -> None:
    """The job proves the consider (t1): in patched_text the case fact rests on no sorry, so the
    final check confirms t2."""
    hyp = _ans(hyps=[CASE_A], prior=["an unnamed sorry"])
    patched = {"success": True, "commands": [
        C(0, "lemma", 1), C(1, "proof", 2), C(2, "consider", 3, 3), C(3, "by", 3, 45),
        C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "proof", 5, 3), C(7, "case", 6, 5),
        C(8, "show", 7, 5), C(9, "using", 7, 18), C(10, "by", 7, 26), C(11, "next", 8, 3),
        C(12, "case", 9, 5), C(13, "show", 10, 5), C(14, "sorry", 10, 18), C(15, "qed", 11, 3),
        C(16, "qed", 12)]}
    sess = _CheckSess({(2, "by blast"): _ans(), (8, "using a by simp"): hyp},
                      final={(8, "using a by simp"): _ans()},
                      probes={2: dict(tir.ATOM, try0="by blast"), 8: dict(tir.ATOM, try0="using a by simp"),
                              12: tir.ATOM},
                      hammer=_hammer({}), reload_report=patched)
    body = _run_job(sess, CONSIDER, CONSIDER_CMDS, try0_s=1).to_dict()
    t1, t2, _t3 = body["results"]
    assert t1["outcome"] == "proved" and t2["outcome"] == "proved" and t2["confirmed"] is True
    assert "show ?thesis using a by simp" in body["patched_text"] and "False\" by blast" in body["patched_text"]
