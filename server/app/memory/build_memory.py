"""Whether a big-step build was killed, and whether the kill was memory: the sessions' kill rule.

A build's log carries the client's theory text (a failed goal printed after `***`, a literal fact
printed at column 0), so no log text decides anything: the theory could make its own failure read
as "no verdict". Two kernel facts decide (``docs/MEMORY.md`` §7):
- the ``isabelle build`` process's own exit status: killed by signal 9 (137, or -9 as Python
  reports a signal). Isabelle's build tool exits with the largest return code of its sessions,
  and a session whose prover was killed keeps 137, so a kill of the build's prover reaches it;
- the container's OOM-kill count (``MemoryMonitor.oom_kills``), read when the build started and
  when it ended.
A kill while the count rose is a memory error (503 ``memory_pressure``). A kill while it did not
rise, or with no count to compare, is a kill whose sender the server cannot tell (503
``build_killed``, in the words of the sessions' kill rule, ``prover_judge``): Kubernetes, Docker
and systemd never read a bare 137 as memory. Any other failure is a plain failed build with its
own ``retry``.
"""

from __future__ import annotations

import dataclasses
from typing import Optional

from server.app.memory.prover_judge import kill_words

#: Exit statuses of a process killed by signal 9 (128 + 9 from a shell; -9 from Python).
KILL_CODES = (137, -9)
#: The answer's words for a build killed by signal 9 while the OOM-kill count rose: the server's
#: memory was short (``memory_scope: container``).
KILLED_TEXT = ("the build's process was killed by signal 9 (exit 137), as the out-of-memory "
               "killer does")
#: What the OOM-kill count says of a kill that is no memory error, by whether both counts were read.
NO_OOM_KILL = "the kernel recorded no OOM kill in this container while the build ran"
NO_OOM_COUNT = ("the server has no reading of the kernel's OOM-kill count to compare (it cannot "
                "be read here)")


@dataclasses.dataclass(frozen=True)
class BuildKill:
    """A build killed by signal 9: ``memory`` when the container's OOM-kill count rose while it
    ran; ``text`` is what the answer says of the kill."""

    memory: bool
    text: str


def build_kill(returncode: Optional[int], oom_before: Optional[int],
               oom_after: Optional[int]) -> Optional[BuildKill]:
    """The kill rule for a build that ended with ``returncode``, the OOM-kill count read at its
    start (``oom_before``) and at its end (``oom_after``; None where it cannot be read). None when
    the build was not killed by signal 9."""
    if returncode not in KILL_CODES:
        return None
    if oom_before is None or oom_after is None:
        count = NO_OOM_COUNT
    elif oom_after > oom_before:
        return BuildKill(True, KILLED_TEXT)
    else:
        count = NO_OOM_KILL
    return BuildKill(False, kill_words("the build's process", count, f" (exit {returncode})"))
