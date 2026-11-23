"""A split leaf found while the split pass's text held proofs that wait for the final check waits
too (fourth fix round A1, FILL5-1; owner, 2026-11-23, Q1 = (a)).

The reviewer's scratch tests (``r5audit_FILL/test_fill_r5.py`` ``test_fill5_1…``, ``…1b…``,
``…1c…``; ``test_fill_r5_e2e.py``), copied here and inverted: each asserted what the job did wrong
at ``fa37f7c``.

The rule: the split pass loads ``patched_text``, which holds the pass-1 proofs that wait for the
final check. Every leaf proof found there names those rows in ``depends_on``, so it reads
``awaiting_check`` (its split row too) and neither is in the shown ``patched_text``; every end with
no check leaves it not proved, in every record (the 404 ``fill_job`` included); the final check
confirms it or drops it with the rows it depends on. A leaf whose re-check cannot run is not
proved.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from server.app.services import fill_final
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess
from tests.test_fill_sorry_fix2 import _ans
from tests.test_round2_fixes3_a1 import _GoneMgr, _register

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
AWAITING = fill_final.AWAITING


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _rows(body: Dict[str, Any]) -> List[Any]:
    return [(r["line"], r["outcome"], r["method"], r["depends_on"], r["confirmed"]) for r in body["results"]]


# lemma b: "B" sorry        t0 (index 1, host 0): try0 `by simp`, clean (proves b)
# lemma a: "A" sorry        t1 (index 3, host 2): hammer `using b by simp`, rests on b -> depends_on [t0]
# lemma c: "C & D" sorry    t2 (index 5, host 4): hammer fails, conj -> split into 2 leaves
#
# The split pass reloads patched_text, which holds t1's proof (it awaits the final check). In that
# document lemma a rests on no sorry, so leaf 1's proof `using a by simp` is clean for its check.

LTEXT = 'lemma b: "B" sorry\nlemma a: "A" sorry\nlemma c: "C & D" sorry\n'
LCMDS = [C(0, "lemma", 1), C(1, "sorry", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 14),
         C(4, "lemma", 3), C(5, "sorry", 3, 18)]
#: the split pass's document: t0 and t1 proved, t2's skeleton with two `subgoal sorry` leaves
LPASS2 = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2), C(3, "using", 2, 14), C(4, "by", 2, 22),
    C(5, "lemma", 3), C(6, "apply", 3, 18), C(7, "subgoal", 4), C(8, "sorry", 4, 9),
    C(9, "subgoal", 5), C(10, "sorry", 5, 9), C(11, "done", 6)]}
LEAF = "subgoal using a by simp"


def _leaf_sess(leaf2_sleep: float, final: Any = None) -> _CheckSess:
    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 2:
            return {"found": True, "subgoals": 1, "results": ["Try this: using b by simp (1 ms)"]}
        if i == 7:  # leaf 1, in the split pass's document
            return {"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"]}
        if i == 9:  # leaf 2: slow, no proof
            time.sleep(leaf2_sleep)
        return NONE

    return _CheckSess(
        {(0, "by simp"): _ans(proves=["b"]), (2, "using b by simp"): _ans(proves=["a"], rests=["b"])},
        # after the reload (pass 2, and the final check): a rests on no sorry there
        final=final if final is not None else {
            (7, "using a by simp"): _ans(), (2, "using b by simp"): _ans(proves=["a"]),
            (0, "by simp"): _ans(proves=["b"])},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.CONJ},
        hammer=hammer, reload_report=LPASS2)


def _run(sess: _CheckSess, **kw: Any) -> Any:
    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, LTEXT, LCMDS, try0_s=1, split=True, **kw)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    return asyncio.run(go())


def test_fill5_1_a_leaf_on_an_unconfirmed_pass1_proof_is_not_proved_after_max_total_s() -> None:
    """The job runs out of max_total_s in leaf 2's step: no final load starts, so t1 (on t0) is not
    proved. Leaf 1, found while t1's proof waited in the split pass's text, waits with it: it is
    not proved either, and the split skeleton is not in patched_text. (Also FILL5-1c: the text the
    LSP tells the agent to write holds no leaf resting on lemma a's sorry.)"""
    body = _run(_leaf_sess(leaf2_sleep=1.3), max_total_s=1.0).to_dict()
    leaves = body["results"][2].get("leaves") or []
    t0, t1, t2 = body["results"]
    assert body["final_check"]["status"] == "not_run" and body["final_check"]["cause"] == "max_total_s"
    assert t0["outcome"] == "proved" and t1["outcome"] == "rests_on_sorry" and t1["method"] is None
    assert leaves[0]["outcome"] == "rests_on_sorry" and leaves[0]["method"] is None
    assert leaves[0]["confirmed"] is False and "max_total_s" in leaves[0]["reason"]
    assert t2["outcome"] != "proved" and t2["outcome"] != "split" and t2["method"] is None
    assert LEAF not in body["patched_text"] and 'lemma a: "A" sorry' in body["patched_text"]
    assert body["patched_text"] == 'lemma b: "B" by simp\nlemma a: "A" sorry\nlemma c: "C & D" sorry\n'
    assert body["filled"] == 1


def test_fill5_1_the_leaf_names_the_waiting_rows_in_depends_on() -> None:
    job = _run(_leaf_sess(leaf2_sleep=1.3), max_total_s=1.0)
    leaf1 = job.leaf_results[0]
    assert leaf1.depends_on == [job.results[1].target.index]  # t1, waiting when the reload ran


def test_fill5_1b_while_the_final_check_runs_neither_the_leaf_nor_lemma_a_is_shown() -> None:
    """No budget cut: the final check runs and confirms t1 and leaf 1. While it runs, t1 and the
    split row read awaiting_check and the shown patched_text holds neither; ``stages`` counts
    both as open (FILL5-7)."""
    sess = _leaf_sess(leaf2_sleep=0.0)
    plain = sess.load_document

    def load(text: str, *a: Any, **k: Any) -> Any:
        if len(sess.loads) >= 1:  # the final check's load (the first load is the split reload)
            time.sleep(0.4)
        return plain(text, *a, **k)

    sess.load_document = load  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, LTEXT, LCMDS, try0_s=1, split=True)  # pylint: disable=protected-access
        await _until(lambda: job.final_phase)
        mid = job.to_dict()
        await _until(lambda: job.status in TERMINAL)
        return mid, job.to_dict()

    mid, end = asyncio.run(go())
    assert mid["status"] == "running" and mid["final_check"]["status"] == "running"
    assert mid["results"][1]["outcome"] == AWAITING
    assert mid["results"][2]["outcome"] == AWAITING and mid["results"][2]["method"] is None
    assert mid["results"][2]["leaves"][0]["outcome"] == AWAITING
    assert mid["patched_text"] == 'lemma b: "B" by simp\nlemma a: "A" sorry\nlemma c: "C & D" sorry\n'
    assert mid["stages"] == {"open": 2, "try0": 1} and mid["filled"] == 1
    # the end: the check confirmed t1 and, with it, leaf 1
    assert [(r["outcome"], r["confirmed"]) for r in end["results"]] == [
        ("proved", True), ("proved", True), ("split", True)]
    assert end["results"][2]["leaves"][0]["confirmed"] is True
    assert LEAF in end["patched_text"] and "using b by simp" in end["patched_text"]


def test_fill5_1_the_final_check_drops_the_leaf_with_the_row_it_depends_on() -> None:
    """The final check finds a sorry under t1 in patched_text: t1 is dropped, and leaf 1 with it."""
    sess = _leaf_sess(leaf2_sleep=0.0, final={
        (7, "using a by simp"): _ans(), (2, "using b by simp"): _ans(proves=["a"], rests=["x"]),
        (0, "by simp"): _ans(proves=["b"])})
    body = _run(sess).to_dict()
    t0, t1, t2 = body["results"]
    assert t0["outcome"] == "proved" and t0["confirmed"] is True
    assert t1["outcome"] == "rests_on_sorry"
    assert t2["leaves"][0]["outcome"] == "rests_on_sorry" and t2["method"] is None
    assert LEAF not in body["patched_text"]


def test_fill5_1_a_leaf_whose_recheck_cannot_run_is_not_proved() -> None:
    """No pass-1 proof waits (t1 is not found): leaf 1 is clean in the split pass's text, but the
    final check cannot re-check it there: the leaf is not proved and the split is reverted."""
    def hammer(s: Any, i: int, _g: int, _isar: bool) -> Any:
        if s.pass2 and i == 6:  # leaf 1, in the split pass's document
            return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
        return NONE

    pass2 = {"success": True, "commands": [
        C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 14),
        C(4, "lemma", 3), C(5, "apply", 3, 18), C(6, "subgoal", 4), C(7, "sorry", 4, 9),
        C(8, "subgoal", 5), C(9, "sorry", 5, 9), C(10, "done", 6)]}
    sess = _CheckSess({(0, "by simp"): _ans(proves=["b"])},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.CONJ},
                      hammer=hammer, reload_report=pass2)
    leaf_checks: List[int] = []
    plain = sess.fill_check_at_command

    def check(index: int, text: str, check_s: int) -> Any:
        if (index, text) == (6, "by simp"):  # clean in the split pass; cannot run in the final load
            leaf_checks.append(index)
            return _ans() if len(leaf_checks) == 1 else {"checked": False, "error": "Interrupt"}
        return plain(index, text, check_s)

    sess.fill_check_at_command = check  # type: ignore[method-assign]
    body = _run(sess).to_dict()
    assert len(leaf_checks) == 2  # its own step's check, then the final check's
    t2 = body["results"][2]
    assert t2["leaves"][0]["outcome"] == "rests_on_sorry" and "could not check" in t2["leaves"][0]["reason"]
    assert t2["outcome"] != "split" and t2["method"] is None
    assert "subgoal by simp" not in body["patched_text"]


# --- the 404 record (the reviewer's e2e: an end with no check) ------------------------------------


def test_fill5_1_e2e_a_discard_s_404_record_holds_no_leaf_resting_on_the_waiting_proof() -> None:
    """The prover dies in leaf 2's step (the hook's discard_dead): the 404's fill_job has t1 and
    leaf 1 not proved, and patched_text holds neither t1's proof nor the split skeleton."""
    holder: Dict[str, Any] = {}
    sess = _leaf_sess(leaf2_sleep=0.0)
    plain = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if s.pass2 and i == 9:  # leaf 2's step: the prover died
            holder["mgr"].discard_dead(s.session_id, "prover_died")
            return NONE
        return plain(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = _GoneMgr()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, LTEXT, LCMDS, try0_s=1, split=True)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    record = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    t0, t1, t2 = record["results"]
    assert t0["outcome"] == "proved"
    assert t1["outcome"] == "rests_on_sorry" and t2["outcome"] == "rests_on_sorry"
    assert t2["leaves"][0]["outcome"] == "rests_on_sorry"
    assert record["patched_text"] == 'lemma b: "B" by simp\nlemma a: "A" sorry\nlemma c: "C & D" sorry\n'
    # in memory too: the job's own end ran no check and dropped both
    assert job.leaf_results[0].outcome == "rests_on_sorry" and LEAF not in job.to_dict()["patched_text"]
