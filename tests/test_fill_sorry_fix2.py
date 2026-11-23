"""No fill proof from a ``sorry``: the second fix round, Part A (re-audit SORRY3-1 … SORRY3-8;
owner, 2026-11-23: Q1 = (a), Q2 (i), (ii) = (a), Q3).

The reviewer's scratch tests (``r3audit_SORRY/snap/tests/test_r3audit_sorry.py``), copied here and
inverted: each asserted what the job did wrong at ``22733a5``. The fakes answer each check as
REPL.ML's walk does now (``tests/fixtures/fill_check_walk.txt`` records the walk's answers).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from server.app.services import fill_checks
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job

UNNAMED = fill_checks.UNNAMED
C = tir._cmd  # pylint: disable=protected-access


def _f(name: str) -> Dict[str, str]:
    return {"name": f"Scratch.{name}", "short": name}


def _ans(proves: Sequence[str] = (), rests: Sequence[str] = (), proves_local: Sequence[Dict[str, str]] = (),
         sorry_local: Sequence[Dict[str, str]] = (), unnamed: bool = False,
         hyps: Sequence[Dict[str, Any]] = (), prior: Sequence[str] = ()) -> Dict[str, Any]:
    return {"checked": True, "sorry": [_f(n) for n in rests], "sorry_local": list(sorry_local),
            "sorry_unnamed": unnamed, "sorry_hyp": list(hyps), "prior": list(prior),
            "proves": [_f(n) for n in proves], "proves_local": list(proves_local)}


NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}

# --- A1, SORRY3-2: a fact obtained by `obtain … sorry` -------------------------------------------

OBTAIN = ('lemma e: "EX n. n < (0::nat)"\nproof -\n  obtain k :: nat where hk: "k < 0" sorry\n'
          '  show ?thesis using hk sorry\nqed\n')
OBTAIN_CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "obtain", 3, 3), C(3, "sorry", 3, 39),
               C(4, "show", 4, 3), C(5, "sorry", 4, 26), C(6, "qed", 5)]
HK = {"name": "hk", "key": "cmd:2;offset:24;end_offset:26"}
#: the final check's load: both sorries replaced (``by simp`` at line 3, ``by blast`` at line 4)
OBTAIN_PATCHED = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "proof", 2), C(2, "obtain", 3, 3), C(3, "by", 3, 39),
    C(4, "show", 4, 3), C(5, "by", 4, 26), C(6, "qed", 5)]}


def test_sorry3_2_a_proof_from_an_obtained_fact_is_not_proved_while_the_obtain_stays_sorry() -> None:
    """obtain k where hk: "k < (0::nat)" sorry (t1, false); show ?thesis using hk sorry (t2).
    The obtain's rule enters only when a result is exported (Isabelle2026 obtain.ML:42-71): the
    check now finds the assumption hk the proof uses and its block's sorry (``sorry_hyp``)."""
    sess = _CheckSess({(4, "by blast"): _ans(hyps=[dict(HK, rests=["?", "?"])], prior=["an unnamed sorry"])},
                      probes={2: tir.ATOM, 4: dict(tir.ATOM, try0="by blast")}, hammer=_hammer({}))
    body = _run_job(sess, OBTAIN, OBTAIN_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] != "proved"
    assert t2["outcome"] != "proved" and t2["method"] is None
    assert "hk" in t2["rests_on"] and "hk" in t2["reason"]
    assert 'hk: "k < 0" sorry' in body["patched_text"] and "show ?thesis using hk sorry" in body["patched_text"]


def test_a1_the_obtain_s_target_proved_credits_the_proof_that_uses_its_fact() -> None:
    """i = (a): the obtain's own sorry (t1) is the target whose statement binds hk; once the job
    proved it, the proof that uses hk rests on the job's own proof."""
    sess = _CheckSess({(2, "by simp"): _ans(proves_local=[HK]),
                       (4, "by blast"): _ans(hyps=[dict(HK, rests=["?", "?"])])},
                      final={(4, "by blast"): _ans()},  # the obtain is proved in patched_text
                      probes={2: dict(tir.ATOM, try0="by simp"), 4: dict(tir.ATOM, try0="by blast")},
                      hammer=_hammer({}), reload_report=OBTAIN_PATCHED)
    body = _run_job(sess, OBTAIN, OBTAIN_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] == "proved"
    assert t2["outcome"] == "proved" and t2["depends_on"] == [t1["index"]] and t2["confirmed"] is True


def test_a1_an_instance_sorry_named_by_its_arity_blocks_the_proof() -> None:
    """SORRY3-4: the closed theorem's sort constraints are solved, so the arity of an
    ``instance … sorry`` is named (the walk's record: Scratch.arity_ab_semigroup_add_foo)."""
    text = ('instance foo :: ab_semigroup_add sorry\nlemma ti: "(x::foo) + y = y + x" sorry\n')
    cmds = [C(0, "instance", 1), C(1, "sorry", 1, 33), C(2, "lemma", 2), C(3, "sorry", 2, 34)]
    sess = _CheckSess({(2, "by simp"): _ans(proves=["ti"], rests=["arity_ab_semigroup_add_foo"])},
                      probes={0: tir.ATOM, 2: dict(tir.ATOM, try0="by simp")}, hammer=_hammer({}))
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    ti = body["results"][1]
    assert ti["outcome"] != "proved" and "arity_ab_semigroup_add_foo" in ti["rests_on"]
    assert 'lemma ti: "(x::foo) + y = y + x" sorry' in body["patched_text"]


# --- A2: the final check of patched_text --------------------------------------------------------

APPLY2 = 'lemma a: "P & Q"\n  apply (rule conjI)\n  subgoal sorry\n  sorry\nlemma c: "R" sorry\n'
APPLY2_CMDS = [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3), C(3, "sorry", 3, 11),
               C(4, "sorry", 4, 3), C(5, "lemma", 5), C(6, "sorry", 5, 15)]
APPLY2_PATCHED = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3), C(3, "sorry", 3, 11), C(4, "by", 4, 3),
    C(5, "lemma", 5), C(6, "using", 5, 15), C(7, "by", 5, 23)]}


def _uses_a(_s: Any, i: int, _g: int, _isar: bool) -> Any:
    return ({"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"]}
            if i == 5 else NONE)


def test_sorry3_1a_a_lemma_credited_by_name_but_with_another_sorry_left_is_dropped_by_the_final_check() -> None:
    """lemma a: "P & Q" apply (rule conjI) subgoal sorry (t1, never proved) sorry (t2). t2's
    proof closes lemma a (proves=a); c uses a: credited to t2 in the first pass. In patched_text
    a still rests on t1's sorry, so the final check finds a under c's proof: c is dropped."""
    sess = _CheckSess({(3, "by simp"): _ans(proves=["a"], prior=["an unnamed sorry"]),
                       (5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      final={(5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      probes={2: tir.ATOM, 3: dict(tir.ATOM, try0="by simp"), 5: tir.ATOM},
                      hammer=_uses_a, reload_report=APPLY2_PATCHED)
    body = _run_job(sess, APPLY2, APPLY2_CMDS, try0_s=1).to_dict()
    t1, t2, c = body["results"]
    assert t1["outcome"] != "proved" and t2["outcome"] == "proved" and t2["confirmed"] is True
    assert c["outcome"] != "proved" and c["method"] is None and c["confirmed"] is False
    assert "a" in c["rests_on"] and "final check" in c["reason"]
    assert 'lemma c: "R" sorry' in body["patched_text"] and "subgoal sorry" in body["patched_text"]
    assert body["final_check"]["status"] == "dropped" and body["final_check"]["loads"] == 2
    assert body["final_check"]["document_holds_patched_text"] is True
    assert (5, "using a by simp", True) in sess.checks  # checked again, in the final load's operation


def test_sorry3_1b_a_lemma_whose_host_rests_on_an_unproved_sorry_lemma_credits_nothing() -> None:
    """lemma b: "False" sorry (t0, never proved); lemma a: "P" apply (simp add: b) sorry (t1);
    c uses a. t1's own proof uses no sorry (the walk now reads the proof, not the host's prior:
    proved, Q2 (ii)); c is credited to t1 first, then dropped: a rests on b in patched_text."""
    text = 'lemma b: "False" sorry\nlemma a: "P"\n  apply (simp add: b)\n  sorry\nlemma c: "R" sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "sorry", 1, 18), C(2, "lemma", 2), C(3, "apply", 3),
            C(4, "sorry", 4, 3), C(5, "lemma", 5), C(6, "sorry", 5, 15)]
    patched = {"success": True, "commands": [
        C(0, "lemma", 1), C(1, "sorry", 1, 18), C(2, "lemma", 2), C(3, "apply", 3), C(4, "by", 4, 3),
        C(5, "lemma", 5), C(6, "using", 5, 15), C(7, "by", 5, 23)]}
    sess = _CheckSess({(3, "by simp"): _ans(proves=["a"], prior=["b"]),
                       (5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      final={(5, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      probes={0: tir.ATOM, 3: dict(tir.ATOM, try0="by simp"), 5: tir.ATOM},
                      hammer=_uses_a, reload_report=patched)
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    b, a, c = body["results"]
    assert b["outcome"] != "proved" and a["outcome"] == "proved" and a["confirmed"] is True
    assert c["outcome"] != "proved" and "a" in c["rests_on"] and c["confirmed"] is False


THREE_PATCHED = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2), C(3, "using", 2, 14), C(4, "by", 2, 22),
    C(5, "lemma", 3), C(6, "using", 3, 14), C(7, "by", 3, 22)]}


def _chain(final: Dict[Any, Dict[str, Any]], report: Optional[Dict[str, Any]] = None) -> Any:
    """a (try0, clean); b from a; c from b: both credited in the first pass."""
    return _CheckSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                       (4, "using b by simp"): _ans(proves=["c"], rests=["b"])},
                      final=final, probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                      hammer=_hammer({2: "using a by simp", 4: "using b by simp"}),
                      reload_report=report or THREE_PATCHED)


def test_a2_a_final_walk_that_disagrees_drops_the_row_and_its_dependants() -> None:
    sess = _chain({(2, "using a by simp"): _ans(rests=["x"]), (5, "using b by simp"): _ans()})
    texts: List[str] = []
    plain = sess.load_document

    def load(text: str, *a: Any, **k: Any) -> Any:
        texts.append(text)
        return plain(text, *a, **k)

    sess.load_document = load  # type: ignore[method-assign]
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    a, b, c = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is True
    assert b["outcome"] == "rests_on_sorry" and "x" in b["rests_on"] and b["method"] is None
    assert c["outcome"] == "rests_on_sorry" and "line 2" in c["reason"] and c["method"] is None
    assert "using a by simp" not in body["patched_text"] and "using b by simp" not in body["patched_text"]
    assert body["filled"] == 1
    # the second load holds neither b's proof nor c's, which rested on it (the chain drops at once)
    assert len(texts) == 2 and "using b by simp" in texts[0] and "using b by simp" not in texts[1]


def test_a2_the_final_walk_agreeing_confirms_every_row() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert [r["confirmed"] for r in body["results"]] == [True, True, True]
    assert [r["depends_on"] for r in body["results"]] == [[], [1], [3]]
    assert body["final_check"] == {"status": "confirmed", "loads": 1, "reason": None, "cause": None,
                                   "document_holds_patched_text": True,
                                   "note": "the session's document holds patched_text"}
    assert len(sess.loads) == 1


def test_a2_a_load_that_timed_out_leaves_every_row_unconfirmed() -> None:
    sess = _chain({}, report=dict(THREE_PATCHED, timed_out=True))
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    a, b, c = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is False  # its own proof rests on no sorry
    assert b["outcome"] == c["outcome"] == "rests_on_sorry"  # they rest on the job's own proofs
    assert "could not confirm" in b["reason"] and "timed out" in b["reason"]
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "timed out" in fc["reason"] and fc["loads"] == 1
    assert body["status"] == "done" and body["filled"] == 1


def test_a2_a_load_refused_in_the_strict_mode_leaves_every_row_unconfirmed() -> None:
    from server.app.errors import State, StrictRefused  # pylint: disable=import-outside-toplevel
    sess = _chain({})
    plain = sess.load_document

    def refuse(text: str, *a: Any, **k: Any) -> Any:
        plain(text, *a, **k)
        raise StrictRefused(["the strict check refused the reload (x); the document was reset"], State.RESET)

    sess.load_document = refuse  # type: ignore[method-assign]
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "strict check refused" in fc["reason"]
    assert fc["document_holds_patched_text"] is False
    assert [r["confirmed"] for r in body["results"]] == [False, False, False]


def test_a2_a_second_check_that_still_disagrees_marks_its_rows_not_confirmed() -> None:
    """The first load drops b; the second load's check (a fake that answers otherwise the second
    time) still disagrees on c: c is dropped, d (which it also checked) is not confirmed."""
    text = 'lemma a: "A" sorry\nlemma b: "B" sorry\nlemma c: "C" sorry\nlemma d: "D" sorry\n'
    cmds = tir.THREE_CMDS + [C(6, "lemma", 4), C(7, "sorry", 4, 14)]
    patched = {"success": True, "commands": THREE_PATCHED["commands"] + [
        C(8, "lemma", 4), C(9, "using", 4, 14), C(10, "by", 4, 22)]}
    sess = _CheckSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                       (4, "using a by simp"): _ans(proves=["c"], rests=["a"]),
                       (6, "using a by simp"): _ans(proves=["d"], rests=["a"])},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM, 6: tir.ATOM},
                      hammer=_hammer({2: "using a by simp", 4: "using a by simp", 6: "using a by simp"}),
                      reload_report=patched)
    answers = {2: [_ans(rests=["x"])], 5: [_ans(), _ans(rests=["y"])], 8: [_ans(), _ans()]}
    first = _CheckSess.fill_check_at_command

    def final_check(index: int, text_: str, check_s: int) -> Any:
        if not sess.pass2 or index not in answers:  # a clean row, read again (A3): its own answer
            return first(sess, index, text_, check_s)
        queue = answers[index]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    sess.fill_check_at_command = final_check  # type: ignore[method-assign]
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    a, b, c, d = body["results"]
    assert b["outcome"] == "rests_on_sorry" and c["outcome"] == "rests_on_sorry"  # first load, second
    assert d["outcome"] == "rests_on_sorry" and d["confirmed"] is False and "could not confirm" in d["reason"]
    assert a["outcome"] == "proved" and a["confirmed"] is True
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and fc["loads"] == 2 and "second check" in fc["reason"]


def _cancel_after_b(final: bool) -> Any:
    """b and c are found while the job runs; c's step is slow: the cancel waits for it."""
    import asyncio  # pylint: disable=import-outside-toplevel
    import time  # pylint: disable=import-outside-toplevel

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 4:
            time.sleep(0.3)
        return {"found": True, "subgoals": 1, "results": [f"Try this: using {'a' if i == 2 else 'b'} by simp (1 ms)"]}

    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        while not any(c[1] == 4 for c in sess.calls):
            await asyncio.sleep(0.01)
        cancelled = await mgr.cancel_job(sess.session_id, sess, final=final)
        return cancelled, job.to_dict()

    return asyncio.run(go()), sess


def test_a2_a_delete_runs_the_final_check_once_the_steps_left() -> None:
    (cancelled, body), sess = _cancel_after_b(final=True)
    assert cancelled is True and body["status"] == "cancelled"
    assert body["final_check"]["status"] == "confirmed" and len(sess.loads) == 1
    assert [r["confirmed"] for r in body["results"]] == [True, True, True]  # c's late step counts


def test_a2_a_release_or_close_does_not_load_and_leaves_the_rows_unconfirmed() -> None:
    (cancelled, body), sess = _cancel_after_b(final=False)
    assert cancelled is True and body["status"] == "cancelled" and sess.loads == []
    fc = body["final_check"]
    assert fc["status"] == "not_run" and "lease ended" in fc["reason"]
    a, b, c = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is False
    assert b["outcome"] == c["outcome"] == "rests_on_sorry" and "could not confirm" in b["reason"]


def test_a2_a_split_leaf_s_host_in_the_patched_text_is_its_subgoal() -> None:
    from server.app.services import fill_final, fill_patch, fill_splits  # pylint: disable=import-outside-toplevel
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    text = 'lemma a: "A & B & C" sorry\nlemma d: "D" sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "sorry", 1, 22), C(2, "lemma", 2), C(3, "sorry", 2, 14)]
    job = fs.FillJob(session_id="s", text=text, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(cmds))
    split, d = job.results
    leaves = [fs.TargetResult(target=fs.SorryTarget(index=10 + i, host_index=9 + i, line=2 + i,
                                                    node_line=2 + i, col=11, end_col=16, host_kind="subgoal"))
              for i in range(3)]
    leaves[0].outcome, leaves[0].replacement = "proved", "apply simp\ndone"
    leaves[2].outcome, leaves[2].replacement = "proved", "by simp"
    split.stage, split.split_k = fill_splits.STAGE_SPLIT, 3
    job.leaf_results, job.leaves_by_split = leaves, {split.target.index: leaves}
    fill_splits.finish_split(split, fill_splits.methods_of(split, leaves), None)
    d.outcome, d.replacement = "proved", "by simp"
    patched, bad = job.patched_text()
    assert patched.split("\n")[1:6] == ["subgoal apply simp", "  done", "subgoal sorry", "subgoal by simp", "done"]
    report = [C(0, "lemma", 1), C(1, "apply", 1, 22), C(2, "subgoal", 2), C(3, "apply", 2, 9), C(4, "done", 3, 3),
              C(5, "subgoal", 4), C(6, "sorry", 4, 9), C(7, "subgoal", 5), C(8, "by", 5, 9), C(9, "done", 6),
              C(10, "lemma", 7), C(11, "by", 7, 14)]
    reps = {r.target.index: r.replacement for r in job.results if r.replacement}
    lines = fill_patch.replacement_lines(job.targets, reps, bad)
    assert lines == {1: (1, True), 3: (7, True)}  # the skeleton adds five lines
    assert fill_final.host_of(job, leaves[0], report, lines) == 2
    assert fill_final.host_of(job, leaves[2], report, lines) == 7
    assert fill_final.host_of(job, d, report, lines) == 10


# --- A3: credit, and what the lemma still rests on (SORRY3-1; owner Q2 (i), (ii)) ---------------


def test_a3_a_row_whose_lemma_already_rests_on_a_sorry_names_it() -> None:
    """Q2 (ii): a's own proof uses no sorry (the walk of the proof, not of its host), so the row is
    proved, and it names what lemma a still rests on (``lemma_rests_on``: b, before the target)."""
    text = 'lemma b: "False" sorry\nlemma a: "P"\n  apply (simp add: b)\n  sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "sorry", 1, 18), C(2, "lemma", 2), C(3, "apply", 3), C(4, "sorry", 4, 3)]
    patched = {"success": True, "commands": cmds[:4] + [C(4, "by", 4, 3)]}  # read again there (A3)
    sess = _CheckSess({(3, "by simp"): _ans(proves=["a"], prior=["b"])},
                      probes={0: tir.ATOM, 3: dict(tir.ATOM, try0="by simp")}, hammer=_hammer({}),
                      reload_report=patched)
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    b, a = body["results"]
    assert b["outcome"] != "proved"
    assert a["outcome"] == "proved" and a["lemma_rests_on"] == ["b"] and a["rests_on"] == []
    assert "its lemma still rests on b" in a["reason"] and a["confirmed"] is True


def test_a3_a_check_that_cannot_tell_is_not_proved() -> None:
    """The walk cannot tell what a proof uses when its schematic host goal already rests on sorry:
    the check answers an error, and the row is not proved (Q2 (ii))."""
    text, cmds = tir.THREE, tir.THREE_CMDS
    sess = _CheckSess({(0, "by simp"): {"checked": False, "proves": [], "proves_local": [], "error": (
        "the host goal has schematic variables and already rests on sorry: the check cannot tell "
        "whether the proof itself uses a sorry")}},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM}, hammer=_hammer({}))
    a = _run_job(sess, text, cmds, try0_s=1).to_dict()["results"][0]
    assert a["outcome"] != "proved" and a["method"] is None and "cannot tell" in a["reason"]


def test_a3_m1_an_owner_whose_own_proof_was_refused_gives_no_credit() -> None:
    """The reviewer's gap test (kills M1: ``judge`` credits an owner that is not proved). a's
    proof rests on a lemma of another theory (refused for good); c rests on a: not credited, and
    not put in for the final check either (a's own target is not proved), so nothing is loaded."""
    text = 'lemma m2_false: "X" sorry\nlemma a: "A" sorry\nlemma c: "C" sorry\n'
    other = {"checked": True, "sorry": [{"name": "Other.m2_false", "short": "Other.m2_false"}],
             "sorry_local": [], "sorry_unnamed": False, "proves": [_f("a")], "proves_local": []}
    sess = _CheckSess({(2, "using m2_false by auto"): other,
                       (4, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      hammer=_hammer({2: "using m2_false by auto", 4: "using a by simp"}))
    body = _run_job(sess, text, tir.THREE_CMDS).to_dict()
    _t0, a, c = body["results"]
    assert a["outcome"] == "rests_on_sorry"
    assert c["outcome"] != "proved" and c["rests_on"] == ["a"] and c["depends_on"] == []
    assert "is not proved" in c["reason"] and "refused it" not in c["reason"]
    assert body["final_check"]["status"] == "not_needed" and sess.loads == []


def test_a3_a_new_unnamed_sorry_is_not_hidden_by_an_earlier_one() -> None:
    """SORRY3-1 (c): the host already rests on an unnamed sorry (``prior``); the proof adds
    another (an unnamed ``[simp]`` lemma): the walk names it, the row is not proved."""
    text = 'lemma a4: "(1::nat) = 2 & h 7 = 3"\n  apply (rule conjI)\n  subgoal sorry\n  sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "apply", 2), C(2, "subgoal", 3, 3), C(3, "sorry", 3, 11), C(4, "sorry", 4, 3)]
    sess = _CheckSess({(3, "by simp"): _ans(unnamed=True, prior=["an unnamed sorry"])},
                      probes={2: tir.ATOM, 3: dict(tir.ATOM, try0="by simp")}, hammer=_hammer({}))
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    assert body["results"][1]["outcome"] != "proved" and UNNAMED in body["results"][1]["rests_on"]


# --- A4 (SORRY3-3): proofs that rest only on the job's own proofs, confirmed by the final check ----

THEN = 'lemma p: "B"\nproof -\n  have "A" sorry\n  then show "B" sorry\nqed\n'
THEN_CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "sorry", 3, 12),
             C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "sorry", 4, 17), C(7, "qed", 5)]
THEN_PATCHED = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "by", 3, 12), C(4, "then", 4, 3),
    C(5, "show", 4, 8), C(6, "by", 4, 17), C(7, "qed", 5)]}


def test_sorry3_3a_an_unnamed_have_the_job_proved_then_show_is_proved_once_confirmed() -> None:
    """have "A" sorry (t1, try0 proves it); then show "B" sorry (t2): try0's proof uses `this`, an
    unnamed fact the walk names "?". i = (a): t2 is proved once the final check finds no sorry
    under it in patched_text, where t1 is proved."""
    sess = _CheckSess({(2, "by simp"): _ans(), (5, "by auto"): _ans(unnamed=True)},
                      final={(5, "by auto"): _ans()},
                      probes={2: dict(tir.ATOM, try0="by simp"), 5: dict(tir.ATOM, try0="by auto")},
                      hammer=_hammer({}), reload_report=THEN_PATCHED)
    body = _run_job(sess, THEN, THEN_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] == "proved" and t1["confirmed"] is True
    assert t2["outcome"] == "proved" and t2["method"] == "by auto" and t2["confirmed"] is True
    assert t2["stage"] == "try0" and t2["rests_on"] == [] and "final check found" in t2["reason"]
    assert "sorry" not in body["patched_text"] and body["filled"] == 2
    assert body["final_check"]["status"] == "confirmed"


def test_a4_an_unnamed_have_the_job_did_not_prove_keeps_the_row_unproved() -> None:
    sess = _CheckSess({(5, "by auto"): _ans(unnamed=True)},
                      final={(5, "by auto"): _ans(unnamed=True)},
                      probes={2: tir.ATOM, 5: dict(tir.ATOM, try0="by auto")},
                      hammer=_hammer({}), reload_report={"success": True, "commands": [
                          C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "sorry", 3, 12),
                          C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "by", 4, 17), C(7, "qed", 5)]})
    body = _run_job(sess, THEN, THEN_CMDS, try0_s=1).to_dict()
    t1, t2 = body["results"]
    assert t1["outcome"] != "proved" and t2["outcome"] != "proved" and t2["method"] is None
    assert UNNAMED in t2["rests_on"] and "refused it" in t2["reason"] and "not used" in t2["reason"]
    assert body["patched_text"] == THEN and t2["confirmed"] is False


def test_sorry3_3b_a_lemma_whose_inner_targets_are_all_proved_credits_its_user() -> None:
    """lemma a: proof - have h: "A" sorry (t1); show ?thesis using h sorry (t2) qed; lemma c (t3)
    from a. No check answers proves=a (closing t2's host with sorry does not end the lemma), so the
    first pass cannot credit c; the final check, with t1 and t2 proved, finds no sorry under it."""
    text = ('lemma a: "A"\nproof -\n  have h: "A" sorry\n  show ?thesis using h sorry\nqed\n'
            'lemma c: "C" sorry\n')
    cmds = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "sorry", 3, 15),
            C(4, "show", 4, 3), C(5, "sorry", 4, 25), C(6, "qed", 5), C(7, "lemma", 6), C(8, "sorry", 6, 15)]
    patched = {"success": True, "commands": [
        C(0, "lemma", 1), C(1, "proof", 2), C(2, "have", 3, 3), C(3, "by", 3, 15), C(4, "show", 4, 3),
        C(5, "by", 4, 25), C(6, "qed", 5), C(7, "lemma", 6), C(8, "using", 6, 15), C(9, "by", 6, 23)]}
    hkey = {"name": "h", "key": "cmd:2;offset:8;end_offset:9"}
    sess = _CheckSess({(2, "by simp"): _ans(proves_local=[hkey]),
                       (4, "by simp"): _ans(sorry_local=[hkey]),
                       (7, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      final={(4, "by simp"): _ans(), (7, "using a by simp"): _ans(proves=["c"])},
                      probes={2: dict(tir.ATOM, try0="by simp"), 4: dict(tir.ATOM, try0="by simp"),
                              7: tir.ATOM},
                      hammer=_hammer({7: "using a by simp"}), reload_report=patched)
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    t1, t2, c = body["results"]
    assert t1["outcome"] == "proved" and t2["outcome"] == "proved" and t2["depends_on"] == [3]
    assert c["outcome"] == "proved" and c["confirmed"] is True and c["method"] == "using a by simp"
    assert "sorry" not in body["patched_text"]


def test_a4_a_calculation_chain_from_a_proved_have_is_proved_once_confirmed() -> None:
    """moreover … ultimately: the chain is a ``calculation`` fact with no binding place, which no
    target can own; the final check decides (SORRY3-3 (b))."""
    calc = {"name": "calculation", "key": ""}
    sess = _CheckSess({(2, "by simp"): _ans(), (5, "by auto"): _ans(sorry_local=[calc])},
                      final={(5, "by auto"): _ans()},
                      probes={2: dict(tir.ATOM, try0="by simp"), 5: dict(tir.ATOM, try0="by auto")},
                      hammer=_hammer({}), reload_report=THEN_PATCHED)
    body = _run_job(sess, THEN, THEN_CMDS, try0_s=1).to_dict()
    assert [r["outcome"] for r in body["results"]] == ["proved", "proved"]
    assert body["results"][1]["confirmed"] is True


# --- A6: the re-audit's surviving mutants M6, M11, M14 -------------------------------------------


def test_a6_m6_a_replacement_other_than_the_text_its_check_accepted_is_not_used() -> None:
    """``run_target``'s last word (``fill_checks.accept``): a composed replacement is used only when
    it is exactly the text the step's check accepted (kills M6: ``accept`` ignores the text)."""
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    row = job.results[0]
    assert fill_checks.accept(job, row, "apply simp\napply auto\ndone", "apply simp\ndone", "sledgehammer") is False
    assert row.outcome == "error" and "could not be checked" in row.reason
    assert fill_checks.accept(job, row, "by simp", None, "sledgehammer") is False
    other = job.results[1]
    assert fill_checks.accept(job, other, "by simp", "by simp", "sledgehammer") is True


def test_a6_m11_a_late_step_whose_check_ran_on_another_text_is_not_used() -> None:
    """J1's late step (``fill_results.late_step``): its proof is the row's only when its check
    ran on that very replacement (kills M11: the ``checked == rep`` guard dropped)."""
    import concurrent.futures  # pylint: disable=import-outside-toplevel
    from server.app.services import fill_results  # pylint: disable=import-outside-toplevel
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    fut: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut.set_result(({"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"],
                     "check": _ans(), "check_text": "by blast"}, None))
    fill_results.late_step(job, job.targets[0], 1, False, fut)
    row = job.results[0]
    assert row.outcome != "proved" and row.replacement is None and "answered" in str(row.reason)
    fut2: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut2.set_result(({"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"],
                      "check": _ans(), "check_text": "by simp"}, None))
    fill_results.late_step(job, job.targets[1], 1, False, fut2)
    assert job.results[1].outcome == "proved" and job.results[1].replacement == "by simp"


def test_a6_m14_an_owner_whose_check_could_not_run_still_owns_its_lemma() -> None:
    """The names a target's statement stores are kept from a check that could not run too (Scala
    reads them before the walk): c rests on a, whose own target is known and not proved, so c is
    not put in for the final check and nothing is loaded (kills M14: ``proves`` only when the
    check ran)."""
    text = 'lemma m2_false: "X" sorry\nlemma a: "A" sorry\nlemma c: "C" sorry\n'
    failed = {"checked": False, "error": "Timeout after 10.0s", "proves": [_f("a")], "proves_local": []}
    sess = _CheckSess({(2, "by auto"): failed, (4, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      hammer=_hammer({2: "by auto", 4: "using a by simp"}))
    body = _run_job(sess, text, tir.THREE_CMDS).to_dict()
    _t0, a, c = body["results"]
    assert a["outcome"] == "error" and "could not be checked" in a["reason"]
    assert c["outcome"] != "proved" and "is not proved" in c["reason"]
    assert sess.loads == [] and body["final_check"]["status"] == "not_needed"


def test_a2_the_status_says_the_final_check_runs_while_it_loads() -> None:
    import asyncio  # pylint: disable=import-outside-toplevel
    import time  # pylint: disable=import-outside-toplevel
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.load_document

    def slow(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        return plain(text, *a, **k)

    sess.load_document = slow  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        seen = []
        while job.status not in ("done", "cancelled", "error"):
            seen.append((job.to_dict()["final_check"] or {}).get("status"))
            await asyncio.sleep(0.02)
        return seen, job.to_dict()

    seen, body = asyncio.run(go())
    assert "running" in seen and body["final_check"]["status"] == "confirmed"
