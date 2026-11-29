"""A big-step build whose prover is killed by signal 9 is judged by the build tool's own exit
code (``docs/MEMORY.md`` §7), live on the main server. Heavy: it runs one ``isabelle build`` (a
session on the HOL image, never HOL-Analysis); run it only on an idle container, under the cap the
heavy runs use.

The build's theory loops (``(rule ccontr)+`` on ``False`` never stops). The test finds the build's
prover by the environment marker every build carries (``build_verify.BUILD_MARK_KEY``,
``process_tree.marked``), kills it with SIGKILL once it has run a few seconds, and reads the
answer. Isabelle's build tool exits with the largest return code of its sessions, and a session
whose prover was killed keeps 137, so the exit code reaches IPS: the answer's ``detail`` names the
build's exit by signal 9. A kill by hand does not raise the container's OOM-kill count, so the
sessions' kill rule answers 503 ``build_killed`` (``killed_by: signal_9``, ``memory_cause:
unknown``): the server cannot tell who sent the signal.
"""

from __future__ import annotations

import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil
import pytest

from server.app.bigstep.build_verify import BUILD_MARK_KEY
from server.app.core import process_tree
from server.app.memory.build_memory import NO_OOM_KILL

from .support import Api

pytestmark = pytest.mark.heavy  # runs an isabelle build

NAME = "Kill_Build_Live"
TEXT = (
    f'theory {NAME} imports Main begin\nlemma kill_build_loop: "False"\n  by (rule ccontr)+\nend\n'
)
FIND_S = 300.0  # how long the test looks for the build's prover
RUN_S = 8.0  # how long the prover runs before the kill (past its heap load, in the loop)
EVENTS = Path("/sys/fs/cgroup/memory.events")


def _oom_kills() -> Optional[int]:
    """The container's OOM-kill count (cgroup v2 ``memory.events``), or None."""
    try:
        for line in EVENTS.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition(" ")
            if key == "oom_kill":
                return int(value)
    except (OSError, ValueError):
        return None
    return None


def _build_provers() -> Dict[int, str]:
    """The build provers running now, each with its build's marker: the ``poly`` processes that
    carry ``BUILD_MARK_KEY``, not Isabelle's statistics monitor (a second ``poly``)."""
    out: Dict[int, str] = {}
    for proc in psutil.process_iter(["name", "environ", "cmdline"]):
        env = proc.info.get("environ")
        if (
            proc.info.get("name") != "poly"
            or not isinstance(env, dict)
            or BUILD_MARK_KEY not in env
        ):
            continue
        if "ML_Statistics.monitor" in " ".join(proc.info.get("cmdline") or []):
            continue
        out[proc.pid] = env[BUILD_MARK_KEY]
    return out


def _cpu_s(pid: int) -> float:
    try:
        times = psutil.Process(pid).cpu_times()
        return float(times.user + times.system)
    except psutil.Error:
        return 0.0


def test_a_build_whose_prover_is_killed_answers_by_its_exit_code(api: Api) -> None:
    assert not _build_provers(), "another build runs: run this test on an idle container"
    answer: List[Any] = []

    def post() -> None:
        try:
            answer.append(
                api.http.post(
                    "/api/v1/sessions/bigstep",
                    timeout=900,
                    json={"theory_name": NAME, "theory": TEXT, "field": "HOL", "timeout": 600},
                )
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            answer.append(exc)

    oom_before = _oom_kills()
    worker = threading.Thread(target=post, daemon=True)
    started = time.monotonic()
    worker.start()
    pid = mark = None
    while time.monotonic() - started < FIND_S and pid is None and worker.is_alive():
        found = _build_provers()
        if found:
            pid, mark = next(iter(found.items()))
        else:
            time.sleep(0.5)
    assert pid is not None and mark is not None, (
        f"no build prover found in {FIND_S:.0f} s",
        answer[:1],
    )
    assert pid in process_tree.marked(BUILD_MARK_KEY, mark)  # the build's own process
    seen = time.monotonic()
    while time.monotonic() - seen < RUN_S * 3 and _cpu_s(pid) < RUN_S:
        time.sleep(0.5)
    cpu = _cpu_s(pid)
    os.kill(pid, signal.SIGKILL)
    killed_at = time.monotonic()
    worker.join(timeout=900)
    assert answer, "no answer within 900 s"
    r = answer[0]
    assert not isinstance(r, Exception), repr(r)
    body = r.json()
    oom_after = _oom_kills()
    print(
        f"\nbuild prover pid={pid} found {seen - started:.1f} s after the request, killed "
        f"after {cpu:.1f} s of CPU; answer {time.monotonic() - killed_at:.1f} s after the kill"
    )
    print(f"oom_kill before={oom_before} after={oom_after}")
    print("answer:", r.status_code, json.dumps(body)[:2000])
    assert oom_before == oom_after  # a kill by hand is no OOM kill
    detail = str(body.get("detail") or "")
    assert r.status_code == 503 and body["error"] == "build_killed", body
    assert "killed by signal 9 (exit 137)" in detail, body  # the build tool's own exit code
    assert NO_OOM_KILL in detail and "cannot tell who sent it" in detail, body
    assert body["state"] == "unchanged" and body["retry"] == "unknown", body
    assert body["killed_by"] == "signal_9" and body["memory_cause"] == "unknown", body
