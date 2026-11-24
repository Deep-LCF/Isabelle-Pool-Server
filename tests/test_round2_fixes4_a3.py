"""A proof around the target that failed never makes the check fail (fourth fix round A3;
SORRY5-1, a regression of the third round's A3).

In a session's document a local ``by`` is forked (Isabelle2026 proof.ML:1347-1359), and its
failure is raised again when its body is joined (execution.ML:160-183, proofterm.ML:271-272).
The third round walked every enclosing goal unguarded, so one failed earlier case made the check
of every proof in a later case fail: the fill row read ``error``, the interactive answer hid every
suggestion. REPL.ML now walks what the goals around the proof hold guarded and reports such a
proof in ``prior`` as "a proof that failed", never as a sorry; the interactive check reads no
``prior``. The offline harness reproduces the fork (``forked_last_state``: the interactive mode
in a worker task, future.ML:603-604, interactive.ML), so the record holds REPL.ML's own answers.

The reviewer's scratch tests (``r5audit_SORRY/snap/tests/test_r5audit_sorry.py``
``test_sorry5_1…``), inverted: their fake answers are now read from the record.
"""
from __future__ import annotations

from typing import Any, Dict, List

from server.app.services import success_checker as sc
from tests.test_fill_check_walk import _record

FAILED = "forked: a failed earlier case, the later case's clean proof"
FIXED = "forked: the earlier case proved, the later case's clean proof"
FAILED_OBTAIN = "forked: a failed obtain, a proof that uses its fact"
HAMMER = "hammer simp only, forked: a failed earlier case"


def answer_of(line: str) -> Dict[str, Any]:
    """The JSON that ``Document_Utils.fill_check_at_command_json`` makes of REPL.ML's lines (one
    record line: the lines joined by " | ")."""
    vals: Dict[str, List[str]] = {}
    for part in line.split(" | "):
        key, _, value = part.partition("=")
        vals.setdefault(key, []).append(value)

    def pairs(key: str, second: str) -> List[Dict[str, str]]:
        return [{"name": v.split("\t", 1)[0], second: v.split("\t", 1)[1] if "\t" in v else ""}
                for v in vals.get(key, [])]

    proves = {"proves": pairs("proves", "short"), "proves_local": pairs("proves_local", "key")}
    if "error" in vals:
        return {**proves, "checked": False, "error": vals["error"][0]}
    hyps = [v.split("\t") for v in vals.get("sorry_hyp", [])]
    return {**proves, "checked": True, "sorry": pairs("sorry", "short"),
            "sorry_local": pairs("sorry_local", "key"), "sorry_unnamed": bool(vals.get("sorry_unnamed")),
            "sorry_hyp": [{"name": f[0], "key": f[1], "rests": f[2:]} for f in hyps],
            "prior": vals.get("prior", [])}


def test_the_record_answers_after_a_failed_sibling() -> None:
    """REPL.ML on a forked text whose earlier case's proof failed: the later case's clean proof is
    clean, and the lemma rests on "a proof that failed"; the interactive check offers it. The
    control (the earlier case proved) names nothing. A fact of an obtain whose proof failed is no
    sorry (it was "?", an unnamed sorry, before)."""
    rec = _record()
    assert rec[FAILED] == "check=ok | prior=a proof that failed"
    assert rec[f"tip {FAILED}"] == ""
    assert rec[f"checked {FAILED}"] == "clean=\tby simp"
    assert rec[FIXED] == "check=ok"
    assert rec[f"checked {FIXED}"] == "clean=\tby simp"
    assert rec[FAILED_OBTAIN] == "check=ok | prior=a proof that failed"
    assert rec[HAMMER] == "outcome=some | method=by simp"



# --- the interactive answer (inverted test_sorry5_1_every_unchecked_suggestion_is_hidden…) -------

def test_sorry5_1_the_interactive_answer_offers_the_clean_proof_after_a_failed_sibling() -> None:
    """The sledgehammer query with try0's simp as its only prover, on the later case (the record's
    structured lines, after Sledgehammer's printed lines): the clean proof is offered, nothing is
    in ``rests_on_sorry``, there is no error and no retry word. Before, its check raised:
    ``unchecked=Failed to apply initial proof method``, hidden, ``retry: unknown``."""
    lines = ["simp found a proof...", "simp: Try this: by simp (0.4 ms)", "Done",
             *_record()[HAMMER].split(" | ")]
    assert sc.classify_sledgehammer(lines) == ("proved", "by simp")
    shown, fields = sc.sledgehammer_fields(lines)
    assert "simp: Try this: by simp (0.4 ms)" in shown and fields["method"] == "by simp"
    assert sc.sledgehammer_resting(lines) == []
