"""Per-row fields of a fill job (fifth fix round C3, server side; MCP6-1, MCP6-3; owner Q8-4).

The LSP MCP inferred a row the final check refused from ``final_check.loads``, ``rests_on`` and
``depends_on``, and an untried row from two row phrases (``max_total_s`` in its reason, the "not
tried" prefix); the reviewer's scratch tests (``r6audit_MCP/tests/test_r6_c3_inference.py``,
``test_r6_c5_cancelled_list.py``, ``test_r6_c1_budget_rows.py``) showed the paths each inference
misses. The server now states them: every row, and every split leaf, carries

- ``tried`` (bool): a stage settled it, or a sledgehammer step answered on it (``fill_splits.tried``);
- ``cut_by``: null, or the end word (``fill_ends``) that cut some of its work: the row itself
  untried, an untried leaf, or a skipped isar retry; a final check that did not confirm a found
  proof is no cut (``final_check.cause`` says that);
- ``final_check_refused`` (bool): a check of ``patched_text`` (the final check's first or second
  load) ran on its proof and found a sorry under it; its ``rests_on`` holds the names that check
  found.

Also: ``final_check.loads`` counts the loads that began on the final check's exception path (it
said 0), and a refused candidate's ``rests_on`` holds the names its check found, not its labels.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from server.app.services import fill_rows, fill_splits
from server.app.services import fill_sorries as fs
from server.app.services.fill_ends import CheckCause, StoppedBy
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _ans, _chain
from tests.test_isolation_round import FakeClock
from tests.test_round2_fixes3_a3 import A3CMDS, A3PATCHED, A3TEXT, CASE_A, CONSIDER, CONSIDER_CMDS

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
FIELDS = ("tried", "cut_by", "final_check_refused")


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _f(row: Dict[str, Any]) -> Any:
    return tuple(row[k] for k in FIELDS)


# --- MCP6-1: a row the final check refused says so -------------------------------------------------


class _RaiseOnLoad(_CheckSess):
    """a (try0, clean); b and c each from a. Load 1 of the final check refuses b (it rests on x);
    load 2 raises (a backend error that is no timeout and no memory error)."""

    def __init__(self, plan: Dict[Any, Any], raise_on: int) -> None:
        super().__init__({(0, "by simp"): _ans(proves=["a"]),
                          (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                          (4, "using a by auto"): _ans(proves=["c"], rests=["a"])},
                         probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                         hammer=_hammer({2: "using a by simp", 4: "using a by auto"}),
                         reload_report=THREE_PATCHED)
        self.plan, self.raise_on = plan, raise_on

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        if len(self.loads) + 1 == self.raise_on:
            self.loads.append(0.0)
            raise RuntimeError("py4j: an answer the backend could not give")
        return super().load_document(text, *a, **k)

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        if not self.pass2:
            return super().fill_check_at_command(index, text, check_s)
        return self.plan.get((text, len(self.loads)), _ans())


def test_mcp6_1_a_row_load_1_refused_says_so_when_load_2_raises() -> None:
    """Load 1 refuses b (rests on x); load 2 raises: ``loads`` counts both loads that began (it
    said 0), and b says ``final_check_refused``."""
    sess = _RaiseOnLoad({("using a by simp", 1): _ans(rests=["x"])}, raise_on=2)
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    a, b, c = body["results"]
    assert len(sess.loads) == 2
    fc = body["final_check"]
    assert (fc["status"], fc["cause"], fc["loads"]) == ("not_confirmed", "job_error", 2)
    assert b["outcome"] == "rests_on_sorry" and "x" in b["rests_on"]
    assert _f(b) == (True, None, True)
    assert _f(a) == (True, None, False) and _f(c) == (True, None, False)  # c: only not confirmed


class _CandSess(_CheckSess):
    """CONSIDER (third round's decision-4 fixture): t1 proves the consider, t2 uses its case fact
    a (a candidate), t3 is not proved. The final check's load 1 refuses t2 (rests on y there);
    ``second``: load 2 times out ("timeout") or answers ("ok")."""

    def __init__(self, second: str) -> None:
        hyp = _ans(hyps=[CASE_A], prior=["an unnamed sorry"])
        self.patched = {"success": True, "commands": [
            C(0, "lemma", 1), C(1, "proof", 2), C(2, "consider", 3, 3), C(3, "by", 3, 45),
            C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "proof", 5, 3), C(7, "case", 6, 5),
            C(8, "show", 7, 5), C(9, "using", 7, 18), C(10, "by", 7, 26), C(11, "next", 8, 3),
            C(12, "case", 9, 5), C(13, "show", 10, 5), C(14, "sorry", 10, 18), C(15, "qed", 11, 3),
            C(16, "qed", 12)]}
        super().__init__({(2, "by blast"): _ans(), (8, "using a by simp"): hyp},
                         final={(8, "using a by simp"): _ans(rests=["y"])},
                         probes={2: dict(tir.ATOM, try0="by blast"),
                                 8: dict(tir.ATOM, try0="using a by simp"), 12: tir.ATOM},
                         hammer=_hammer({}), reload_report=self.patched)
        self.second = second

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        timed_out = len(self.loads) == 1 and self.second == "timeout"
        self.reload_report = dict(self.patched, timed_out=True) if timed_out else self.patched
        return super().load_document(text, *a, **k)


def test_mcp6_1_a_refused_candidate_says_so_and_names_what_the_check_found() -> None:
    for second, status in (("timeout", "not_confirmed"), ("ok", "dropped")):
        body = _run_job(_CandSess(second), CONSIDER, CONSIDER_CMDS, try0_s=1).to_dict()
        t1, t2, _t3 = body["results"]
        assert t1["outcome"] == "proved" and body["final_check"]["status"] == status, second
        assert t2["outcome"] == "rests_on_sorry" and t2["confirmed"] is False
        assert t2["rests_on"] == ["y"], second  # the check's names, not the candidate's label a
        assert _f(t2) == (True, None, True), second


class _A3Sess(_CheckSess):
    """The third round's A3 fixture: t2 proved clean in the first pass; the final check's re-read
    finds it resting on x in patched_text; ``second`` decides load 2."""

    def __init__(self, second: str) -> None:
        super().__init__({(2, "by simp"): _ans(), (3, "by simp"): _ans(proves=["a3"], prior=["an unnamed sorry"])},
                         final={(3, "by simp"): _ans(proves=["a3"], rests=["x"])},
                         probes={2: dict(tir.ATOM, try0="by simp"), 3: dict(tir.ATOM, try0="by simp")},
                         hammer=_hammer({}), reload_report=A3PATCHED)
        self.second = second

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        if len(self.loads) == 1 and self.second == "timeout":
            self.reload_report = dict(A3PATCHED, timed_out=True)
        return super().load_document(text, *a, **k)


def test_mcp6_1_a_clean_row_the_final_re_read_refused_says_so() -> None:
    for second in ("ok", "timeout"):
        body = _run_job(_A3Sess(second), A3TEXT, A3CMDS, try0_s=1).to_dict()
        _t1, t2 = body["results"]
        assert t2["outcome"] == "rests_on_sorry" and t2["rests_on"] == ["x"] and t2["depends_on"] == []
        assert _f(t2) == (True, None, True), second


def test_mcp6_1_a_proof_dropped_because_its_check_could_not_run_was_not_refused_by_a_check() -> None:
    """The A3 round's cut: the split's leaves were dropped (their checks were cut), the candidate
    was not confirmed: neither was refused by a check that ran."""
    from tests.test_round2_fixes5_a3 import _run  # pylint: disable=import-outside-toplevel
    job, _times = _run(0.5)
    s, r = job.to_dict()["results"]
    assert r["final_check_refused"] is False and s["final_check_refused"] is False
    assert all(lr["final_check_refused"] is False for lr in s["leaves"])
    assert r["tried"] is True and r["cut_by"] is None  # its proof was found: no work was cut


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
        await mgr.cancel_job(job.session_id, sess, final=True, stopped_by=StoppedBy.CANCEL)
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    body = asyncio.run(go())
    r1, r2, r3 = body["results"]
    assert body["status"] == "cancelled"
    assert (r1["outcome"], _f(r1)) == ("none", (True, None, False))
    assert r2["tried"] is True and r2["cut_by"] == "cancel"
    assert (r3["outcome"], _f(r3)) == ("skipped", (False, "cancel", False))
    assert r3["reason"] == "cancelled before this sorry was tried"  # the human text stays


def test_mcp6_3b_rows_the_budget_left_unconfirmed_were_tried_and_not_cut() -> None:
    """max_total_s runs out during c's step: the final check does not run. b and c were found
    (tried, not cut): only their check was not run (``final_check.cause`` says max_total_s)."""
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    slow, clock = sess.hammer, FakeClock()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            clock.advance(0.7)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                                    max_total_s=0.5))
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    assert body["final_check"]["cause"] == "max_total_s"
    _a, b, c = body["results"]
    for row in (b, c):
        assert row["outcome"] == "rests_on_sorry" and "max_total_s" in row["reason"]
        assert _f(row) == (True, None, False)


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
    assert _f(a) == (True, None, False)
    for row in (b, c):
        assert row["outcome"] == "skipped" and row["reason"] == "max_total_s"
        assert _f(row) == (False, "max_total_s", False)


def test_mcp6_3_a_step_the_budget_skipped_after_its_probe_says_max_total_s() -> None:
    """a's try0/nitpick probe found nothing and used the budget; its sledgehammer step then never
    ran: not tried (as its reason says), cut by ``max_total_s``."""
    clock = FakeClock()
    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=_hammer({}))
    plain = sess.fill_probe_at_command

    def probe(index: int, *a: Any) -> Any:
        if index == 0:
            clock.advance(0.7)
        return plain(index, *a)

    sess.fill_probe_at_command = probe  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                                    max_total_s=0.5))
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    a = body["results"][0]
    assert a["outcome"] == "skipped" and a["reason"] == "max_total_s ran out before this step"
    assert _f(a) == (False, "max_total_s", False)


def test_mcp6_3_a_step_and_an_isar_retry_cut_by_the_budget_say_max_total_s() -> None:
    """a's hammer found a proof that did not reconstruct; the budget ran out before the isar
    retry: a was tried, and its retry was cut. b's step never started: not tried, cut."""
    clock = FakeClock()

    def hammer(_s: Any, i: int, _g: int, isar: bool) -> Any:
        if i == 0 and not isar:
            clock.advance(0.7)
            return {"found": True, "subgoals": 1, "results": ["vampire found a proof...",
                                                               "Preplay failed: reconstruction failed"]}
        return NONE

    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=hammer)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, max_total_s=0.5,  # pylint: disable=protected-access
                                    isar=True))
        await _until(lambda: job.status in TERMINAL)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    a = body["results"][0]
    assert "isar retry was not tried" in a["reason"]
    assert _f(a) == (True, "max_total_s", False)


def test_mcp6_3_a_split_with_a_leaf_the_cancel_cut_says_cancel() -> None:
    """Row and leaves of a split closed by a cancel: the untried leaf and its split say
    ``cancel``, the tried leaf says nothing."""
    text = 'lemma c: "C & D" sorry\n'
    job = fs.FillJob(session_id="s", text=text, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets([C(0, "lemma", 1), C(1, "sorry", 1, 18)]))
    t = job.results[0]
    t.stage, t.split_k, t.outcome, t.replacement = fill_splits.STAGE_SPLIT, 2, "split", fill_splits.split_skeleton(2)
    leaves = [fs.TargetResult(target=fs.SorryTarget(index=3 + 2 * i, host_index=2 + 2 * i, line=2 + i,
                                                    node_line=3 + i, col=11, end_col=16, host_kind="subgoal"))
              for i in range(2)]
    leaves[0].outcome = "none"
    job.leaf_results, job.leaves_by_split = leaves, {t.target.index: leaves}
    job.cancelled, job.stopped_by, job.status = True, StoppedBy.CANCEL, "cancelled"
    fill_splits.reclose(job, t, "the job was cancelled", StoppedBy.CANCEL)
    row = job.to_dict()["results"][0]
    assert row["cut_by"] == "cancel" and row["tried"] is True
    assert [_f(lr) for lr in row["leaves"]] == [(True, None, False), (False, "cancel", False)]


def test_mcp6_3_a_discard_record_cuts_the_pending_rows_with_its_end() -> None:
    job = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(tir.THREE_CMDS))
    job.status, job.results[0].outcome = "running", "none"
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    a, b, c = record["results"]
    assert _f(a) == (True, None, False)
    assert b["reason"].startswith("not tried: ") and _f(b) == (False, "session_lost", False)
    assert _f(c) == (False, "session_lost", False)


def test_mcp6_3_the_jobs_own_exception_cuts_the_untried_rows_with_job_error() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 2:
            raise RuntimeError("the backend broke")
        return plain(s, i, g, isar)

    sess.hammer = hammer
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    _a, _b, c = body["results"]
    assert body["status"] == "error" and c["reason"].startswith("not tried: the job failed")
    assert _f(c) == (False, CheckCause.JOB_ERROR.value, False)


# --- the contract: every row and every leaf carries the three fields --------------------------------


def test_every_row_and_every_leaf_carries_the_three_fields() -> None:
    from tests.test_round2_fixes5_a3 import _run_b  # pylint: disable=import-outside-toplevel
    job, _times = _run_b(60.0)
    body = job.to_dict()
    rows: List[Dict[str, Any]] = list(body["results"])
    rows += [lr for r in body["results"] for lr in r.get("leaves") or []]
    assert any(r.get("leaves") for r in body["results"])
    for r in rows:
        assert isinstance(r["tried"], bool) and isinstance(r["final_check_refused"], bool)
        assert r["cut_by"] is None or isinstance(r["cut_by"], str)
    running = fs.FillJob(session_id="s", text=tir.THREE, timeout_s=5, max_total_s=60.0, provers="",
                         targets=fs.extract_targets(tir.THREE_CMDS))
    running.status = "running"
    assert [_f(r) for r in running.to_dict()["results"]] == [(False, None, False)] * 3  # pending
