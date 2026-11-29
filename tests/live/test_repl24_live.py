"""REPL-24 (S10a), live: a step whose prover is killed returns promptly, well before its
budget, and the session is discarded as prover-died (the budgeted waits check the phase)."""

from __future__ import annotations

import os
import signal
import threading
import time
from typing import Set

from .support import Api, poly_pids


def test_a_killed_prover_ends_a_long_step_at_once(api: Api, poly_guard: Set[int]) -> None:
    with api.session(label="live-repl24") as s:
        s.enter("Kill_Prover")
        res = {}

        def long_step():
            t0 = time.monotonic()
            r = s.post(
                "commands",
                {"command": 'lemma loop: "(a::nat) = b"\n  by (rule trans)+', "timeout": 60},
                timeout=200,
            )
            res.update(r=r, secs=time.monotonic() - t0)

        th = threading.Thread(target=long_step)
        th.start()
        time.sleep(5)
        for pid in sorted(poly_pids() - poly_guard):  # this session's prover
            os.kill(pid, signal.SIGKILL)
        th.join(200)
        print(f"\nstep returned after {res['secs']:.1f} s: {res['r'].text[:200]}")
        assert res["secs"] < 30, res["secs"]  # the budget was 60 s
        assert s.get("subgoals").status_code == 404  # discarded
