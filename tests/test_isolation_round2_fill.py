"""The follow-up round to the isolation and results round (reviewer's brief 2026-11-20,
``BUILDER_BRIEF_ISOLATION_ROUND2.md``), Part C: the fill job's time limit and status. The tests
are the reviewer's scratch tests (``reaudit_FILL/test_fill_reaudit.py``) with their assertions
inverted, plus the pins of FILL-9; the fakes are the previous round's (``tests/test_isolation_round.py``,
B5 section: ``FillJobMixin`` with the real tier-aware slots, a fake session that answers from
tables). No Isabelle, no server."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, List

from server.app.services import session_ops
from tests import test_isolation_round as tir

_cmd, _FSess, _FMgr, _start, CONJ, ATOM = tir._cmd, tir._FSess, tir._FMgr, tir._start, tir.CONJ, tir.ATOM  # pylint: disable=protected-access

TWO = tir.TWO            # 'lemma a: "C & D"\n  sorry\nlemma b: "B"\n  sorry\n'
TWO_CMDS = tir.TWO_CMDS
RELOAD = tir.RELOAD      # the split pass's report: leaves hosted at 2 and 4, lemma b proved

ONE = 'lemma a: "C & D"\n  sorry\n'
ONE_CMDS = [_cmd(0, "lemma", 1), _cmd(1, "sorry", 2, 3)]
RELOAD_ONE = {"success": True, "commands": [
    _cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "subgoal", 3), _cmd(3, "sorry", 3, 11),
    _cmd(4, "subgoal", 4), _cmd(5, "sorry", 4, 11), _cmd(6, "done", 5)]}
CONJ3 = {"ok": True, "subgoals": 1, "goal": "C & D & E", "shape": "conj", "split": 3, "try0": ""}
ONE3 = 'lemma a: "C & D & E"\n  sorry\n'
RELOAD3 = {"success": True, "commands": [
    _cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "subgoal", 3), _cmd(3, "sorry", 3, 11),
    _cmd(4, "subgoal", 4), _cmd(5, "sorry", 4, 11), _cmd(6, "subgoal", 5), _cmd(7, "sorry", 5, 11),
    _cmd(8, "done", 6)]}
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}


async def _until_over(job: Any) -> None:
    while job.status not in ("done", "cancelled", "error"):
        await asyncio.sleep(0.02)


def _leaves(row: Dict[str, Any]) -> List[Any]:
    return [(lf["leaf"], lf["outcome"], lf["method"], lf["reason"]) for lf in row.get("leaves") or []]


# --- C1 (FILL-3): no parallel helper is acquired or loaded after max_total_s -------------------


def test_c1_no_helper_is_acquired_after_max_total_s() -> None:
    """parallel=4: each helper session takes 0.3 s to acquire; max_total_s 0.4."""
    starts: List[float] = []
    load_budgets: List[float] = []

    class _Sib(_FSess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            load_budgets.append(float(a[2]))  # the helper load's own timeout
            return super().load_document(text, *a, **k)

    class _Mgr(_FMgr):
        async def acquire_session(self, **kw: Any) -> Any:
            starts.append(time.time())
            await asyncio.sleep(0.3)  # a new session's prover start, scaled down
            sib = _Sib(reload_report={"success": True, "commands": tir.THREE_CMDS})
            return sib, False, uuid.uuid4().hex[:12]

        def release_session(self, sid: Any, lease: str) -> None:
            return None

    async def go() -> Any:
        mgr, sess = _Mgr(n_slots=4), _FSess()
        job = _start(mgr, sess, tir.THREE, tir.THREE_CMDS, parallel=4, max_total_s=0.4)
        await _until_over(job)
        return job

    job = asyncio.run(go())
    deadline = job.created_at + job.max_total_s
    late = [round(t - deadline, 2) for t in starts if t > deadline]
    wall = job.finished_at - job.created_at
    print("\nC1 helper acquires after the deadline:", late, "| wall", round(wall, 2),
          "| helper load budgets:", [round(b, 2) for b in load_budgets])
    assert not late  # no acquire starts after the deadline
    assert wall < job.max_total_s + 0.3  # at most the acquire in flight runs past it
    assert load_budgets and all(b <= job.max_total_s for b in load_budgets)  # bounded by what is left


# --- C2 (FILL-2): work that max_total_s cuts never reads as tried and failed -------------------


def test_c2_a_deadline_mid_pass_two_names_the_untried_leaf() -> None:
    """Leaf 1's step outlasts max_total_s; leaf 2 is never tried."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if s.pass2:
            time.sleep(0.4)
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD_ONE)
        job = _start(mgr, sess, ONE, ONE_CMDS, try0_s=1, split=True, max_total_s=0.3)
        await _until_over(job)
        return job.to_dict(), sess

    body, sess = asyncio.run(go())
    row = body["results"][0]
    leaf_calls = [c for c in sess.calls if c[3]]
    print("\nC2 row:", row["outcome"], row["stage"], repr(row["reason"]), "| leaves:", _leaves(row))
    assert len(leaf_calls) == 1  # leaf 2 was never tried
    assert "none proved" not in str(row["reason"]) or "not tried" in str(row["reason"])
    assert "max_total_s" in str(row["reason"])  # the LSP's budget advice keys on it
    assert _leaves(row)[1][:3] == (2, "skipped", None) and "max_total_s" in str(_leaves(row)[1][3])
    assert "subgoal sorry" not in body["patched_text"]  # no proved leaf: the skeleton is reverted


def test_c2_an_isar_retry_skipped_by_the_deadline_says_so() -> None:
    """A prover found a proof that did not reconstruct; the isar retry would start after
    max_total_s, so it is skipped: the row says why (atom goal: no split)."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        time.sleep(0.4)
        return {"found": True, "subgoals": 1,
                "results": ["e: found a proof, but it could not be reconstructed"]}

    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess(probes={0: ATOM}, hammer=hammer)
        job = _start(mgr, sess, 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                     max_total_s=0.3, try0_s=1, isar=True)
        await _until_over(job)
        return job, sess

    job, sess = asyncio.run(go())
    row = job.to_dict()["results"][0]
    print("\nC2 isar: calls", [c[1:] for c in sess.calls], "row:", row["outcome"], repr(row["reason"]))
    assert len(sess.calls) == 1  # the isar retry never ran
    assert row["outcome"] == "none" and "max_total_s" in str(row["reason"]) and "isar" in str(row["reason"])


def test_c2_the_lsp_advises_calling_again_for_work_the_budget_cut() -> None:
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    body = {"status": "done", "n": 3, "done": 3, "filled": 1, "patched_text": "…", "results": [
        {"line": 2, "outcome": "proved", "method": "by simp", "reason": None},
        {"line": 5, "outcome": "none", "method": None, "stage": "split",
         "reason": "split into 2 leaves: 1 tried, none proved; 1 not tried (max_total_s ran out)"},
        {"line": 8, "outcome": "none", "method": None, "reason": None},
    ]}
    advice = " ".join(fill_tools.shape(body, continuing=False)["advice"])
    print("\nC2 LSP advice:", advice)
    assert "prove by hand): line(s) [8]" in advice  # only the row that was tried and failed
    assert "before line(s) [5]" in advice and "isabelle_fill_sorries again" in advice


# --- C3 (FILL-4): the probe and the reload check the deadline once they hold the lock ---------


def test_c3_a_probe_that_waited_for_the_lock_past_the_deadline_does_not_run() -> None:
    """Another operation of the lease holds the session from before the deadline to after it."""
    probe_starts: List[float] = []

    class _Sess(_FSess):
        def fill_probe_at_command(self, *a: Any) -> Any:
            probe_starts.append(time.time())
            return super().fill_probe_at_command(*a)

    async def go() -> Any:
        mgr, sess = _FMgr(), _Sess()
        lock = session_ops.op_lock(sess)
        await lock.acquire()  # e.g. an interactive /sledgehammer of the same lease
        job = _start(mgr, sess, 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                     max_total_s=0.3, try0_s=1)
        await asyncio.sleep(0.5)
        lock.release()
        await _until_over(job)
        return job, sess

    job, sess = asyncio.run(go())
    row = job.results[0]
    print("\nC3 probe starts:", probe_starts, "| hammer steps:", len(sess.calls), "| row:",
          row.outcome, row.reason)
    assert not probe_starts and not sess.calls
    assert row.outcome == "skipped" and "max_total_s" in str(row.reason)


def test_c3_a_reload_that_waited_for_the_lock_past_the_deadline_does_not_run() -> None:
    """Pass 1 ends before the deadline; another operation holds the session until after it."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        time.sleep(0.25)
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD_ONE)
        job = _start(mgr, sess, ONE, ONE_CMDS, try0_s=1, split=True, max_total_s=0.4)
        while not sess.calls:  # pass 1's step runs: queue up behind it for the session
            await asyncio.sleep(0.005)
        lock = session_ops.op_lock(sess)
        await lock.acquire()  # ours once the step has ended, before the reload asks
        await asyncio.sleep(max(0.0, job.created_at + job.max_total_s + 0.15 - time.time()))
        lock.release()
        await _until_over(job)
        return job, sess

    job, sess = asyncio.run(go())
    row = job.results[0]
    print("\nC3 reloads:", len(sess.loads), "| row:", row.outcome, row.stage, repr(row.reason))
    assert not sess.loads  # the reload never ran
    assert row.stage == "sledgehammer" and "max_total_s" in str(row.reason)  # the hammer's verdict
