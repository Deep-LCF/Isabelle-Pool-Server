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
from tests.test_fill_check_walk import _record

ROOT = Path(__file__).resolve().parents[1]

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
    obtain (C8), the earlier sibling's sorry only without a failure, the chance-equal case premise,
    the forked blanket assumptions (RV6-1, named as unknown since A2) and the schematic goal."""
    limits = _limits()
    for words in ("(1) A goal or block level that holds a proof that failed",
                  'lemma_rests_on: ["a proof that failed"]', "Once the failed proof is fixed",
                  "`used_sorry` and `oracles`", "A fact of an `obtain` whose own proof failed",
                  "only when no proof in that goal failed", "(6) An assumption resting on sorry",
                  "(9) An assumption EQUAL to a case premise", "(10) A use of the assumption",
                  "(11) A host goal with schematic variables"):
        assert words in limits, words


def test_sorry6_2_the_client_points_to_the_one_list_and_keeps_no_copy() -> None:
    """The client's fill docs point to the one known-limits list (CONTRACT §5) and name no field
    the replacement round removed (round 2 fixes6 A3)."""
    doc = inspect.getdoc(ExecutionMixin.fill_sorries) or ""
    flat = " ".join(doc.split())
    assert "Known limits, not seen" not in flat  # no second list
    assert "client.fill_limits.FILL_CHECK_LIMITS" in flat
    status = " ".join((inspect.getdoc(ExecutionMixin.fill_status) or "").split())
    for gone in ("lemma_rests_on", "depends_on", "may_rest_on", "awaiting_check"):
        assert gone not in flat and gone not in status, gone
