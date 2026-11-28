"""The intro split (``fill/fill_splits.py``): a goal split into leaves by ``intro``, a second pass on
the leaves, and every split closed when its pass ends: kept with its proved leaves, reverted, or
back to the hammer's verdict."""

from __future__ import annotations

from typing import Any

from tests import test_isolation_round as tir  # noqa: E402
from tests.test_round2_fixes6_a3 import (  # noqa: E402
    NONE,
    Sess,
    clean,
    cmd as rcmd,
    run_job,
    sorried,
)


# The seventh round (round 2): the replacement round's re-audit findings, fixed test first
# (`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
# build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`).

SPLIT_TEXT = 'lemma x: "X" sorry\nlemma s: "C & D" sorry\n'


SPLIT_CMDS = [rcmd(0, "lemma", 1), rcmd(1, "sorry", 1, 14), rcmd(2, "lemma", 2), rcmd(3, "sorry", 2, 18)]


# the split pass's reload: the submitted text with only s's skeleton in (x keeps its sorry)
SPLIT_PASS2 = {"success": True, "commands": [
    rcmd(0, "lemma", 1), rcmd(1, "sorry", 1, 14), rcmd(2, "lemma", 2), rcmd(3, "apply", 2, 18),
    rcmd(4, "subgoal", 3), rcmd(5, "sorry", 3, 9), rcmd(6, "subgoal", 4), rcmd(7, "sorry", 4, 9),
    rcmd(8, "done", 5)]}


SPLIT_FINAL = {"success": True, "commands": [
    rcmd(0, "lemma", 1), rcmd(1, "by", 1, 14), rcmd(2, "lemma", 2), rcmd(3, "sorry", 2, 18)]}


def _leaf_hammer(s: Any, i: int, _g: int, _isar: bool) -> Any:
    if not s.pass2:
        return ({"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]} if i == 0 else NONE)
    return {"found": True, "subgoals": 1, "results": ["Try this: using x by simp (1 ms)"]}


def test_the_split_pass_reloads_the_submitted_text_with_only_the_split_skeletons() -> None:
    """A leaf is checked where every other target still holds its `sorry`, as a pass-1 row is: a
    leaf that uses x (proved by this job in pass 1) rests on x's sorry and is not proved. No row
    depends on another row's proof, so the final load cannot leave a leaf on a dropped proof."""
    sess = Sess({(0, "by simp"): clean(), (4, "using x by simp"): sorried("x"),
                 (6, "using x by simp"): sorried("x")},
                [SPLIT_PASS2, SPLIT_FINAL],
                probes={2: tir.CONJ, ("p2", 4): tir.ATOM, ("p2", 6): tir.ATOM}, hammer=_leaf_hammer)
    job = run_job(sess, SPLIT_TEXT, SPLIT_CMDS, split=True)
    reload = sess.texts[0]
    assert 'lemma x: "X" sorry' in reload, reload  # x's pass-1 proof is not in the split pass's text
    assert "subgoal sorry" in reload, reload  # s's skeleton is
    body = job.to_dict()
    x, s = body["results"]
    assert x["outcome"] == "proved"
    assert all(lf["outcome"] != "proved" for lf in s["leaves"]), s["leaves"]
    assert all(lf["rests_on"] == ["x"] for lf in s["leaves"]), s["leaves"]
    assert "using x by simp" not in body["patched_text"]
