"""The intro split (``fill/fill_splits.py``): a goal split into leaves by ``intro``, a second pass
on the leaves, and every split closed when its pass ends: kept with its proved leaves, reverted, or
back to the hammer's verdict."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

from server.app.fill import fill_splits
from tests.fill import test_fill_isolation as tir  # noqa: E402
from tests.fill.test_fill_job import _cmd, _JobMgr, _Session
from tests.fill.test_fill_row_model import NONE, Sess, clean, run_job, sorried
from tests.fill.test_fill_row_model import cmd as rcmd

# The seventh round (round 2): the replacement round's re-audit findings, fixed test first
# (`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
# build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`).

SPLIT_TEXT = 'lemma x: "X" sorry\nlemma s: "C & D" sorry\n'


SPLIT_CMDS = [
    rcmd(0, "lemma", 1),
    rcmd(1, "sorry", 1, 14),
    rcmd(2, "lemma", 2),
    rcmd(3, "sorry", 2, 18),
]


# the split pass's reload: the submitted text with only s's skeleton in (x keeps its sorry)
SPLIT_PASS2 = {
    "success": True,
    "commands": [
        rcmd(0, "lemma", 1),
        rcmd(1, "sorry", 1, 14),
        rcmd(2, "lemma", 2),
        rcmd(3, "apply", 2, 18),
        rcmd(4, "subgoal", 3),
        rcmd(5, "sorry", 3, 9),
        rcmd(6, "subgoal", 4),
        rcmd(7, "sorry", 4, 9),
        rcmd(8, "done", 5),
    ],
}


SPLIT_FINAL = {
    "success": True,
    "commands": [
        rcmd(0, "lemma", 1),
        rcmd(1, "by", 1, 14),
        rcmd(2, "lemma", 2),
        rcmd(3, "sorry", 2, 18),
    ],
}


def _leaf_hammer(s: Any, i: int, _g: int, _isar: bool) -> Any:
    if not s.pass2:
        return (
            {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
            if i == 0
            else NONE
        )
    return {"found": True, "subgoals": 1, "results": ["Try this: using x by simp (1 ms)"]}


def test_the_split_pass_reloads_the_submitted_text_with_only_the_split_skeletons() -> None:
    """A leaf is checked where every other target still holds its `sorry`, as a pass-1 row is: a
    leaf that uses x (proved by this job in pass 1) rests on x's sorry and is not proved. No row
    depends on another row's proof, so the final load cannot leave a leaf on a dropped proof."""
    sess = Sess(
        {
            (0, "by simp"): clean(),
            (4, "using x by simp"): sorried("x"),
            (6, "using x by simp"): sorried("x"),
        },
        [SPLIT_PASS2, SPLIT_FINAL],
        probes={2: tir.CONJ, ("p2", 4): tir.ATOM, ("p2", 6): tir.ATOM},
        hammer=_leaf_hammer,
    )
    job = run_job(sess, SPLIT_TEXT, SPLIT_CMDS, split=True)
    reload = sess.texts[0]
    assert 'lemma x: "X" sorry' in reload, (
        reload
    )  # x's pass-1 proof is not in the split pass's text
    assert "subgoal sorry" in reload, reload  # s's skeleton is
    body = job.to_dict()
    x, s = body["results"]
    assert x["outcome"] == "proved"
    assert all(lf["outcome"] != "proved" for lf in s["leaves"]), s["leaves"]
    assert all(lf["rests_on"] == ["x"] for lf in s["leaves"]), s["leaves"]
    assert "using x by simp" not in body["patched_text"]


# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts:
# tests/live/test_full_operation_live.py. The evaluation side (F6, and G5's tests of F6 and F7) is
# in the evaluation repository.

# ----- F11: a cancelled fill job's caller finds the session free --------------------------------


class _ProbeSession(_Session):
    """The fill fake with a slow try0 probe and the ``in_use`` bookkeeping ``start_op`` uses."""

    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(self, replies: Dict[Any, Any], probe_delay: float) -> None:
        super().__init__(replies)
        self.probe_delay, self.active = probe_delay, 0

    def _acquire_request(self) -> None:
        self.active += 1

    def _release_request(self) -> None:
        self.active -= 1

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass

    @property
    def in_use(self) -> bool:
        return self.active > 0

    def fill_probe_at_command(
        self, index: int, subgoal: int, try0_s: int, nitpick_s: int
    ) -> Dict[str, Any]:
        time.sleep(self.probe_delay)
        return {"ok": True, "subgoals": 1, "goal": "A", "shape": "atom", "split": 1, "try0": ""}


# ----- F3: a proved split leaf is written with its proof, whatever its form ----------------------


def _split_row(k: int) -> Any:
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    r = fs.TargetResult(target=fs.SorryTarget(4, 2, 2, 3, 3, 8, "lemma"))
    r.stage, r.split_k = st.STAGE_SPLIT, k
    return r


def test_f3_isar_and_apply_leaves_are_written_with_their_proofs() -> None:
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    isar = "proof -\n  show ?thesis by simp\nqed"
    chain = "apply simp\ndone"
    r = _split_row(3)
    st.finish_split(r, [isar, "by auto", chain], None)
    assert r.outcome == "proved" and r.split_proved == 3, r
    assert "sorry" not in r.replacement, r.replacement
    rows = r.replacement.split("\n")
    assert rows[0] == fill_splits.SPLIT_INTRO and rows[-1] == "done", rows
    assert (
        "subgoal proof -" in rows and "subgoal by auto" in rows and "subgoal apply simp" in rows
    ), rows
    assert "  qed" in rows and "  done" in rows, (
        rows
    )  # continuation lines stay inside their subgoal


def test_f3_a_row_reported_proved_never_keeps_a_sorry() -> None:
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    for methods in (
        ["by simp", None],
        [None, "proof -\nqed"],
        ["using f by blast", "apply auto\ndone"],
    ):
        r = _split_row(2)
        st.finish_split(r, list(methods), None)
        if r.outcome == "proved":
            assert "sorry" not in r.replacement, (methods, r.replacement)
        else:
            assert r.outcome == "split" and r.replacement.count("subgoal sorry") == 1, (
                methods,
                r.replacement,
            )


# ----- F4: the split pass gives each split its own leaves, by where its skeleton lies ------------


def _cmd4(i: int, kind: str, line: int, col: int = 3) -> Dict[str, Any]:
    return {
        "i": i,
        "kind": kind,
        "line": line,
        "node_line": line + 1,
        "range": {
            "start": {"line": line + 1, "col": col},
            "end": {"line": line + 1, "col": col + 5},
        },
    }


def test_f4_a_text_s_own_subgoal_sorry_never_takes_a_split_s_leaves() -> None:
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    # the submitted text: L1 with two own `subgoal sorry` (pass-1 targets that stay open), then
    # L2's sorry, which pass 1 split into two leaves
    text = (
        'lemma L1: "A \\<and> B"\n  apply (rule conjI)\n  subgoal sorry\n  subgoal sorry\n  done\n'
        'lemma L2: "C \\<and> D"\n  sorry\n'
    )
    own1 = fs.SorryTarget(3, 2, 3, 4, 11, 16, "subgoal")
    own2 = fs.SorryTarget(5, 4, 4, 5, 11, 16, "subgoal")
    l2 = fs.SorryTarget(9, 8, 7, 8, 3, 8, "lemma")
    job = fs.FillJob(
        session_id="s",
        text=text,
        timeout_s=30,
        max_total_s=600,
        provers="",
        targets=[own1, own2, l2],
    )
    split = job.results[2]
    split.stage, split.outcome, split.split_k = st.STAGE_SPLIT, st.OUTCOME_SPLIT, 2
    split.replacement = fill_splits.split_skeleton(2)
    patched, bad = job.patched_text()
    assert not bad and patched.split("\n")[7:9] == ["  subgoal sorry", "  subgoal sorry"], patched
    # the reload's report: the own sorries at lines 3, 4; L2's skeleton leaves at lines 8, 9
    cmds = [
        _cmd4(0, "lemma", 1),
        _cmd4(1, "apply", 2),
        _cmd4(2, "subgoal", 3),
        _cmd4(3, "sorry", 3, 11),
        _cmd4(4, "subgoal", 4),
        _cmd4(5, "sorry", 4, 11),
        _cmd4(6, "done", 5),
        _cmd4(7, "lemma", 6),
        _cmd4(8, "apply", 7),
        _cmd4(9, "subgoal", 8),
        _cmd4(10, "sorry", 8, 11),
        _cmd4(11, "subgoal", 9),
        _cmd4(12, "sorry", 9, 11),
        _cmd4(13, "done", 10),
    ]
    spans = st.skeleton_spans(job, bad)
    leaves = st.split_leaves(st.new_leaf_targets(cmds), spans)
    assert [t.line for t in leaves] == [8, 9], leaves  # the text's own lines 3, 4 are not leaves
    leaf_results = [fs.TargetResult(target=t) for t in leaves]
    for lr, rep in zip(leaf_results, ["by simp", "by auto"]):
        lr.outcome, lr.replacement = "proved", rep
    grouped = st.leaf_methods_by_split([split], leaf_results, spans)
    assert grouped[l2.index] == ["by simp", "by auto"], grouped
    st.finish_split(split, grouped[l2.index], None)
    assert split.outcome == "proved", split


def test_f4_two_splits_each_get_their_own_leaves() -> None:
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    text = 'lemma a: "A \\<and> B"\n  sorry\nlemma b: "C \\<and> D \\<and> E"\n  sorry\n'
    ta = fs.SorryTarget(2, 1, 2, 3, 3, 8, "lemma")
    tb = fs.SorryTarget(5, 4, 4, 5, 3, 8, "lemma")
    job = fs.FillJob(
        session_id="s", text=text, timeout_s=30, max_total_s=600, provers="", targets=[ta, tb]
    )
    for r, k in zip(job.results, (2, 3)):
        r.stage, r.outcome, r.split_k, r.replacement = (
            st.STAGE_SPLIT,
            st.OUTCOME_SPLIT,
            k,
            fill_splits.split_skeleton(k),
        )
    patched, bad = job.patched_text()
    spans = st.skeleton_spans(job, bad)
    assert spans == {2: (3, 4), 5: (8, 10)}, (spans, patched)  # the leaves' lines (re-audit G4)
    lines = patched.split("\n")
    assert all(lines[n - 1].strip() == "subgoal sorry" for n in (3, 4, 8, 9, 10)), patched


# ----- re-audit G5: the tests that mutations of the fixes showed to be missing ------------------
# (REVIEW_FULL_OPERATION_ROUND2 §2 G5; the mutations are in the re-audit's agents/ reports)


def test_g5_f4_end_to_end_the_text_s_own_subgoal_sorry_lines_take_no_leaf() -> None:
    """Agent F, through start_fill: the audit's case (L1's own `subgoal sorry` lines, then L2's
    split); the builder's F4 tests failed on the old tree only by a missing name."""

    text = (
        'lemma L1: "A \\<and> B"\n  apply (rule conjI)\n  subgoal sorry\n  subgoal sorry\n  done\n'
        'lemma L2: "C \\<and> D"\n  sorry\n'
    )
    cmds = [
        _cmd(0, "lemma", 1),
        _cmd(1, "apply", 2),
        _cmd(2, "subgoal", 3),
        _cmd(3, "sorry", 3, col=11),
        _cmd(4, "subgoal", 4),
        _cmd(5, "sorry", 4, col=11),
        _cmd(6, "done", 5),
        _cmd(7, "lemma", 6),
        _cmd(8, "sorry", 7, col=3),
    ]
    reload_cmds = cmds[:8] + [
        _cmd(8, "apply", 7),
        _cmd(9, "subgoal", 8),
        _cmd(10, "sorry", 8, col=11),
        _cmd(11, "subgoal", 9),
        _cmd(12, "sorry", 9, col=11),
        _cmd(13, "done", 10),
    ]
    s = _split_session(
        {(9, 1): _proved("by simp"), (11, 1): _proved("by auto")}, {7: _CONJ}, reload_cmds
    )
    body = run_split_job(s, text, cmds)
    assert body["results"][2]["outcome"] == "proved", body["results"][2]
    assert "subgoal by simp\n  subgoal by auto" in body["patched_text"], body["patched_text"]
    assert body["patched_text"].count("subgoal sorry") == 2  # L1's own, untouched


def test_g5_f4_a_proved_apply_chain_before_a_split_does_not_move_its_leaves() -> None:
    """A two-subgoal lemma proved by a three-line apply chain, then a split. Since the seventh
    round (owner D2, LEMMA8-1) the split pass reloads the submitted text with only the split
    skeletons in: the proved chain is not in that text, so it moves no leaf (Agent F's mutation
    M4d, "only split replacements move the later spans", is now the rule); the final patched_text
    holds both."""

    text = (
        'lemma a: "A \\<and> B"\n  apply (rule conjI)\n  sorry\nlemma L2: "C \\<and> D"\n  sorry\n'
    )
    cmds = [
        _cmd(0, "lemma", 1),
        _cmd(1, "apply", 2),
        _cmd(2, "sorry", 3, col=3),
        _cmd(3, "lemma", 4),
        _cmd(4, "sorry", 5, col=3),
    ]
    # the split pass's text: a's own sorry stays (its proved chain is not in it), L2's skeleton in
    reload_cmds = [
        _cmd(0, "lemma", 1),
        _cmd(1, "apply", 2),
        _cmd(2, "sorry", 3, col=3),
        _cmd(3, "lemma", 4),
        _cmd(4, "apply", 5),
        _cmd(5, "subgoal", 6),
        _cmd(6, "sorry", 6, col=11),
        _cmd(7, "subgoal", 7),
        _cmd(8, "sorry", 7, col=11),
        _cmd(9, "done", 8),
    ]
    two = {"ok": True, "subgoals": 2, "goal": "A", "shape": "atom", "split": 1, "try0": ""}
    replies = {
        (1, 1): {"found": True, "subgoals": 2, "results": ["outcome=some", "method=by simp"]},
        (1, 2): {"found": True, "subgoals": 2, "results": ["outcome=some", "method=by blast"]},
        (5, 1): _proved("by simp"),
        (7, 1): _proved("by auto"),
    }
    body = run_split_job(_split_session(replies, {1: two, 3: _CONJ}, reload_cmds), text, cmds)
    rows = body["results"]
    assert rows[0]["outcome"] == "proved" and rows[1]["outcome"] == "proved", rows
    assert "subgoal by simp\n  subgoal by auto" in body["patched_text"], body["patched_text"]


# The pre-merge round after the re-audit (REVIEW_FULL_OPERATION_ROUND2.md §2, G1–G6), host side:
# one section per item, each failing before its fix. Agent F's scenario tests and the missing
# tests of G5 are in tests/test_full_operation_fixes.py; the arbiter's tests (G1's other half, G2)
# are in the evaluation repository.

# ----- G4: a split skeleton's leaves start on the line after the split `sorry` -------------------


def _proved(method: str) -> Dict[str, Any]:
    return {"found": True, "subgoals": 1, "results": ["outcome=some", f"method={method}"]}


_NO_PROOF = {"found": True, "subgoals": 1, "results": ["No proof found"]}


_CONJ = {"ok": True, "subgoals": 1, "goal": "C & D", "shape": "conj", "split": 2, "try0": ""}


def _split_session(
    replies: Dict[Any, Any], probes: Dict[int, Dict[str, Any]], reload_cmds: list
) -> Any:
    """Agent F's fake (re-audit): probe answers per host, hammer answers per (host, subgoal[,
    isar]), the second pass's reload answered with ``reload_cmds``."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from tests.fill.test_fill_job import _Session  # pylint: disable=import-outside-toplevel

    class _SplitSession(_Session):
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

        def __init__(self) -> None:
            super().__init__(replies)
            self.loaded: list = []
            self.last_chunk_report = None
            self.active = 0

        def _acquire_request(self) -> None:
            self.active += 1

        def _release_request(self) -> None:
            self.active -= 1

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        @property
        def in_use(self) -> bool:
            return self.active > 0

        def fill_probe_at_command(self, index: int, *a: Any) -> Dict[str, Any]:
            return probes.get(
                index,
                {"ok": True, "subgoals": 1, "goal": "A", "shape": "atom", "split": 1, "try0": ""},
            )

        def sledgehammer_at_command(
            self,
            index: int,
            subgoal: int,
            timeout_s: int,
            max_proofs: int,
            provers: str,
            isar: bool = False,
        ) -> Any:
            self.calls.append((index, subgoal, isar))
            return replies.get((index, subgoal, isar)) or replies.get((index, subgoal)) or _NO_PROOF

        def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:  # FILL2-10
            return {
                "checked": True,
                "skip_proof": False,
                "oracles": [],
                "rests_on": [],
                "error": None,
            }

        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            self.loaded.append(text)
            self.last_chunk_report = {"report": {"commands": reload_cmds}}
            return SimpleNamespace(success=True)

    return _SplitSession()


def run_split_job(session: Any, text: str, cmds: list) -> Dict[str, Any]:
    """A whole fill job through ``start_fill`` (try0 on, no nitpick), to its status body."""
    from tests.fill.test_fill_job import _JobMgr  # pylint: disable=import-outside-toplevel

    mgr = _JobMgr()

    async def go() -> Any:
        job = mgr.fill.start_fill(
            session,
            text=text,
            commands=cmds,
            timeout_s=20,
            max_total_s=600,
            provers="",
            try0_s=5,
            nitpick_s=0,
        )
        await asyncio.wait_for(job.task, 10.0)
        return mgr.fill.fill_status(session.session_id)

    return asyncio.run(go())


def test_g4_the_text_s_own_subgoal_sorry_on_the_split_line_takes_no_leaf() -> None:
    """Agent F's test (re-audit N2): one-line apply style, the text's own `subgoal sorry` before
    the split `sorry` on the same line."""
    from tests.fill.test_fill_job import _cmd  # pylint: disable=import-outside-toplevel

    line = 'lemma L: "A \\<and> (C \\<and> D)" apply (rule conjI) subgoal sorry subgoal sorry done'
    c1, c2 = line.index("sorry") + 1, line.index("sorry", line.index("sorry") + 1) + 1
    cmds = [
        _cmd(0, "lemma", 1),
        _cmd(1, "apply", 1),
        _cmd(2, "subgoal", 1),
        _cmd(3, "sorry", 1, col=c1),
        _cmd(4, "subgoal", 1),
        _cmd(5, "sorry", 1, col=c2),
        _cmd(6, "done", 1),
    ]
    # after pass 1 the second sorry (goal C & D) is the skeleton: its leaves on lines 2, 3
    reload_cmds = [
        _cmd(0, "lemma", 1),
        _cmd(1, "apply", 1),
        _cmd(2, "subgoal", 1),
        _cmd(3, "sorry", 1, col=c1),
        _cmd(4, "subgoal", 1),
        _cmd(5, "apply", 1),
        _cmd(6, "subgoal", 2),
        _cmd(7, "sorry", 2, col=9),
        _cmd(8, "subgoal", 3),
        _cmd(9, "sorry", 3, col=9),
        _cmd(10, "done", 4),
        _cmd(11, "done", 4),
    ]
    s = _split_session(
        {(6, 1): _proved("by simp"), (8, 1): _proved("by auto")}, {4: _CONJ}, reload_cmds
    )
    body = run_split_job(s, line + "\n", cmds)
    rows = body["results"]
    assert rows[1]["outcome"] == "proved", rows[1]
    assert "subgoal by simp\nsubgoal by auto" in body["patched_text"], body["patched_text"]
