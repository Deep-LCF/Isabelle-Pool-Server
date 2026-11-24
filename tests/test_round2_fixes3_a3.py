"""Shared fixtures of the third fix round's A3 (SORRY4-3; owner, 2026-11-23, decision 4).

Its tests (``lemma_rests_on`` read again in ``patched_text``, a ``consider … sorry`` case fact
refused by the row) pinned rules design A of the replacement round removed (owner, 2026-11-24,
"Adapte A": what an assumption rests on is the lemma's record, read once by the final load). The
texts below stay: other tests build their fill jobs on them.
"""
from __future__ import annotations

from tests import test_isolation_round as tir

C = tir._cmd  # pylint: disable=protected-access

A3TEXT = 'lemma a3: "(1::nat) = 1 & True"\n  apply (rule conjI)\n  subgoal sorry\n  sorry\n'
A3CMDS = [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3), C(3, "sorry", 3, 11), C(4, "sorry", 4, 3)]
A3PATCHED = {"success": True, "commands": [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3),
                                          C(3, "by", 3, 11), C(4, "by", 4, 3)]}

CONSIDER = ('lemma q: "(1::nat) = 2"\nproof -\n  consider (a) "(1::nat) = 2" | (b) "False" sorry\n'
            '  then show ?thesis\n  proof cases\n    case a\n    show ?thesis sorry\n  next\n'
            '    case b\n    show ?thesis sorry\n  qed\nqed\n')
CONSIDER_CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "consider", 3, 3), C(3, "sorry", 3, 45),
                 C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "proof", 5, 3), C(7, "case", 6, 5),
                 C(8, "show", 7, 5), C(9, "sorry", 7, 18), C(10, "next", 8, 3), C(11, "case", 9, 5),
                 C(12, "show", 10, 5), C(13, "sorry", 10, 18), C(14, "qed", 11, 3), C(15, "qed", 12)]
#: REPL.ML's answer of the old record ("consider sorry, case a, using a"); kept for its importers
CASE_A = {"name": "a", "key": "line:10", "rests": ["?", "?"]}
