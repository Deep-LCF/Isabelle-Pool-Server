"""A cut final load confirms nothing on a text it changed (fifth fix round A3, FILL6-1; owner,
2026-11-24, Q3 = (a)).

The reviewer's scratch tests (``r6audit_FILL/test_fill_r6.py`` ``test_fill6_1…``) showed
``_cut_short`` confirming a candidate whose lemma the same cut put back to ``sorry``: the split's
leaves were cut (A5) and dropped (A1), the split reverted, and the candidate, checked before them,
read ``proved``, ``confirmed: true`` while ``patched_text`` held ``lemma s: … sorry``.

Now (owner Q3 (a)): the rows a cut load checked stay confirmed only when the cut put no proof back
to ``sorry``. Otherwise every row that rests on the job's own proofs (a waiting row, a candidate)
is not proved, as when a second check disagrees; a row that uses no proof of the job keeps
``proved``. A fake clock: every check of the final load takes 0.7 s.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Tuple

from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer
from tests.test_fill_sorry_fix2 import _ans
from tests.test_isolation_round import FakeClock

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}

# lemma s: "C & D" sorry   t0 (index 1, host 0): hammer fails, conj -> split into 2 leaves
# lemma r: "R" sorry       t1 (index 3, host 2): hammer `using s by simp`; its check finds s's
#                          sorry, a target of this job -> a candidate (A4)
TEXT = 'lemma s: "C & D" sorry\nlemma r: "R" sorry\n'
CMDS = [C(0, "lemma", 1), C(1, "sorry", 1, 18), C(2, "lemma", 2), C(3, "sorry", 2, 14)]
PASS2 = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "apply", 1, 18), C(2, "subgoal", 2), C(3, "sorry", 2, 9),
    C(4, "subgoal", 3), C(5, "sorry", 3, 9), C(6, "done", 4), C(7, "lemma", 5), C(8, "sorry", 5, 14)]}
FINAL = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "apply", 1, 18), C(2, "subgoal", 2), C(3, "by", 2, 9),
    C(4, "subgoal", 3), C(5, "by", 3, 9), C(6, "done", 4), C(7, "lemma", 5), C(8, "using", 5, 14),
    C(9, "by", 5, 22)]}


def _timed(sess: Any, clock: FakeClock, final: Dict[str, Any], times: List[Tuple[int, str, float]],
           per_check_s: float = 0.7) -> None:
    """Every check of the final load (the second load on) takes ``per_check_s``; that load's report
    is ``final``."""
    plain_check, plain_load = sess.fill_check_at_command, sess.load_document

    def check(index: int, text: str, check_s: int) -> Any:
        if len(sess.loads) >= 2:
            times.append((index, text, clock.time()))
            clock.advance(per_check_s)
        return plain_check(index, text, check_s)

    def load(text: str, *a: Any, **k: Any) -> Any:
        out = plain_load(text, *a, **k)
        if len(sess.loads) >= 2:
            sess.last_chunk_report = {"report": final}
        return out

    sess.fill_check_at_command = check
    sess.load_document = load


def _go(clock: FakeClock, sess: Any, text: str, cmds: List[Dict[str, Any]], max_total_s: float) -> Any:
    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, text, cmds, try0_s=1, split=True,  # pylint: disable=protected-access
                                    max_total_s=max_total_s))
        while job.status not in TERMINAL:
            await asyncio.sleep(0.02)
        return job

    return asyncio.run(go())


def _run(max_total_s: float) -> Tuple[Any, List[Tuple[int, str, float]]]:
    clock = FakeClock()
    times: List[Tuple[int, str, float]] = []
    with clock:
        def hammer(s: Any, i: int, _g: int, _isar: bool) -> Any:
            if not s.pass2 and i == 2:
                return {"found": True, "subgoals": 1, "results": ["Try this: using s by simp (1 ms)"]}
            if s.pass2 and i in (2, 4):  # the leaves
                return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
            return NONE

        sess = _CheckSess({(2, "using s by simp"): _ans(proves=["r"], rests=["s"])},
                          final={(2, "by simp"): _ans(), (4, "by simp"): _ans(),
                                 (7, "using s by simp"): _ans(proves=["r"])},
                          probes={0: tir.CONJ, 2: tir.ATOM}, hammer=hammer, reload_report=PASS2)
        _timed(sess, clock, FINAL, times)
        job = _go(clock, sess, TEXT, CMDS, max_total_s)
    return job, times


def _rows(body: Dict[str, Any]) -> List[Any]:
    return [(r["line"], r["outcome"], r["method"], r["depends_on"], r["confirmed"]) for r in body["results"]]


def test_fill6_1_control_no_cut_everything_confirmed() -> None:
    job, times = _run(60.0)
    body = job.to_dict()
    s, r = body["results"]
    assert len(times) == 3 and body["final_check"]["status"] == "confirmed"
    assert (r["outcome"], r["confirmed"]) == ("proved", True)
    assert s["outcome"] == "proved" and s["confirmed"] is True
    assert "subgoal by simp" in body["patched_text"] and "using s by simp" in body["patched_text"]


def test_fill6_1_a_cut_that_reverts_a_split_confirms_no_candidate_on_it() -> None:
    """max_total_s 0.5: the candidate r is checked (0.0); the leaves' re-reads are cut (A5), dropped
    (A1) and the split reverts to sorry. r rests on the job's own proof of s, which the cut put
    back to sorry: r is not proved, and patched_text holds no proof resting on a sorry."""
    job, times = _run(0.5)
    body = job.to_dict()
    s, r = body["results"]
    assert [(i, t) for i, t, _ in times] == [(7, "using s by simp")]  # the leaves were cut
    assert body["final_check"]["status"] == "not_confirmed" and body["final_check"]["cause"] == "max_total_s"
    assert r["outcome"] == "rests_on_sorry" and r["method"] is None and r["confirmed"] is False
    assert "max_total_s" in r["reason"]
    assert s["outcome"] != "proved" and s["method"] is None
    assert body["patched_text"] == TEXT
    assert body["filled"] == 0


# lemma b: "B" sorry       t0: try0 `by simp`, clean
# lemma a: "A" sorry       t1: `using b by simp`, depends_on [t0]: waits for the final check
# lemma s: "C & D" sorry   t2: split; its leaves are found while t1 waits: depends_on [t1]
# lemma r: "R" sorry       t3: `using s by simp` -> a candidate
TEXT_B = 'lemma b: "B" sorry\nlemma a: "A" sorry\nlemma s: "C & D" sorry\nlemma r: "R" sorry\n'
CMDS_B = [C(0, "lemma", 1), C(1, "sorry", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 14),
          C(4, "lemma", 3), C(5, "sorry", 3, 18), C(6, "lemma", 4), C(7, "sorry", 4, 14)]
PASS2_B = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2), C(3, "using", 2, 14), C(4, "by", 2, 22),
    C(5, "lemma", 3), C(6, "apply", 3, 18), C(7, "subgoal", 4), C(8, "sorry", 4, 9),
    C(9, "subgoal", 5), C(10, "sorry", 5, 9), C(11, "done", 6), C(12, "lemma", 7), C(13, "sorry", 7, 14)]}
FINAL_B = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2), C(3, "using", 2, 14), C(4, "by", 2, 22),
    C(5, "lemma", 3), C(6, "apply", 3, 18), C(7, "subgoal", 4), C(8, "by", 4, 9),
    C(9, "subgoal", 5), C(10, "by", 5, 9), C(11, "done", 6), C(12, "lemma", 7), C(13, "using", 7, 14),
    C(14, "by", 7, 22)]}


def _run_b(max_total_s: float) -> Tuple[Any, List[Tuple[int, str, float]]]:
    clock = FakeClock()
    times: List[Tuple[int, str, float]] = []
    with clock:
        def hammer(s: Any, i: int, _g: int, _isar: bool) -> Any:
            if not s.pass2 and i == 2:
                return {"found": True, "subgoals": 1, "results": ["Try this: using b by simp (1 ms)"]}
            if not s.pass2 and i == 6:
                return {"found": True, "subgoals": 1, "results": ["Try this: using s by simp (1 ms)"]}
            if s.pass2 and i in (7, 9):
                return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
            return NONE

        sess = _CheckSess({(0, "by simp"): _ans(proves=["b"]),
                           (2, "using b by simp"): _ans(proves=["a"], rests=["b"]),
                           (6, "using s by simp"): _ans(proves=["r"], rests=["s"])},
                          final={(7, "by simp"): _ans(), (9, "by simp"): _ans(),
                                 (2, "using b by simp"): _ans(proves=["a"]),
                                 (12, "using s by simp"): _ans(proves=["r"]),
                                 (0, "by simp"): _ans(proves=["b"])},
                          probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.CONJ, 6: tir.ATOM},
                          hammer=hammer, reload_report=PASS2_B)
        _timed(sess, clock, FINAL_B, times)
        job = _go(clock, sess, TEXT_B, CMDS_B, max_total_s)
    return job, times


def test_fill6_1b_cut_waiting_leaves_leave_no_row_on_the_jobs_proofs_proved() -> None:
    """max_total_s 1.0: a (0.0) and the candidate r (0.7) are checked; the waiting leaves (1.4) and
    b's re-read are cut. The leaves are not proved (they waited), the split reverts: a and r, which
    rest on the job's own proofs, are not proved either; b, which uses none, keeps its proof."""
    job, times = _run_b(1.0)
    body = job.to_dict()
    b, a, s, r = body["results"]
    assert job.pass2_waits == [a["index"]]
    assert [(i, t) for i, t, _ in times] == [(2, "using b by simp"), (12, "using s by simp")]
    assert (a["outcome"], a["confirmed"]) == ("rests_on_sorry", False) and a["method"] is None
    assert (r["outcome"], r["confirmed"]) == ("rests_on_sorry", False) and r["method"] is None
    assert (b["outcome"], b["method"], b["confirmed"]) == ("proved", "by simp", False)
    assert s["method"] is None
    assert body["patched_text"] == TEXT_B.replace('lemma b: "B" sorry', 'lemma b: "B" by simp')
    assert body["final_check"]["cause"] == "max_total_s"


def test_fill6_1b_control_a_cut_that_changes_no_proof_keeps_the_rows_it_checked() -> None:
    """The cut keeps a's and r's confirmation when it put no proof back to sorry: a budget that
    reaches the leaves' checks but not b's re-read (a clean row keeps its proof)."""
    job, times = _run_b(2.2)
    body = job.to_dict()
    b, a, _s, r = body["results"]
    assert [t for _i, t, _ in times][-1] == "by simp" and len(times) == 4  # b's re-read was cut
    assert (a["outcome"], a["confirmed"]) == ("proved", True)
    assert (r["outcome"], r["confirmed"]) == ("proved", True)
    assert (b["outcome"], b["confirmed"]) == ("proved", False)
    assert body["final_check"]["cause"] == "max_total_s"


def test_fill6_1c_the_lsp_is_not_told_to_write_a_proof_resting_on_sorry() -> None:
    """The LSP MCP's reading of the cut job's body (join): nothing was filled, so it does not
    advise writing patched_text as a finished fill (the reviewer saw "Write patched_text to the
    file, then verify …" with r on a sorry lemma)."""
    import pytest  # pylint: disable=import-outside-toplevel
    pytest.importorskip("mcp")
    from mcp_servers.lsp.fill_tools import shape  # pylint: disable=import-outside-toplevel
    job, _times = _run(0.5)
    out = shape(job.to_dict(), continuing=False)
    assert out["filled"] == 0 and out["patched_text"] == TEXT
    assert not any(a.startswith("Write patched_text to the file, then verify") for a in out["advice"])


# lemma a: "A" sorry   try0 `by simp`, clean
# lemma d: "D" sorry   try0 `by simp`, clean
# lemma b: "B" sorry   `using a by simp`, depends_on [a]: waits
TEXT_C = 'lemma a: "A" sorry\nlemma d: "D" sorry\nlemma b: "B" sorry\n'
CMDS_C = [C(0, "lemma", 1), C(1, "sorry", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 14),
          C(4, "lemma", 3), C(5, "sorry", 3, 14)]
FINAL_C = {"success": True, "commands": [
    C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2), C(3, "by", 2, 14), C(4, "lemma", 3),
    C(5, "using", 3, 14), C(6, "by", 3, 22)]}


def test_a3_a_clean_row_checked_before_a_cut_that_changed_the_text_keeps_its_confirmation() -> None:
    """max_total_s 1.0: b (0.0) is refused (it rests on x in patched_text), a's re-read (0.7) finds
    no sorry, d's (1.4) is cut. The load took b's proof out, so no row resting on the job's own
    proofs could stand; a uses none: it keeps ``proved`` with ``confirmed: true``."""
    clock = FakeClock()
    times: List[Tuple[int, str]] = []
    with clock:
        sess = _CheckSess({(0, "by simp"): _ans(proves=["a"]), (2, "by simp"): _ans(proves=["d"]),
                           (4, "using a by simp"): _ans(proves=["b"], rests=["a"])},
                          final={(4, "using a by simp"): _ans(rests=["x"]), (0, "by simp"): _ans(proves=["a"]),
                                 (2, "by simp"): _ans(proves=["d"])},
                          probes={0: dict(tir.ATOM, try0="by simp"), 2: dict(tir.ATOM, try0="by simp"),
                                  4: tir.ATOM},
                          hammer=_hammer({4: "using a by simp"}), reload_report=FINAL_C)
        plain = sess.fill_check_at_command

        def check(index: int, text: str, check_s: int) -> Any:
            if sess.pass2:
                times.append((index, text))
                clock.advance(0.7)
            return plain(index, text, check_s)

        sess.fill_check_at_command = check  # type: ignore[method-assign]
        job = _go(clock, sess, TEXT_C, CMDS_C, 1.0)
    a, d, b = job.to_dict()["results"]
    assert times == [(4, "using a by simp"), (0, "by simp")]
    assert b["outcome"] == "rests_on_sorry" and "x" in b["rests_on"]
    assert (a["outcome"], a["confirmed"]) == ("proved", True)
    assert (d["outcome"], d["confirmed"]) == ("proved", False)
    assert job.final_check["cause"] == "max_total_s"
