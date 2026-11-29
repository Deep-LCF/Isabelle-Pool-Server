"""The gateway JVM's launch options, live and light (the memory round, sub-decision ②: no GC
lever, the launch-time uncommit delay stays).

The main server's gateway JVM runs with IPS's own launch options (``gateway_jvm_options``): a
short ZGC uncommit delay (``ISABELLE_GATEWAY_UNCOMMIT_DELAY_S``) and its own GC log, which
``ISABELLE_TOOL_JAVA_OPTIONS`` never reached. IPS never asks the JVM to collect: the memory facts
carry no ``jvm`` section. Mode-neutral; a second.
"""

from __future__ import annotations

import os
import re

from .support import Api


def _gateway_pid() -> int:
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
        except OSError:
            continue
        if (
            argv
            and argv[0].endswith(b"java")
            and any(b"repl_backend_gateway.scala" in a for a in argv)
        ):
            return int(entry)
    raise AssertionError("no gateway JVM found in this container")


def _cmdline(pid: int) -> str:
    with open(f"/proc/{pid}/cmdline", "rb") as fh:
        return fh.read().replace(b"\0", b" ").decode("utf-8", "replace")


def test_the_gateway_jvm_runs_with_ips_launch_options_and_no_gc_step(api: Api) -> None:
    cmd = _cmdline(_gateway_pid())
    assert re.search(r"-XX:ZUncommitDelay=(\d+)", cmd) is not None, cmd
    assert "gateway-jvm-gc.log" in cmd, cmd
    facts = api.http.get("/api/v1/memory").json()
    assert "jvm" not in facts, sorted(facts)
