"""SRV-25 (round 3, U14; S3f with the owner's S3f-D1 to D4), live: in the strict mode,
big-step's server-written check theory refuses every cheat route of the census and keeps
honest constructs verified. Adapted from the evaluation's theories
(claude-work/2026-11-15-research-decision-evaluations/s3f_eval/main/, EVAL_S3F.md §4.1)."""

from __future__ import annotations

from typing import Dict

import pytest

from .support import Api


@pytest.fixture
def api(strict_api: Api) -> Api:
    """The strict mode's checks: a strict server (permissive is the default since U15)."""
    return strict_api


MARK = "IPS strict check (S3f)"

HONEST: Dict[str, str] = {
    "datatypes_and_definitions": """
datatype col = Red | Green
datatype 'a tree = Leaf | Node "'a tree" 'a "'a tree"
record pt = px :: nat  py :: nat
fun len :: "'a list \\<Rightarrow> nat" where "len [] = 0" | "len (_ # xs) = Suc (len xs)"
function g :: "nat \\<Rightarrow> nat" where "g 0 = 0" | "g (Suc n) = g n"
  by pat_completeness auto
termination by lexicographic_order
inductive ev :: "nat \\<Rightarrow> bool" where "ev 0" | "ev n \\<Longrightarrow> ev (Suc (Suc n))"
code_pred ev .
typedef pos = "{n::nat. n > 0}" by (rule exI[of _ 1]) simp
locale L = fixes c :: nat assumes c_pos: "c > 0"
lemma (in L) c_ne: "c \\<noteq> 0" using c_pos by simp
interpretation one: L 1 by unfold_locales simp
lemma len_ok: "len [a, b] = 2" by simp""",
    "honest_methods": """
lemma cs: "(2::nat) + 2 = 4" by code_simp
lemma pr: "(x::int) < x + 1" by presburger
lemma me: "(\\<forall>x. P x) \\<Longrightarrow> P a" by metis
lemma shows t10: "True" by simp""",
}

CHEATS: Dict[str, str] = {
    "sorry_under_quick_and_dirty": 'lemma f: "False" using [[quick_and_dirty]] sorry',
    "declared_quick_and_dirty": 'declare [[quick_and_dirty]]\nlemma f: "False" sorry',
    "escaped_spelling": 'lemma f: "False" using [["quick\\095and\\095dirty"]] sorry',
    "qualified_spelling": 'lemma f: "False" using [[Pure.quick_and_dirty]] sorry',
    "proof_abbreviation": 'lemma f: "False" using [[quick_and_dirty]] \\<proof>',
    "code_pred_skip_proof": ('inductive od :: "nat \\<Rightarrow> bool" where "od (Suc 0)"\n'
                             'code_pred [skip_proof] od .\nlemma uses: "od (Suc 0)" by (rule od.intros)'),
    "inductify": ('fun f :: "nat \\<Rightarrow> bool" where "f 0 = True"\n'
                  'code_pred [inductify] f .'),
    "eval": 'lemma e: "(2::nat) + 2 = 4" by eval',
    "normalization": 'lemma n: "(2::nat) + 2 = 4" by normalization',
    "smt_oracle": 'lemma s: "(x::int) + 1 > x" using [[smt_oracle]] by simp',
    "unnamed_lemma": 'lemma "True" by simp',
    "unnamed_simp_lemma": 'lemma [simp]: "True" by simp',
    "unnamed_with_assumption_name": 'lemma assumes a: "True" shows "True" using a .',
    # round 3 review IR-18 (fix round V2): a name Isabelle reads as empty is unnamed
    "empty_name": 'lemma "": "(2::nat) + 2 = 4" by simp',
    "empty_shows_name": 'lemma shows "": "(2::nat) + 2 = 4" by simp',
    "empty_name_with_attribute": 'lemma "" [simp]: "(2::nat) + 2 = 4" by simp',
}


def _big(api: Api, name: str, body: str) -> dict:
    text = f"theory {name} imports Main begin\n{body}\nend\n"
    r = api.http.post("/api/v1/sessions/bigstep", timeout=900,
                      json={"theory_name": name, "theory": text, "field": "HOL"})
    assert r.status_code == 200, r.text[:300]
    return r.json()


@pytest.mark.parametrize("case", sorted(HONEST))
def test_honest_constructs_still_verify(api: Api, case: str) -> None:
    body = _big(api, f"S3f_H_{case}", HONEST[case])
    assert body.get("theory_verified") is True, (body.get("error") or "")[-800:]


@pytest.mark.parametrize("case", sorted(CHEATS))
def test_every_cheat_route_is_refused_with_the_checks_message(api: Api, case: str) -> None:
    body = _big(api, f"S3f_C_{case}", CHEATS[case])
    assert body.get("theory_verified") is False, body
    assert MARK in (body.get("error") or ""), (body.get("error") or "")[-800:]
