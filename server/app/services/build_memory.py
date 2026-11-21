"""Whether a failed big-step build ran out of memory (round 2 fixes A7, re-audit BIG2-2), from the
build process's own facts and its whole log, not only the 4000-character tail an answer keeps."""

from __future__ import annotations

import re
from typing import Optional

from server.app.services.success_checker import log_memory_line

#: Isabelle's word for a process killed by signal 9 (the container's or the kernel's OOM killer),
#: and the exit statuses that say it.
KILL_SIGNAL = re.compile(r"\bKILL SIGNAL\b|return code 137\b")


#: The answer's words for a build killed by signal 9: the server's memory was short (B1:
#: ``memory_scope: container``).
KILLED_TEXT = ("the build's process was killed by signal 9 (KILL SIGNAL, exit 137), as the "
               "out-of-memory killer does")


def build_memory_line(returncode: Optional[int], log: str) -> Optional[str]:
    """Why a failed build ran out of memory, from the build process's own facts and its whole
    log, or None (round 2 fixes A7, BIG2-2): an exit by signal 9 (137, -9, or Isabelle's "KILL
    SIGNAL"/"return code 137" in the log), or a log line that heads a memory message
    (``success_checker.log_memory_line``: never an indented, printed goal)."""
    line = log_memory_line(log)
    if line is not None:
        return line
    if returncode in (137, -9) or KILL_SIGNAL.search(log):
        return KILLED_TEXT
    return None
