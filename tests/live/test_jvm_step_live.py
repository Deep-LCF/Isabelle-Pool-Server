"""The replacement round B5 (M5), live and light: the gateway JVM gives its free heap back.

The main server's gateway JVM runs with IPS's own launch options (``gateway_jvm_options``): a
short ZGC uncommit delay (``ISABELLE_GATEWAY_UNCOMMIT_DELAY_S``) and its own GC log, which
``ISABELLE_TOOL_JAVA_OPTIONS`` never reached. Two HOL sessions are opened and closed, which grows
the JVM's committed heap; then the step's GC runs and the committed heap falls within the delay.
The sweep runs the step itself only at the warning or critical tier, which a light test cannot
reach, so the test runs the same full GC with the JDK's own ``jcmd <pid> GC.run`` (what
``System.gc()`` does); the step's call path is covered by the host test
(``tests/test_round2_fixes6_memory.py``). Mode-neutral; about two minutes.
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import time
from typing import Optional

from .support import Api

MARGIN_S = 90.0  # the uncommit window paces the release over the delay; then a margin


def _gateway_pid() -> int:
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
        except OSError:
            continue
        if argv and argv[0].endswith(b"java") and any(b"repl_backend_gateway.scala" in a for a in argv):
            return int(entry)
    raise AssertionError("no gateway JVM found in this container")


def _cmdline(pid: int) -> str:
    with open(f"/proc/{pid}/cmdline", "rb") as fh:
        return fh.read().replace(b"\0", b" ").decode("utf-8", "replace")


def _jcmd() -> str:
    found = sorted(glob.glob(os.path.join(os.environ.get("ISABELLE_HOME", "/opt/isabelle"),
                                          "contrib", "jdk*", "*", "bin", "jcmd")))
    assert found, "no jcmd in Isabelle's bundled JDK"
    return found[-1]


def _capacity_mb(pid: int) -> Optional[int]:
    out = subprocess.run([_jcmd(), str(pid), "GC.heap_info"], capture_output=True, text=True,
                         timeout=60, check=False).stdout
    m = re.search(r"capacity (\d+)([MG])", out)
    if m is None:
        return None
    return int(m.group(1)) * (1024 if m.group(2) == "G" else 1)


def test_the_gateway_jvm_gives_its_free_heap_back_after_a_gc(api: Api) -> None:
    pid = _gateway_pid()
    cmd = _cmdline(pid)
    delay = re.search(r"-XX:ZUncommitDelay=(\d+)", cmd)
    assert delay is not None, cmd  # IPS's own launch option reached the JVM
    assert "gateway-jvm-gc.log" in cmd, cmd  # and so did its GC log
    for n in range(2):
        with api.session(label=f"live-b5-jvm-{n}") as s:
            assert s.document("theory JvmStep imports Main begin\nlemma \"x = x\" by simp\n").status_code == 200
    before = _capacity_mb(pid)
    assert before is not None
    subprocess.run([_jcmd(), str(pid), "GC.run"], capture_output=True, timeout=120, check=True)
    deadline = time.time() + int(delay.group(1)) + MARGIN_S
    after = before
    while time.time() < deadline:
        after = _capacity_mb(pid) or after
        if after < before:
            break
        time.sleep(5.0)
    print(f"\nthe gateway JVM's committed heap: {before} MB before the GC, {after} MB after "
          f"(uncommit delay {delay.group(1)} s)")
    assert after < before, (before, after)
    facts = api.http.get("/api/v1/memory").json()
    assert "jvm" in facts  # the memory facts carry the JVM's share (null until a sweep read it)
