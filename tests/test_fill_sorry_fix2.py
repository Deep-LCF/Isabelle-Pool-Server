"""No fill proof from a ``sorry``: the second fix round, Part A (re-audit SORRY3-1 … SORRY3-8;
owner, 2026-11-23: Q1 = (a), Q2 (i), (ii) = (a), Q3).

The reviewer's scratch tests (``r3audit_SORRY/snap/tests/test_r3audit_sorry.py``), copied here and
inverted: each asserted what the job did wrong at ``22733a5``. The fakes answer each check as
REPL.ML's walk does now (``tests/fixtures/fill_check_walk.txt`` records the walk's answers).
"""
from __future__ import annotations

from typing import Any, Dict, List, Sequence

from server.app.services import fill_checks
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job

UNNAMED = fill_checks.UNNAMED
C = tir._cmd  # pylint: disable=protected-access


def _f(name: str) -> Dict[str, str]:
    return {"name": f"Scratch.{name}", "short": name}


def _ans(proves: Sequence[str] = (), rests: Sequence[str] = (), proves_local: Sequence[Dict[str, str]] = (),
         sorry_local: Sequence[Dict[str, str]] = (), unnamed: bool = False,
         hyps: Sequence[Dict[str, Any]] = (), prior: Sequence[str] = ()) -> Dict[str, Any]:
    return {"checked": True, "sorry": [_f(n) for n in rests], "sorry_local": list(sorry_local),
            "sorry_unnamed": unnamed, "sorry_hyp": list(hyps), "prior": list(prior),
            "proves": [_f(n) for n in proves], "proves_local": list(proves_local)}


NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}

# --- A1, SORRY3-2: a fact obtained by `obtain … sorry` -------------------------------------------

OBTAIN = ('lemma e: "EX n. n < (0::nat)"\nproof -\n  obtain k :: nat where hk: "k < 0" sorry\n'
          '  show ?thesis using hk sorry\nqed\n')
OBTAIN_CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "obtain", 3, 3), C(3, "sorry", 3, 39),
               C(4, "show", 4, 3), C(5, "sorry", 4, 26), C(6, "qed", 5)]
HK = {"name": "hk", "key": "cmd:2;offset:24;end_offset:26"}


def test_sorry3_2_a_proof_from_an_obtained_fact_is_not_proved_while_the_obtain_stays_sorry() -> None:
    """obtain k where hk: "k < (0::nat)" sorry (t1, false); show ?thesis using hk sorry (t2).
    The obtain's rule enters only when a result is exported (Isabelle2026 obtain.ML:42-71): the
    check now finds the assumption hk the proof uses and its block's sorry (``sorry_hyp``)."""
    sess = _CheckSess({(4, "by blast"): _ans(hyps=[dict(HK, rests=["?", "?"])], prior=["an unnamed sorry"])},
                      probes={2: tir.ATOM, 4: dict(tir.ATOM, try0="by blast")}, hammer=_hammer({}))
    body = _run_job(sess, OBTAIN, OBTAIN_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] != "proved"
    assert t2["outcome"] != "proved" and t2["method"] is None
    assert "hk" in t2["rests_on"] and "hk" in t2["reason"]
    assert 'hk: "k < 0" sorry' in body["patched_text"] and "show ?thesis using hk sorry" in body["patched_text"]


def test_a1_the_obtain_s_target_proved_credits_the_proof_that_uses_its_fact() -> None:
    """i = (a): the obtain's own sorry (t1) is the target whose statement binds hk; once the job
    proved it, the proof that uses hk rests on the job's own proof."""
    sess = _CheckSess({(2, "by simp"): _ans(proves_local=[HK]),
                       (4, "by blast"): _ans(hyps=[dict(HK, rests=["?", "?"])])},
                      probes={2: dict(tir.ATOM, try0="by simp"), 4: dict(tir.ATOM, try0="by blast")},
                      hammer=_hammer({}))
    body = _run_job(sess, OBTAIN, OBTAIN_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] == "proved"
    assert t2["outcome"] == "proved" and t2["depends_on"] == [t1["index"]]


def test_a1_an_instance_sorry_named_by_its_arity_blocks_the_proof() -> None:
    """SORRY3-4: the closed theorem's sort constraints are solved, so the arity of an
    ``instance … sorry`` is named (the walk's record: Scratch.arity_ab_semigroup_add_foo)."""
    text = ('instance foo :: ab_semigroup_add sorry\nlemma ti: "(x::foo) + y = y + x" sorry\n')
    cmds = [C(0, "instance", 1), C(1, "sorry", 1, 33), C(2, "lemma", 2), C(3, "sorry", 2, 34)]
    sess = _CheckSess({(2, "by simp"): _ans(proves=["ti"], rests=["arity_ab_semigroup_add_foo"])},
                      probes={0: tir.ATOM, 2: dict(tir.ATOM, try0="by simp")}, hammer=_hammer({}))
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    ti = body["results"][1]
    assert ti["outcome"] != "proved" and "arity_ab_semigroup_add_foo" in ti["rests_on"]
    assert 'lemma ti: "(x::foo) + y = y + x" sorry' in body["patched_text"]


def _rows(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list(body["results"])
