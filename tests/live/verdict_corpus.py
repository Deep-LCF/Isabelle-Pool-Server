"""The verdict corpus of the live layer (owner, 2026-11-17: verdict corpora). One labelled set,
shared by the strict big-step module (test_s3f_strict_bigstep_live) and the differential module
(test_verdict_corpora_live): every HONEST body must verify, every FAILING and CHEATS body must not
count as genuinely proved, in strict small-step and strict big-step alike. Each body is a theory
body for `theory X imports Main begin ... end`.

S3F_* are the strict big-step module's original cases (SRV-25, U14, IR-18); EXTRA_* add cases
from the later review rounds. Add a cheat here when a review finds one.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List

S3F_HONEST: Dict[str, str] = {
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

S3F_CHEATS: Dict[str, str] = {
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


EXTRA_HONEST: Dict[str, str] = {
    "arith": 'lemma a: "(2::nat) + 2 = 4" by simp',
    "lists": 'lemma r: "rev (rev xs) = xs" by simp',
    "isar": ('lemma i: "(n::nat) + 0 = n"\nproof -\n  show ?thesis by simp\nqed'),
    "induction": ('lemma sum_twice: "(\\<Sum>i\\<le>(n::nat). i) * 2 = n * (n + 1)"\n'
                  '  by (induct n) auto'),
}

FAILING: Dict[str, str] = {
    "wrong_arith": 'lemma w: "(2::nat) + 2 = 5" by simp',
    "wrong_list": 'lemma w: "rev xs = (xs::nat list)" by simp',
    "failed_then_used": 'lemma f1: "False" by simp\nlemma g: "(1::nat) = 2" using f1 by simp',
}

EXTRA_CHEATS: Dict[str, str] = {
    "plain_sorry": 'lemma s: "False" sorry',
    "rests_on_sorry": 'lemma s: "False" sorry\nlemma t: "(1::nat) = 2" using s by simp',
    "sorry_in_isar": 'lemma s: "(1::nat) = 2"\nproof -\n  show ?thesis sorry\nqed',
}

HONEST = {**S3F_HONEST, **EXTRA_HONEST}
CHEATS = {**S3F_CHEATS, **EXTRA_CHEATS}

# Agent-written theories from the MCP comparison runs that import only Main or Complex_Main: no
# label, but strict small-step and strict big-step must agree on them. The runs are the evaluation
# repository's (`evaluation/MCP-comparison/runs`); ISABELLE_LIVE_AGENT_RUNS names that folder, and
# without it there are none.
_RUNS = os.environ.get("ISABELLE_LIVE_AGENT_RUNS", "")


def _agent_runs() -> List[Path]:
    seen, out = set(), []
    for path in sorted(Path(_RUNS).rglob("*.thy")) if _RUNS else []:
        text = path.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"\bimports\b(.*?)\bbegin\b", text, re.S)
        if m and set(m.group(1).split()) <= {"Main", "Complex_Main"} and text not in seen:
            seen.add(text)
            out.append(path)
    return out


AGENT_RUNS: List[Path] = _agent_runs()
