"""A prover killed by signal 9 is told as a memory error (``docs/MEMORY.md``, "A prover's death"),
live on the main server: one session, its own ``poly`` killed with signal 9 (what the kernel's OOM
killer sends), then a step on it. Isabelle records the prover's end as return code 137 ("KILL
SIGNAL"); the step answers 503 ``memory_pressure`` with ``state: discarded`` and
``retry: unknown``, saying that the prover was killed by signal 9, and the session's next call
answers 404 ``session_gone`` with the same cause. Light: one session, HOL, no build, no solver;
the only process killed is the test session's own prover.
"""

from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path
from typing import Set

from .support import Api, poly_pids


def _provers(pids: Set[int]) -> Set[int]:
    """The prover processes among ``pids``: each session also runs Isabelle's statistics
    monitor, a second ``poly`` (``ML_Statistics.monitor <prover pid>``), which is not killed."""
    out: Set[int] = set()
    for pid in pids:
        try:
            args = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        except OSError:
            continue
        if args and "ML_Statistics.monitor" not in args:
            out.add(pid)
    return out


def test_a_prover_killed_by_signal_9_answers_memory_pressure_discarded(api: Api) -> None:
    before = poly_pids()
    with api.session(label="prover-kill") as s:
        s.enter("Kill_Live")
        ok = s.command('lemma k0: "True" by simp')
        assert ok["success"] is True, ok
        mine = _provers(poly_pids() - before)
        assert len(mine) == 1, (mine, before)  # the test session's own prover only
        pid = mine.pop()
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while pid in poly_pids() and time.monotonic() < deadline:
            time.sleep(0.2)
        r = s.post("commands", {"command": 'lemma k1: "True" by simp', "timeout": 30}, timeout=150)
        body = r.json()
        print("\nkilled step answer:", r.status_code, json.dumps(body)[:1200])
        assert r.status_code == 503 and body["error"] == "memory_pressure", body
        assert body["state"] == "discarded" and body["retry"] == "unknown", body
        assert "killed by signal 9" in body["detail"] and "137" in body["detail"], body
        assert body["memory_scope"] in ("container", "unknown"), body
        nxt = s.info()
        print("next call:", nxt.status_code, nxt.text[:600])
        assert nxt.status_code == 404 and nxt.json()["error"] == "session_gone", nxt.text
        assert "killed by signal 9" in nxt.json()["detail"], nxt.text
