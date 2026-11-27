"""Whether a failed big-step build ran out of memory: from process facts only (round 2 fixes A7,
second fix round B1, re-audit MEM3-1).

A build's log carries the client's theory text (a failed goal printed after `***`, a literal fact
printed at column 0), so no log text decides memory: the theory could make its own failure read
as "no verdict", or, at the critical tier, stop every client's work. Two process facts decide:
- the `isabelle build` process's own exit status: killed by signal 9 (137, or -9 as Python reports
  a signal), as the kernel's or the container's OOM killer does;
- the return code Isabelle records for the build's session in its own build log database
  (``<ISABELLE_HEAPS>/<ML_IDENTIFIER>/log/<session>.db``, table ``isabelle_session_info``, column
  ``return_code``; Isabelle2026 ``src/Pure/Build/store.scala``), when the session's ML process
  was killed while the build tool lived on; read only from a database written since the build
  began, so an earlier build of the same name never counts.
When neither says memory, the build is a plain failure with its own ``retry``.
"""

from __future__ import annotations

import contextlib
import glob
import os
import sqlite3
from pathlib import Path
from typing import List, Optional

#: Exit statuses of a process killed by signal 9 (128 + 9 from a shell; -9 from Python).
KILL_CODES = (137, -9)
#: The answer's words for a build killed by signal 9: the server's memory was short (B1:
#: ``memory_scope: container``).
KILLED_TEXT = ("the build's process was killed by signal 9 (exit 137), as the out-of-memory "
               "killer does")
SESSION_KILLED_TEXT = ("Isabelle recorded the build's session as killed by signal 9 (return code "
                       "137), as the out-of-memory killer does")
KILLED_TEXTS = (KILLED_TEXT, SESSION_KILLED_TEXT)


def _heaps_dirs(home: Optional[str]) -> List[Path]:
    env = os.environ.get("ISABELLE_HEAPS")
    if env:
        return [Path(env)]
    base = Path(home or os.path.expanduser("~")) / ".isabelle"
    return [Path(p) for p in glob.glob(str(base / "*" / "heaps"))]


def session_return_code(session_name: str, since: float, home: Optional[str] = None) -> Optional[int]:
    """The return code Isabelle's build log database records for ``session_name``, from a
    database written at or after ``since`` (epoch s); None when there is none, it is older, or
    it cannot be read. Read-only."""
    for heaps in _heaps_dirs(home):
        for db in heaps.glob(f"*/log/{session_name}.db"):
            try:
                if db.stat().st_mtime < since:
                    continue
                with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
                    row = con.execute("SELECT return_code FROM isabelle_session_info "
                                      "WHERE session_name = ?", (session_name,)).fetchone()
            except (OSError, sqlite3.Error):
                continue
            if row and row[0] is not None:
                return int(row[0])
    return None


def build_memory_fact(returncode: Optional[int], session_rc: Optional[int]) -> Optional[str]:
    """Why a failed build ran out of memory, from process facts only, or None."""
    if returncode in KILL_CODES:
        return KILLED_TEXT
    if session_rc in KILL_CODES:
        return SESSION_KILLED_TEXT
    return None
