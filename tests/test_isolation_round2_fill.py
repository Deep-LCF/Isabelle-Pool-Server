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
