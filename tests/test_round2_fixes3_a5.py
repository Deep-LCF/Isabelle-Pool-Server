"""Third fix round A5: the mutants that survived the re-audit (SORRY4-5, FILL4-10) each fail a test,
and the final check keeps the words the LSP MCP reads (the main builder's contract note).

- A3d = F5 (the final verdict ignores ``sorry_hyp``), A3e = F6 (ignores ``sorry_local``): the
  reviewer's gap tests (``r4audit_SORRY/snap/tests/test_r4audit_sorry.py`` ``test_gap_…``);
- F12 (``_reclose_splits`` does nothing): a split leaf the final check drops;
- F13 (no poisoned discard in the final check's handler): a load that poisons the session;
- F1, F2, F8, S2: ``tests/test_round2_fixes3_a4.py``; F16 = A3g: ``tests/test_round2_fixes3_a3.py``.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

from server.app.errors import SessionPoisoned
from server.app.services import fill_final, fill_splits, memory_suspension
from server.app.services import fill_sorries as fs
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_fill_sorry_fix2 import HK, OBTAIN, OBTAIN_CMDS, _ans, _chain
from tests.test_round2_fixes3_a1 import _GoneMgr, _register, _until

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")

# --- A3d / F5, A3e / F6: the final verdict reads sorry_hyp and sorry_local -------------------------

OBTAIN_T2_PATCHED = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "proof", 2), C(2, "obtain", 3, 3), C(3, "sorry", 3, 39),
    C(4, "show", 4, 3), C(5, "by", 4, 26), C(6, "qed", 5)]}


def test_gap_the_final_check_refuses_a_candidate_whose_obtain_stays_sorry() -> None:
    """t1 (obtain … sorry) is never proved and its target's ``proves`` is never known, so t2's
    sorry_hyp has no owner: a candidate, which the final check finds resting on the obtain's sorry
    again in patched_text (kills A3d / F5: under it t2 read ``proved``, ``confirmed: true``)."""
    hyp = _ans(hyps=[dict(HK, rests=["?", "?"])])
    sess = _CheckSess({(4, "by blast"): hyp}, final={(4, "by blast"): hyp},
                      probes={2: tir.ATOM, 4: dict(tir.ATOM, try0="by blast")},
                      hammer=_hammer({}), reload_report=OBTAIN_T2_PATCHED)
    body = _run_job(sess, OBTAIN, OBTAIN_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] != "proved"
    assert t2["outcome"] == "rests_on_sorry" and t2["method"] is None and t2["confirmed"] is False
    assert "hk" in t2["rests_on"] and len(sess.loads) >= 1  # the final check ran


LOCAL = 'lemma p: "B"\nproof -\n  have h: "A" sorry\n  show "B" using h sorry\nqed\n'
LOCAL_CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "sorry", 3, 15),
              C(4, "show", 4, 3), C(5, "sorry", 4, 21), C(6, "qed", 5)]
LOCAL_PATCHED = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "sorry", 3, 15),
    C(4, "show", 4, 3), C(5, "by", 4, 21), C(6, "qed", 5)]}


def test_gap_the_final_check_refuses_a_candidate_whose_local_fact_stays_sorry() -> None:
    """Kills A3e / F6 (the final verdict ignores sorry_local)."""
    h = {"name": "h", "key": "cmd:2;offset:8;end_offset:9"}
    loc = _ans(sorry_local=[h])
    sess = _CheckSess({(4, "by simp"): loc}, final={(4, "by simp"): loc},
                      probes={2: tir.ATOM, 4: dict(tir.ATOM, try0="by simp")},
                      hammer=_hammer({}), reload_report=LOCAL_PATCHED)
    body = _run_job(sess, LOCAL, LOCAL_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] != "proved"
    assert t2["outcome"] == "rests_on_sorry" and t2["method"] is None and t2["confirmed"] is False
    assert len(sess.loads) >= 1


# --- F12: a split leaf the final check drops closes its split again --------------------------------

SPLIT_TEXT = 'lemma a: "A & B" sorry\nlemma d: "D" sorry\n'
SPLIT_CMDS = [C(0, "lemma", 1), C(1, "sorry", 1, 22), C(2, "lemma", 2), C(3, "sorry", 2, 14)]
#: patched_text: the skeleton with both leaves proved (leaf 2 from d), then d's proof
SPLIT_LOADED = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "apply", 1, 22), C(2, "subgoal", 2), C(3, "by", 2, 9), C(4, "subgoal", 3),
    C(5, "using", 3, 9), C(6, "by", 3, 17), C(7, "done", 4), C(8, "lemma", 5), C(9, "by", 5, 14)]}


class _Final(tir._FSess):  # pylint: disable=protected-access
    """The final check's session: leaf 2's proof rests on x in patched_text, the rest is clean."""

    def __init__(self) -> None:
        super().__init__(reload_report=SPLIT_LOADED)

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        return _ans(rests=["x"]) if text == "using d by simp" else _ans()


def test_f12_a_split_leaf_dropped_by_the_final_check_closes_its_split_again() -> None:
    job = fs.FillJob(session_id="s", text=SPLIT_TEXT, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(SPLIT_CMDS))
    split, d = job.results
    leaves = [fs.TargetResult(target=fs.SorryTarget(index=10 + i, host_index=9 + i, line=2 + i, node_line=3 + i,
                                                    col=9, end_col=14, host_kind="subgoal")) for i in range(2)]
    leaves[0].outcome, leaves[0].replacement = "proved", "by simp"
    leaves[1].outcome, leaves[1].replacement, leaves[1].depends_on = "proved", "using d by simp", [3]
    split.stage, split.split_k = fill_splits.STAGE_SPLIT, 2
    job.leaf_results, job.leaves_by_split = leaves, {split.target.index: leaves}
    job.splits_closed = True
    fill_splits.finish_split(split, fill_splits.methods_of(split, leaves), None)
    d.outcome, d.replacement = "proved", "by simp"
    assert split.outcome == "proved" and "using d by simp" in job.patched_text()[0]
    shown = job.to_dict()
    assert shown["results"][0]["outcome"] == fill_final.AWAITING  # a leaf awaits the check (A1)
    assert "using d by simp" not in shown["patched_text"]

    sess = _Final()
    asyncio.run(fill_final.run(tir._FMgr(), job, sess))  # pylint: disable=protected-access
    body = job.to_dict()
    assert leaves[1].outcome == "rests_on_sorry" and leaves[1].confirmed is False
    assert split.outcome == fill_splits.OUTCOME_SPLIT and split.split_proved == 1
    assert "using d by simp" not in job.patched_text()[0] and "subgoal sorry" in job.patched_text()[0]
    assert body["results"][0]["outcome"] == "split" and body["final_check"]["status"] == "dropped"


# --- F13: the final load poisons the session -------------------------------------------------------


def test_f13_a_check_that_poisons_the_session_discards_it_and_proves_nothing_it_awaited() -> None:
    """A Py4J network error in the final check's own check (``run_check`` re-raises a poisoned
    session) reaches the check's handler, which discards the session (SRV-28). A poisoned load is
    the memory hooks' to discard, before the handler."""
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    first = sess.fill_check_at_command

    def check(index: int, text: str, check_s: int) -> Any:
        if sess.pass2:
            raise SessionPoisoned("a Py4J network error during the final check (stand-in)")
        return first(index, text, check_s)

    sess.fill_check_at_command = check  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = _GoneMgr()
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    gone = mgr.missing(sess.session_id, "L")
    assert "session_poisoned" in str(gone)  # the handler discarded it
    snap = gone.extra()["fill_job"]
    a, b, c = snap["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is False
    assert b["outcome"] == c["outcome"] == "rests_on_sorry" and b["confirmed"] is False
    assert job.ended.is_set() and job.status == "error"


# --- FILL4-9: a row the chain drops in the final check is not confirmed -----------------------------


def test_a_row_the_chain_drops_in_the_final_check_says_confirmed_false() -> None:
    """a, b from a, c from b; the final check refuses b, so c drops with it (drop_unsupported):
    c says ``confirmed: false``, not null, once the job ended (FILL4-9)."""
    sess = _chain({(2, "using a by simp"): _ans(rests=["x"]), (5, "using b by simp"): _ans()})
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    _a, b, c = body["results"]
    assert b["outcome"] == c["outcome"] == "rests_on_sorry"
    assert b["confirmed"] is False and c["confirmed"] is False and "line 2" in c["reason"]


# --- the words the LSP MCP reads (the main builder's contract note) ---------------------------------


def test_a_memory_stop_says_memory_error_in_error_and_final_check_reason() -> None:
    sess = _CheckSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"])},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                      hammer=_hammer({2: "using a by simp"}))
    slow = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            time.sleep(0.3)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        mgr.memory.last_state = "critical"
        memory_suspension.suspend_all(mgr, "another session ran out of memory (Out of memory)")
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert "memory error" in body["error"] and "memory error" in body["final_check"]["reason"]
    assert body["final_check"]["status"] == "not_run"


def test_a_final_load_out_of_memory_says_ran_out_of_memory() -> None:
    from tests.test_round2_fixes3_a4 import _CriticalMgr, _OomSess  # pylint: disable=import-outside-toplevel
    sess = _OomSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"])},
                    probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                    hammer=_hammer({2: "using a by simp"}))

    async def go() -> Any:
        job = tir._start(_CriticalMgr(), sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body: Dict[str, Any] = asyncio.run(go()).to_dict()
    assert "ran out of memory" in body["final_check"]["reason"]
    assert "memory error" in body["error"]  # at critical the server-wide stop names it too
