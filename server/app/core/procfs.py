"""The Linux ``/proc`` records the server reads itself: the ones psutil does not give, or gives
only as an estimate. One parser of ``/proc/<pid>/stat``, one small function per record:

- ``/proc/<pid>/stat``: the state, the flags (``PF_EXITING``) and the start time, in ONE read, so
  a process's identity (pid and start time) and its state come from the same moment: two reads
  would let a reused pid in between;
- ``/proc/<pid>/status``: ``SigPnd`` and ``ShdPnd``, a SIGKILL queued and not yet taken;
- ``/proc/<pid>/oom_score_adj``: read and write;
- ``/proc/meminfo``: ``MemTotal`` and ``MemAvailable`` as the kernel states them (psutil computes
  an estimate where the kernel gives no ``MemAvailable``; the memory figures are measured, never
  estimated);
- ``/proc/self/cgroup``: the server's own cgroup v2 path.

Every read is defensive: a missing, unreadable or malformed file reads as None (False, or
nothing), so another OS reads nothing and nothing raises. The paths are module constants, so a
test points them at single files.
"""

from __future__ import annotations

import os
from typing import Dict, NamedTuple, Optional

PROC_ROOT = "/proc"
MEMINFO = "/proc/meminfo"
SELF_CGROUP = "/proc/self/cgroup"

#: ``PF_EXITING`` in the flags field of /proc/<pid>/stat (include/linux/sched.h).
PF_EXITING = 0x4
#: SIGKILL (signal 9) in the SigPnd/ShdPnd masks of /proc/<pid>/status (bit signal - 1).
SIGKILL_BIT = 1 << 8
#: The states of an ended process: zombie and dead (``x``, the dead state's older letter).
ENDED_STATES = ("Z", "X", "x")


class Stat(NamedTuple):
    """What the server uses of one read of /proc/<pid>/stat."""

    state: str
    flags: int
    starttime: int  # clock ticks since boot (field 22); with the pid it names one process


def stat(pid: int) -> Optional[Stat]:
    """One read of /proc/<pid>/stat; None when the pid is not listed or the line is malformed.
    The command name may hold spaces or parentheses, so the line is split after its last ``)``:
    the state is then field [0], the flags [6], the start time [19]."""
    try:
        with open(f"{PROC_ROOT}/{pid}/stat", "r", encoding="utf-8") as fh:
            fields = fh.read().rpartition(")")[2].split()
        return Stat(fields[0], int(fields[6]), int(fields[19]))
    except (OSError, ValueError, IndexError):
        return None


def read_starttime(pid: int) -> Optional[int]:
    """The start time of ``pid``, None when it is not listed. A pid reused after a prover's death
    carries another start time."""
    found = stat(pid)
    return None if found is None else found.starttime


def proc_matches(pid: int, starttime: Optional[int]) -> bool:
    """True while ``pid`` is listed and, when ``starttime`` is known, still has it (one read)."""
    found = stat(pid)
    return found is not None and (starttime is None or found.starttime == starttime)


def kill_pending(pid: int) -> Optional[bool]:
    """Whether a SIGKILL is queued for ``pid`` and not yet taken (``SigPnd``, the thread's mask,
    or ``ShdPnd``, the process's); None when the file or one of the masks cannot be read."""
    try:
        with open(f"{PROC_ROOT}/{pid}/status", "r", encoding="utf-8") as fh:
            masks = [
                int(v, 16)
                for k, _, v in (ln.partition(":") for ln in fh)
                if k in ("SigPnd", "ShdPnd")
            ]
    except (OSError, ValueError):
        return None
    return any(m & SIGKILL_BIT for m in masks) if len(masks) == 2 else None


def proc_running(pid: int, starttime: Optional[int]) -> bool:
    """True only while ``pid`` is listed with ``starttime`` and the kernel does not record it as
    dying: not ended (``ENDED_STATES``), not exiting (``PF_EXITING``), no SIGKILL pending. The
    kernel raises the cgroup's OOM-kill count before it queues its SIGKILL (mm/oom_kill.c), so a
    process seen running after the count was read was not yet the victim of a kill that count
    holds. Unreadable: False (no sighting)."""
    found = stat(pid)
    if (
        found is None
        or (starttime is not None and found.starttime != starttime)
        or found.state in ENDED_STATES
        or found.flags & PF_EXITING
    ):
        return False
    return kill_pending(pid) is False


def oom_score_adj_supported() -> bool:
    """Whether this OS has ``oom_score_adj`` (the server's own file)."""
    return os.path.exists(f"{PROC_ROOT}/self/oom_score_adj")


def read_oom_score_adj(pid: int) -> Optional[int]:
    """The ``oom_score_adj`` of ``pid``; None when it cannot be read."""
    try:
        with open(f"{PROC_ROOT}/{pid}/oom_score_adj", "r", encoding="ascii") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def write_oom_score_adj(pid: int, value: int) -> Optional[str]:
    """Write ``value``: None when written; else ``gone``, ``denied`` or ``oserror:<errno>``."""
    try:
        with open(f"{PROC_ROOT}/{pid}/oom_score_adj", "w", encoding="ascii") as fh:
            fh.write(str(value))
        return None
    except FileNotFoundError:
        return "gone"
    except PermissionError:
        return "denied"
    except OSError as exc:
        return f"oserror:{exc.errno}"


def meminfo(*names: str) -> Dict[str, int]:
    """The named fields of /proc/meminfo in bytes (the file states kB); a field that is missing
    or unreadable is absent from the result."""
    found: Dict[str, int] = {}
    try:
        with open(MEMINFO, "r", encoding="utf-8") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if key in names and parts:
                    try:
                        found[key] = int(parts[0]) * 1024
                    except ValueError:
                        continue
    except OSError:
        return found
    return found


def own_cgroup() -> Optional[str]:
    """The server's cgroup v2 path (the ``0::`` line of /proc/self/cgroup, ``/`` for the root), or
    None when the file or the line is missing."""
    try:
        with open(SELF_CGROUP, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("0::"):
            return line[3:].strip()
    return None
