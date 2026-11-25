"""Second fix round C1 (FILL3-1, a regression of A4): ``suspend_all`` sets ``job.cancelled`` at
once, as at ``d727f23``, so the job whose own step ran out of memory starts no next target's probe
after the suspension; the stop task keeps only the wait and the final close. The reviewer's N1
(``r3audit_FILL/test_fill_r3.py``) with its assertion inverted."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, List

from server.app.fill import fill_sorries as fs
from server.app.services import memory_suspension
from server.app.smallstep import session_ops
from tests import test_isolation_round as tir

_cmd, _FSess, _FMgr, _start = tir._cmd, tir._FSess, tir._FMgr, tir._start
THREE, THREE_CMDS, ATOM = tir.THREE, tir.THREE_CMDS, tir.ATOM
PROVED = {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
OOM = {"found": False, "subgoals": 1, "results": [], "error": "Out of memory"}
TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 5.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


class _ProbeSess(_FSess):
    """Records each try0/nitpick probe: (time, host index)."""

    def __init__(self, *a: Any, **k: Any) -> None:
        super().__init__(*a, **k)
        self.probe_calls: List[tuple] = []

    def fill_probe_at_command(self, index: int, subgoal: int, try0_s: int, nitpick_s: int) -> Any:
        self.probe_calls.append((time.time(), index))
        time.sleep(0.2)  # a try0 + nitpick probe, scaled down
        return ATOM


class _CriticalMgr(_FMgr):
    def memory_facts(self, snap: Any = None) -> Dict[str, Any]:
        return {"state": "critical", "retry_after_s": 5}


# --- C1 ----


def test_c1_n1_after_a_jobs_own_memory_error_at_critical_no_probe_starts() -> None:
    """Target 1's hammer step answers 'Out of memory' while the tier is critical: the server-wide
    part runs (suspend_all). As on d727f23, suspend_all sets job.cancelled at once (second fix
    round C1), so the worker takes no next target; the spawned stop task keeps only the wait and
    the final close."""
    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        return OOM if i == 0 else PROVED

    async def go() -> Any:
        mgr = _CriticalMgr()
        sess = _ProbeSess(hammer=hammer)
        job = _start(mgr, sess, THREE, THREE_CMDS, try0_s=1, nitpick_s=1)
        await _until(lambda: job.status in TERMINAL, limit=10)
        return mgr, sess, job

    mgr, sess, job = asyncio.run(go())
    since = mgr.memory_suspension.since
    after = [(round(t - since, 3), i) for t, i in sess.probe_calls if t >= since]
    body = job.to_dict()
    print("\nN1 suspension cause:", mgr.memory_suspension.cause)
    print("N1 probes (s after the suspension, host index):", after,
          "| all probes:", [i for _t, i in sess.probe_calls], "| hammer calls:", [c[1] for c in sess.calls])
    print("N1 status", body["status"], "| rows", [(r["line"], r["outcome"], (r["reason"] or "")[:60])
                                                  for r in body["results"]])
    assert body["status"] == "error"
    assert after == [], after  # no probe started after the suspension (C1, FILL3-1)
    row2 = body["results"][1]
    assert str(row2["reason"]).startswith("not tried")
