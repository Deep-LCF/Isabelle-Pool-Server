"""The seventh round (round 2): the replacement round's re-audit findings, fixed test first
(`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`)."""
from __future__ import annotations

import re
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
