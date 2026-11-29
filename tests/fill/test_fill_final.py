"""The fill job's final load (``fill/fill_final.py``): ``patched_text`` loaded once when the job ends;
its rows confirmed or dropped."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from server.app.fill import fill_final
from server.app.sorry_check import fill_checks
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_row_model import NONE, Sess, clean, hammer, run_job, sorried
from tests.fill.test_fill_row_model import cmd as rcmd
from tests.fill.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.sorry_check.test_fill_lemmas import FINAL, TWO, TWO_CMDS  # noqa: E402

# The seventh round, item 10 (END8-5): the reviewer's V2 and V9 (``SP/r8audit_END/test_r8_end.py``),
# which kill two mutants every earlier test let live: C1-m4 (the reaper's pre-cancel re-check
# without the activity time) and C3-m5 (``job.final_loads`` never counted).


def test_v9_a_final_load_that_raises_counts_its_load() -> None:
    """``job.final_loads`` feeds the discard record's ``loads`` (FILLEND7-3, via ``provisional``) and
    the generic error path's ``loads``. The builder's FILLEND7-3 test sets ``final_loads`` by hand,
    so a mutant that never counts (C3-m5) passes every test. Here a real final load raises."""
    from tests.fill import test_fill_isolation as tir  # pylint: disable=import-outside-toplevel
    from tests.fill import test_fill_row_model as a3  # pylint: disable=import-outside-toplevel
    from tests.fill import test_fill_split_cuts as c3  # pylint: disable=import-outside-toplevel

    class Boom(a3.Sess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            raise RuntimeError("boom: the gateway failed mid-load")

    job, _t, _leaves = c3._split_job()  # pylint: disable=protected-access
    asyncio.run(fill_final.run(tir._FMgr().fill, job, Boom({}, [])))  # pylint: disable=protected-access
    print("\nV9 final_check:", job.final_check, "| final_loads:", job.final_loads)
    assert job.final_check["loads"] == 1  # type: ignore[index]


# The seventh round (round 2): the replacement round's re-audit findings, fixed test first
# (`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
# build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`).

# ---- item 10, END8-4: a close's own answer says the closed session's document holds no patched_text --


def test_a_closes_answer_says_its_document_holds_no_patched_text() -> None:
    from server.app.api.v1.routes import sessions  # pylint: disable=import-outside-toplevel

    told = {
        "fill_job": {
            "status": "done",
            "final_check": {
                "status": "confirmed",
                "document_holds_patched_text": True,
                "note": "the session's document holds patched_text",
            },
        },
        "note": sessions.FILL_CANCELLED_NOTE,
    }
    out = sessions.closed_answer(told)
    fc = out["fill_job"]["final_check"]
    assert fc["document_holds_patched_text"] is False and "closed" in fc["note"]
    assert sessions.closed_answer({}) == {}


def test_f9_a_kept_proof_the_report_does_not_cover_is_kept_not_confirmed() -> None:
    final = {
        "success": True,
        "commands": [rcmd(0, "lemma", 1), rcmd(2, "lemma", 2), rcmd(3, "sorry", 2, 14)],
    }
    sess = Sess({(0, "by simp"): clean()}, [final], hammer=hammer({0: "by simp"}))
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "holds no command" in fc["reason"], fc
    (a, _b) = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is None and "by simp" in body["patched_text"]


# The fill job's final load and its shared fakes (the second fix round's A2, kept under design A of
# the replacement round; owner, 2026-11-24, "Adapte A").
#
# The fakes answer each check as CONTRACT §1 says the backend does (``_ans``): ``skip_proof`` when the
# found proof's own theorem rests on a sorried theorem (``rests_on`` names them). A row's verdict is
# its step's; the final load of ``patched_text`` only says whether Isabelle accepts each kept proof
# where it now stands (``confirmed``). The second fix round's tests of the rules design A removed
# (credit by name, candidates, ``lemma_rests_on``, the final re-read, the obtain refusal by row) went
# with those rules.

C = tir._cmd  # pylint: disable=protected-access


def _ans(rests: Sequence[str] = (), oracles: Sequence[str] = ()) -> Dict[str, Any]:
    """The check's answer (CONTRACT §1): ``rests`` the sorried theorems the proof's own theorem
    rests on (none: clean); ``oracles`` any other oracle."""
    skip = bool(rests)
    return {
        "checked": True,
        "skip_proof": skip,
        "oracles": (["skip_proof"] if skip else []) + list(oracles),
        "rests_on": list(rests),
        "error": None,
    }


def test_an_instance_sorry_named_by_its_arity_blocks_the_proof() -> None:
    """SORRY3-4: the found proof's own theorem rests on the arity of an ``instance … sorry``."""
    text = 'instance foo :: ab_semigroup_add sorry\nlemma ti: "(x::foo) + y = y + x" sorry\n'
    cmds = [C(0, "instance", 1), C(1, "sorry", 1, 33), C(2, "lemma", 2), C(3, "sorry", 2, 34)]
    sess = _CheckSess(
        {(2, "by simp"): _ans(rests=["arity_ab_semigroup_add_foo"])},
        probes={0: tir.ATOM, 2: dict(tir.ATOM, try0="by simp")},
        hammer=_hammer({}),
    )
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    ti = body["results"][1]
    assert ti["outcome"] != "proved" and "arity_ab_semigroup_add_foo" in ti["rests_on"]
    assert 'lemma ti: "(x::foo) + y = y + x" sorry' in body["patched_text"]


# --- the final load of patched_text ----------------------------------------------------------------

THREE_PATCHED = {
    "success": True,
    "commands": [
        C(0, "lemma", 1),
        C(1, "by", 1, 14),
        C(2, "lemma", 2),
        C(3, "using", 2, 14),
        C(4, "by", 2, 22),
        C(5, "lemma", 3),
        C(6, "using", 3, 14),
        C(7, "by", 3, 22),
    ],
}


def _chain(report: Optional[Dict[str, Any]] = None) -> Any:
    """Three proved rows: a by try0 (``by simp``), b and c by sledgehammer (``using a by simp``,
    ``using b by simp``); each proof's own theorem rests on no oracle (a fake: the labels only
    place the commands of ``THREE_PATCHED``, the final load's report)."""
    return _CheckSess(
        {(0, "by simp"): _ans(), (2, "using a by simp"): _ans(), (4, "using b by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=_hammer({2: "using a by simp", 4: "using b by simp"}),
        reload_report=report or THREE_PATCHED,
    )


def _failed(
    report: Dict[str, Any], *indices: int, why: str = "Failed to finish proof"
) -> Dict[str, Any]:
    """``report`` with the commands at ``indices`` failed, Isabelle's ``why`` on each."""
    return dict(
        report,
        commands=[
            dict(c, status="failed", messages=[{"sev": "error", "text": why}])
            if c["i"] in indices
            else c
            for c in report["commands"]
        ],
    )


def test_a2_a_final_load_that_accepts_every_proof_confirms_every_row() -> None:
    sess = _chain()
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert [r["confirmed"] for r in body["results"]] == [True, True, True]
    assert body["final_check"] == {
        "status": "confirmed",
        "loads": 1,
        "reason": None,
        "cause": None,
        "document_holds_patched_text": True,
        "note": "the session's document holds patched_text",
    }
    assert len(sess.loads) == 1


def test_a2_a_load_that_timed_out_confirms_nothing() -> None:
    sess = _chain(report=dict(THREE_PATCHED, timed_out=True))
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert [(r["outcome"], r["confirmed"]) for r in body["results"]] == [("proved", None)] * 3
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "timed out" in fc["reason"] and fc["loads"] == 1
    assert fc["cause"] == "load_failed" and body["status"] == "done" and body["filled"] == 3


def test_a2_a_load_refused_in_the_strict_mode_confirms_nothing() -> None:
    from server.app.errors import State, StrictRefused  # pylint: disable=import-outside-toplevel

    sess = _chain()
    plain = sess.load_document

    def refuse(text: str, *a: Any, **k: Any) -> Any:
        plain(text, *a, **k)
        raise StrictRefused(
            ["the strict check refused the reload (x); the document was reset"], State.RESET
        )

    sess.load_document = refuse  # type: ignore[method-assign]
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "strict check refused" in fc["reason"]
    assert fc["document_holds_patched_text"] is False
    assert [r["confirmed"] for r in body["results"]] == [None, None, None]


def test_a2_a_second_load_that_still_rejects_drops_that_proof_too() -> None:
    """The first load rejects b's proof; the second (b back to ``sorry``) rejects c's: both leave
    patched_text, ``final_check`` says ``second_check``, and a stays confirmed."""
    sess = _chain()
    loads = [_failed(THREE_PATCHED, 4), _failed(THREE_PATCHED, 7, why="Timeout after 5.0s")]
    plain = sess.load_document

    def load(text: str, *a: Any, **k: Any) -> Any:
        out = plain(text, *a, **k)
        sess.last_chunk_report = {"report": loads[min(len(sess.loads), 2) - 1]}
        return out

    sess.load_document = load  # type: ignore[method-assign]
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    a, b, c = body["results"]
    assert (a["outcome"], a["confirmed"]) == ("proved", True)
    assert (b["outcome"], b["confirmed"]) == ("error", False) and "Failed to finish proof" in b[
        "reason"
    ]
    assert (c["outcome"], c["confirmed"]) == ("error", False) and "Timeout after 5.0s" in c[
        "reason"
    ]
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and fc["loads"] == 2 and fc["cause"] == "second_check"
    assert body["patched_text"] == 'lemma a: "A" by simp\nlemma b: "B" sorry\nlemma c: "C" sorry\n'


def _cancel_after_b(final: bool) -> Any:
    """b and c are found while the job runs; c's step is slow: the cancel waits for it."""
    import asyncio  # pylint: disable=import-outside-toplevel
    import time  # pylint: disable=import-outside-toplevel

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 4:
            time.sleep(0.3)
        return {
            "found": True,
            "subgoals": 1,
            "results": [f"Try this: using {'a' if i == 2 else 'b'} by simp (1 ms)"],
        }

    sess = _chain()
    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        while not any(c[1] == 4 for c in sess.calls):
            await asyncio.sleep(0.01)
        cancelled = await mgr.fill.cancel_job(sess.session_id, sess, final=final)
        return cancelled, job.to_dict()

    return asyncio.run(go()), sess


def test_a2_a_delete_runs_the_final_load_once_the_steps_left() -> None:
    (cancelled, body), sess = _cancel_after_b(final=True)
    assert cancelled is True and body["status"] == "cancelled"
    assert body["final_check"]["status"] == "confirmed" and len(sess.loads) == 1
    assert [r["confirmed"] for r in body["results"]] == [True, True, True]  # c's late step counts


def test_a2_a_release_or_close_does_not_load_and_confirms_nothing() -> None:
    (cancelled, body), sess = _cancel_after_b(final=False)
    assert cancelled is True and body["status"] == "cancelled" and sess.loads == []
    fc = body["final_check"]
    assert fc["status"] == "not_run" and "lease ended" in fc["reason"] and fc["cause"] == "release"
    assert [(r["outcome"], r["confirmed"]) for r in body["results"]] == [("proved", None)] * 3


def test_a2_where_each_proof_stands_in_the_patched_text() -> None:
    """A split's leaves stand on the lines of their ``subgoal`` (a two-line leaf moves the next one
    down); a target's proof from its ``sorry``'s column to the end of its replacement."""
    from server.app.fill import fill_final, fill_patch, fill_splits  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel

    text = 'lemma a: "A & B & C" sorry\nlemma d: "D" sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "sorry", 1, 22), C(2, "lemma", 2), C(3, "sorry", 2, 14)]
    job = fs.FillJob(
        session_id="s",
        text=text,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(cmds),
    )
    split, d = job.results
    leaves = [
        fs.TargetResult(
            target=fs.SorryTarget(
                index=10 + i,
                host_index=9 + i,
                line=2 + i,
                node_line=2 + i,
                col=11,
                end_col=16,
                host_kind="subgoal",
            )
        )
        for i in range(3)
    ]
    leaves[0].outcome, leaves[0].replacement = "proved", "apply simp\ndone"
    leaves[2].outcome, leaves[2].replacement = "proved", "by simp"
    split.stage, split.split_k = fill_splits.STAGE_SPLIT, 3
    job.leaf_results, job.leaves_by_split = leaves, {split.target.index: leaves}
    fill_splits.finish_split(split, fill_splits.methods_of(split, leaves), None)
    d.outcome, d.replacement = "proved", "by simp"
    patched, bad = job.patched_text()
    assert patched.split("\n")[1:6] == [
        "subgoal apply simp",
        "  done",
        "subgoal sorry",
        "subgoal by simp",
        "done",
    ]
    reps = {r.target.index: r.replacement for r in job.results if r.replacement}
    starts = fill_patch.replacement_lines(job.targets, reps, bad)
    assert starts == {1: (1, True), 3: (7, True)}  # the skeleton adds five lines
    lines = patched.split("\n")
    assert fill_final.span_of(job, leaves[0], starts, lines) == ((2, 1), (4, 1))
    assert fill_final.span_of(job, leaves[2], starts, lines) == ((5, 1), (6, 1))
    assert fill_final.span_of(job, split, starts, lines) == ((1, 22), (6, 5))
    assert fill_final.span_of(job, d, starts, lines) == ((7, 14), (7, 21))
    plan = fill_final.plan_of(job)
    assert [r for r, _s in plan.rows] == [split, d, leaves[0], leaves[2]]


# --- the re-audit's surviving mutants M6, M11 ------------------------------------------------------


def test_a6_m6_a_replacement_other_than_the_text_its_check_accepted_is_not_used() -> None:
    """``run_target``'s last word (``fill_checks.accept``): a composed replacement is used only when
    it is exactly the text the step's check accepted (kills M6: ``accept`` ignores the text)."""
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel

    job = fs.FillJob(
        session_id="s",
        text=tir.THREE,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(tir.THREE_CMDS),
    )
    row = job.results[0]
    assert (
        fill_checks.accept(row, "apply simp\napply auto\ndone", "apply simp\ndone", "sledgehammer")
        is False
    )
    assert row.outcome == "error" and "could not be checked" in row.reason
    assert fill_checks.accept(row, "by simp", None, "sledgehammer") is False
    other = job.results[1]
    assert fill_checks.accept(other, "by simp", "by simp", "sledgehammer") is True


def test_a6_m11_a_late_step_whose_check_ran_on_another_text_is_not_used() -> None:
    """J1's late step (``fill_results.late_step``): its proof is the row's only when its check
    ran on that very replacement (kills M11: the ``checked == rep`` guard dropped)."""
    import concurrent.futures  # pylint: disable=import-outside-toplevel

    from server.app.fill import fill_results  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel

    job = fs.FillJob(
        session_id="s",
        text=tir.THREE,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(tir.THREE_CMDS),
    )
    fut: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut.set_result(
        (
            {
                "found": True,
                "subgoals": 1,
                "results": ["Try this: by simp (1 ms)"],
                "check": _ans(),
                "check_text": "by blast",
            },
            None,
        )
    )
    fill_results.late_step(job, job.targets[0], 1, False, fut)
    row = job.results[0]
    assert row.outcome != "proved" and row.replacement is None and "answered" in str(row.reason)
    fut2: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut2.set_result(
        (
            {
                "found": True,
                "subgoals": 1,
                "results": ["Try this: by simp (1 ms)"],
                "check": _ans(),
                "check_text": "by simp",
            },
            None,
        )
    )
    fill_results.late_step(job, job.targets[1], 1, False, fut2)
    assert job.results[1].outcome == "proved" and job.results[1].replacement == "by simp"


def test_a2_the_status_says_the_final_load_runs_while_it_loads() -> None:
    import asyncio  # pylint: disable=import-outside-toplevel
    import time  # pylint: disable=import-outside-toplevel

    sess = _chain()
    plain = sess.load_document

    def slow(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        return plain(text, *a, **k)

    sess.load_document = slow  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        seen: List[Any] = []
        while job.status not in ("done", "cancelled", "error"):
            seen.append((job.to_dict()["final_check"] or {}).get("status"))
            await asyncio.sleep(0.02)
        return seen, job.to_dict()

    seen, body = asyncio.run(go())
    assert "running" in seen and body["final_check"]["status"] == "confirmed"


# Second fix round, where A2 meets MCP-4: the final check loads ``patched_text`` in the job's own
# session, so from that load on the document is not the submitted text. The status says ``pass`` 2
# from then on, as from the split pass's reload (round 2 fixes D1, MCP-4): the LSP MCP shows a read
# of the file's session only while ``pass`` is 1 before and after it, so a read during the final
# check would otherwise show ``patched_text``'s state as the file's.


def test_the_status_says_pass_2_from_the_final_checks_load_on() -> None:
    sess = _chain()
    plain = sess.load_document

    def slow(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        return plain(text, *a, **k)

    sess.load_document = slow  # type: ignore[method-assign]

    async def go() -> Tuple[List[Tuple[Any, Any]], Any]:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        seen = []
        while job.status not in ("done", "cancelled", "error"):
            body = job.to_dict()
            seen.append(((body["final_check"] or {}).get("status"), body["pass"]))
            await asyncio.sleep(0.02)
        return seen, job.to_dict()

    seen, body = asyncio.run(go())
    during = [p for status, p in seen if status == "running"]
    assert during and set(during) == {2}, seen  # the session holds patched_text, not the text
    assert body["final_check"]["status"] == "confirmed" and body["pass"] == 2  # it still does
