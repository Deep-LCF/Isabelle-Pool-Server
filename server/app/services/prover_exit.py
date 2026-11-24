"""A prover process's liveness, for the release ledger and the relief (fifth fix round B1, MEM6-1;
owner Q4, 2026-11-24: "the common procedure" of other systems; ``docs/MEMORY.md``)."""

from __future__ import annotations

import os
import time
from typing import Callable, Optional

from server.app.services import memory_monitor
from server.repl.src.python import process_tree


def prover_alive(pid: Optional[int], starttime: Optional[int] = None) -> Optional[bool]:
    """Whether a prover process still exists (fifth fix round B1, MEM6-1; owner Q4, "the common
    procedure": kubelet, earlyoom and lmkd count a process's memory until it has exited). True or
    False where the process table answers; a zombie (state Z or X) counts as gone, and so does a
    reused pid (another start time). Where the system has no process table (macOS), a plain signal
    0 check: a zombie is not told apart there. None when there is no pid (liveness unknown)."""
    if pid is None:
        return None
    root = memory_monitor.proc_root()
    if os.path.isdir(root):
        fields = process_tree.stat_fields(pid, root)
        if not fields:
            return False
        if fields[0] in ("Z", "X"):
            return False
        return starttime is None or memory_monitor.read_starttime(pid) == starttime
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def wait_prover_exit(pid: Optional[int], starttime: Optional[int], bound_s: float,
                     alive_of: Optional[Callable[[Optional[int], Optional[int]], Optional[bool]]] = None,
                     poll_s: float = 0.05) -> Optional[bool]:
    """Wait, at most ``bound_s``, until the prover has exited; True once it is gone, False when the
    bound passed with it still there, None when its liveness cannot be read (no wait).
    ``alive_of``: the liveness check (``prover_alive`` by default)."""
    check = alive_of or prover_alive
    deadline = time.monotonic() + max(0.0, bound_s)
    while True:
        alive = check(pid, starttime)
        if alive is None:
            return None
        if not alive:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)
