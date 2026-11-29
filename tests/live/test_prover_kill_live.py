"""A prover killed by signal 9 that the kernel did not count is told as a death whose sender the
server cannot tell (``docs/MEMORY.md`` §8, the kill rule), live on the main server: one session,
its own ``poly`` killed with signal 9 by the test (no OOM kill, so the cgroup's count stays), then
a step on it. Isabelle records the prover's end as return code 137 ("KILL SIGNAL"); the step
answers 200 ``error_kind: prover_died`` with ``state: discarded``, ``retry: new_session``,
``killed_by: signal_9`` and ``memory_cause: unknown``, and the session's next call answers 404
``session_gone`` with the same cause and fields. Light: one session, HOL, no build, no solver;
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


def test_a_bare_kill_by_signal_9_answers_a_death_whose_sender_is_unknown(api: Api) -> None:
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
        # Two documented answers, the same judgement of the death in each: the step finds the
        # dead prover itself (200, prover_died), or the sweep found it first and discarded the
        # session (404 session_gone; the step did not run).
        if r.status_code == 200:
            assert body["error_kind"] == "prover_died", body
            said = body["error"]
        else:
            assert r.status_code == 404 and body["error"] == "session_gone", body
            assert body["call_ran"] is False, body
            said = body["detail"]
        assert body["state"] == "discarded" and body["retry"] == "new_session", body
        assert "killed by signal 9" in said and "137" in said, body
        assert "cannot tell who sent it" in said, body
        assert body["killed_by"] == "signal_9" and body["memory_cause"] == "unknown", body
        nxt = s.info()
        print("next call:", nxt.status_code, nxt.text[:600])
        gone = nxt.json()
        assert nxt.status_code == 404 and gone["error"] == "session_gone", nxt.text
        assert "killed by signal 9" in gone["detail"] and gone["killed_by"] == "signal_9", nxt.text
