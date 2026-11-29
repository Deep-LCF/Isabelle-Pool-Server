"""REPL-23 (S10), live on second servers: a low ISABELLE_PY4J_READ_TIMEOUT is raised (with a
warning) so a long call keeps its session; a gateway JVM killed during a call poisons and
discards the session."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Set

from .support import Api


def _java_pids() -> Set[int]:
    out = subprocess.run(
        ["ps", "-eo", "pid,comm"], capture_output=True, text=True, check=False
    ).stdout
    return {int(l.split()[0]) for l in out.splitlines()[1:] if l.split()[1:2] == ["java"]}


def test_a_low_read_timeout_is_raised_and_a_long_call_keeps_its_session(
    second_server: Callable[..., Api], tmp_path: Path
) -> None:
    srv = second_server(ISABELLE_PY4J_READ_TIMEOUT="5")
    logs = "".join(
        p.read_text(errors="replace") for p in (tmp_path / "second_server_logs").rglob("*.log")
    )
    assert "below the derived" in logs, logs[-1500:]
    with srv.session(label="live-repl23-long") as s:
        s.enter("Read_Timeout")
        s.command('lemma g: "rev xs = (xs::nat list)"')  # no proof: the full budget
        t0 = time.monotonic()
        r = s.sledgehammer(timeout_s=15)
        secs = time.monotonic() - t0
        assert r.status_code == 200 and secs > 8, (r.status_code, secs, r.text[:200])
        assert s.info().status_code == 200


def test_a_killed_gateway_poisons_and_discards_the_session(
    second_server: Callable[..., Api],
) -> None:
    before = _java_pids()
    srv = second_server()
    gateway = sorted(_java_pids() - before)
    assert gateway, "the second server's gateway JVM was not found"
    with srv.session(label="live-repl23-kill") as s:
        s.enter("Kill_Gateway")
        s.command('lemma g: "rev xs = (xs::nat list)"')
        res = {}
        th = threading.Thread(target=lambda: res.update(r=s.sledgehammer(timeout_s=30)))
        th.start()
        time.sleep(4)
        for pid in gateway:
            os.kill(pid, signal.SIGKILL)
        th.join(120)
        first = res["r"]
        print(f"\nduring the kill: {first.status_code} {first.text[:200]}")
        # Discarded on either path: the prover usually dies with the JVM, so the death check
        # (prover_died) can win the race against the Py4J error (session_poisoned); the
        # poisoning path itself is unit-tested (tests/test_repl23_poison_and_cap.py).
        assert first.status_code != 200 or (
            "prover process died" in first.text or "state is unknown" in first.text
        ), first.text[:300]
        nxt = s.get("subgoals")
        assert nxt.status_code == 404, (nxt.status_code, nxt.text[:300])
