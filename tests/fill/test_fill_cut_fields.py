"""Per-row fields of a fill job (fifth fix round C3, server side; MCP6-3; owner Q8-4).

The LSP MCP inferred an untried row from two row phrases (``max_total_s`` in its reason, the "not
tried" prefix); the reviewer's scratch tests (``r6audit_MCP/tests/test_r6_c5_cancelled_list.py``,
``test_r6_c1_budget_rows.py``) showed the paths that inference misses. The server states them:
every row, and every split leaf, carries

- ``tried`` (bool): a stage settled it, or a sledgehammer step answered on it (``fill_splits.tried``);
- ``cut_by``: null, or the end word (``fill_ends``) that cut some of its work: the row itself
  untried, an untried leaf, or a skipped isar retry; a final load that did not run is no cut
  (``final_check.cause`` says that).

MCP6-1's ``final_check_refused`` and its tests went with the final re-read (design A of the
replacement round, owner 2026-11-24): a row the final load rejects reads ``confirmed: false``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from server.app.fill import fill_rows, fill_splits
from server.app.fill import fill_sorries as fs
from server.app.fill.fill_ends import CheckCause, StoppedBy
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.fill.test_fill_final import _chain
from tests.fill.test_fill_isolation import FakeClock

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
FIELDS = ("tried", "cut_by")


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _f(row: Dict[str, Any]) -> Any:
    return tuple(row[k] for k in FIELDS)


# --- MCP6-3: which rows were tried, and which end cut their work ------------------------------------


def test_mcp6_3a_a_cancelled_job_tells_tried_rows_from_untried_ones() -> None:
    """Row 1: the hammer finds nothing (tried). The DELETE lands while row 2's step runs: its
    answer arrives after the cancel (tried; the stages after it were cut). Row 3 is not tried."""
    holder: Dict[str, Any] = {}

    def hammer(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        if index == 2:
            holder["cancel"].set()
            time.sleep(0.2)
        return NONE

    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=hammer)

    async def go() -> Any:
        holder["cancel"] = asyncio.Event()
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1, isar=False, split=False)  # pylint: disable=protected-access
        await holder["cancel"].wait()
        await mgr.fill.cancel_job(job.session_id, sess, final=True, stopped_by=StoppedBy.CANCEL)
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    body = asyncio.run(go())
    r1, r2, r3 = body["results"]
    assert body["status"] == "cancelled"
    assert (r1["outcome"], _f(r1)) == ("none", (True, None))
    assert r2["tried"] is True and r2["cut_by"] == "cancel"
    assert (r3["outcome"], _f(r3)) == ("skipped", (False, "cancel"))
    assert r3["reason"] == "cancelled before this sorry was tried"  # the human text stays


def test_mcp6_3b_rows_the_budget_left_unconfirmed_were_tried_and_not_cut() -> None:
    """max_total_s runs out during c's step: the final load does not run. b and c were found
    (tried, not cut): only the load did not run (``final_check.cause`` says max_total_s)."""
    sess = _chain()
    slow, clock = sess.hammer, FakeClock()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            clock.advance(0.7)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(
            tir._start(
                mgr,
                sess,
                tir.THREE,
                tir.THREE_CMDS,
                try0_s=1,  # pylint: disable=protected-access
                max_total_s=0.5,
            )
        )
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    assert body["final_check"]["cause"] == "max_total_s"
    _a, b, c = body["results"]
    for row in (b, c):
        assert (row["outcome"], row["confirmed"]) == ("proved", None)
        assert _f(row) == (True, None)


def test_mcp6_3b_rows_the_budget_kept_from_being_tried_say_max_total_s() -> None:
    clock = FakeClock()

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 0:
            clock.advance(0.7)
        return NONE

    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=hammer)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, max_total_s=0.5))  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    a, b, c = body["results"]
    assert _f(a) == (True, None)
    for row in (b, c):
        assert row["outcome"] == "skipped" and row["reason"] == "max_total_s"
        assert _f(row) == (False, "max_total_s")


def test_mcp6_3_a_step_the_budget_skipped_after_its_probe_says_max_total_s() -> None:
    """a's try0/nitpick probe found nothing and used the budget; its sledgehammer step then never
    ran: not tried (as its reason says), cut by ``max_total_s``."""
    clock = FakeClock()
    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=_hammer({}))
    plain = sess.fill_queries.fill_probe_at_command

    def probe(index: int, *a: Any) -> Any:
        if index == 0:
            clock.advance(0.7)
        return plain(index, *a)

    sess.fill_queries.fill_probe_at_command = probe  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(
            tir._start(
                mgr,
                sess,
                tir.THREE,
                tir.THREE_CMDS,
                try0_s=1,  # pylint: disable=protected-access
                max_total_s=0.5,
            )
        )
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    a = body["results"][0]
    assert a["outcome"] == "skipped" and a["reason"] == "max_total_s ran out before this step"
    assert _f(a) == (False, "max_total_s")


def test_mcp6_3_a_step_and_an_isar_retry_cut_by_the_budget_say_max_total_s() -> None:
    """a's hammer found a proof that did not reconstruct; the budget ran out before the isar
    retry: a was tried, and its retry was cut. b's step never started: not tried, cut."""
    clock = FakeClock()

    def hammer(_s: Any, i: int, _g: int, isar: bool) -> Any:
        if i == 0 and not isar:
            clock.advance(0.7)
            return {
                "found": True,
                "subgoals": 1,
                "results": ["vampire found a proof...", "Preplay failed: reconstruction failed"],
            }
        return NONE

    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=hammer)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(
            tir._start(
                mgr,
                sess,
                tir.THREE,
                tir.THREE_CMDS,
                max_total_s=0.5,  # pylint: disable=protected-access
                isar=True,
            )
        )
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    a = body["results"][0]
    assert "isar retry was not tried" in a["reason"]
    assert _f(a) == (True, "max_total_s")


def test_mcp6_3_a_split_with_a_leaf_the_cancel_cut_says_cancel() -> None:
    """Row and leaves of a split closed by a cancel: the untried leaf and its split say
    ``cancel``, the tried leaf says nothing."""
    text = 'lemma c: "C & D" sorry\n'
    job = fs.FillJob(
        session_id="s",
        text=text,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets([C(0, "lemma", 1), C(1, "sorry", 1, 18)]),
    )
    t = job.results[0]
    t.stage, t.split_k, t.outcome, t.replacement = (
        fill_splits.STAGE_SPLIT,
        2,
        "split",
        fill_splits.split_skeleton(2),
    )
    leaves = [
        fs.TargetResult(
            target=fs.SorryTarget(
                index=3 + 2 * i,
                host_index=2 + 2 * i,
                line=2 + i,
                node_line=3 + i,
                col=11,
                end_col=16,
                host_kind="subgoal",
            )
        )
        for i in range(2)
    ]
    leaves[0].outcome = "none"
    job.leaf_results, job.leaves_by_split = leaves, {t.target.index: leaves}
    job.cancelled, job.stopped_by, job.status = True, StoppedBy.CANCEL, "cancelled"
    fill_splits.reclose(job, t, "the job was cancelled", StoppedBy.CANCEL)
    row = job.to_dict()["results"][0]
    assert row["cut_by"] == "cancel" and row["tried"] is True
    assert [_f(lr) for lr in row["leaves"]] == [(True, None), (False, "cancel")]


def test_mcp6_3_a_discard_record_cuts_the_pending_rows_with_its_end() -> None:
    job = fs.FillJob(
        session_id="s",
        text=tir.THREE,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(tir.THREE_CMDS),
    )
    job.status, job.results[0].outcome = "running", "none"
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    a, b, c = record["results"]
    assert _f(a) == (True, None)
    assert b["reason"].startswith("not tried: ") and _f(b) == (False, "session_lost")
    assert _f(c) == (False, "session_lost")


def test_mcp6_3_the_jobs_own_exception_cuts_the_untried_rows_with_job_error() -> None:
    sess = _chain()
    plain = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 2:
            raise RuntimeError("the backend broke")
        return plain(s, i, g, isar)

    sess.hammer = hammer
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    _a, _b, c = body["results"]
    assert body["status"] == "error" and c["reason"].startswith("not tried: the job failed")
    assert _f(c) == (False, CheckCause.JOB_ERROR.value)


# --- the contract: every row and every leaf carries the two fields ----------------------------------


def test_every_row_and_every_leaf_carries_the_two_fields() -> None:
    from tests.fill import test_fill_row_model as a3  # pylint: disable=import-outside-toplevel

    def ham(s: Any, i: int, _g: int, _isar: bool) -> Any:
        return (
            {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
            if s.pass2
            else NONE
        )

    sess = a3.Sess(
        {(2, "by simp"): a3.clean(), (4, "by simp"): a3.clean()},
        [
            a3.PASS2,
            {
                "success": True,
                "commands": [
                    a3.cmd(0, "lemma", 1),
                    a3.cmd(1, "apply", 1, 18),
                    a3.cmd(2, "subgoal", 2),
                    a3.cmd(3, "by", 2, 9),
                    a3.cmd(4, "subgoal", 3),
                    a3.cmd(5, "by", 3, 9),
                    a3.cmd(6, "done", 4),
                ],
            },
        ],
        probes={0: tir.CONJ, ("p2", 2): tir.ATOM, ("p2", 4): tir.ATOM},
        hammer=ham,
    )
    body = a3.run_job(sess, a3.SPLIT, a3.SPLIT_CMDS, split=True).to_dict()
    rows: List[Dict[str, Any]] = list(body["results"])
    rows += [lr for r in body["results"] for lr in r.get("leaves") or []]
    assert any(r.get("leaves") for r in body["results"])
    for r in rows:
        assert isinstance(r["tried"], bool) and "final_check_refused" not in r
        assert r["cut_by"] is None or isinstance(r["cut_by"], str)
    running = fs.FillJob(
        session_id="s",
        text=tir.THREE,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(tir.THREE_CMDS),
    )
    running.status = "running"
    assert [_f(r) for r in running.to_dict()["results"]] == [(False, None)] * 3  # pending
