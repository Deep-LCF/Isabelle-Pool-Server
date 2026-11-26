"""The prover's own records of a failed call (``docs/MEMORY.md``, "A memory error" and "A prover's
death"): Poly/ML's out-of-store line on the prover's stderr since the call began, and, for a prover
that ended, Isabelle's record of how it ended (the return code of its ``Terminated`` phase).

What they decide:

- Poly/ML printed its out-of-store line since the call began (``store_line``): the prover ran out
  of memory;
- a prover found dead whose return code is 137 (killed by signal 9, what the kernel's OOM killer
  sends): a memory error too (``ProverDeath.killed``), told with Isabelle's own words for the code;
- a prover found dead with any other return code: it died, told with Isabelle's return code and
  its words (``Process_Result.RC``: 1 error, 2 failure, 130 interrupt, ...);
- a prover found dead whose end cannot be read: it died, and the answer says that the server could
  not read how the prover ended.

The records are read in the JVM, off the session's worker and bounded (``session_memory``), so
they work while an operation runs and after the prover died, and before its session is
discarded (the hooks cache the death on the session for the answer and the discard's ``why``).
"""

from __future__ import annotations

import dataclasses
from typing import Any, Optional

from server.app.memory import safety_net

#: 128 + 9: a process killed by signal 9 (SIGKILL), what the kernel's OOM killer sends
#: (Isabelle's own words: "KILL SIGNAL").
KILL_SIGNAL_RC = 137
KILLED_TEXT = "the prover was killed by signal 9, as the kernel's OOM killer does"
UNREAD_END = "the server could not read how the prover ended"


#: What an answer says when Poly/ML's record could not be read: no memory word, and no "not
#: memory" either.
UNREAD_STORE = ("the server could not read the prover's memory record (Poly/ML's out-of-store "
                "lines), so it cannot tell whether this call ran out of memory")


@dataclasses.dataclass(frozen=True)
class StoreRead:
    """The read of Poly/ML's out-of-store lines since a call began: the newest ``line``, or none
    (``line`` None, ``readable``), or the record could not be read (``readable`` False)."""

    line: Optional[str] = None
    readable: bool = True


def read_store(session: Any, since: Optional[float]) -> StoreRead:
    """Poly/ML's newest out-of-store line on the session's prover stderr since ``since`` (epoch
    s), a signal a client's text cannot write. ``since`` None asks nothing. Blocks up to
    ``session_memory.STORE_READ_S``: call it in a worker thread."""
    if since is None:
        return StoreRead()
    read = getattr(session, "store_lines_since", None)
    try:
        lines = read(since) if callable(read) else None
    except Exception:  # pylint: disable=broad-exception-caught
        lines = None
    if lines is None:
        return StoreRead(readable=False)
    if not lines:
        return StoreRead()
    _record_line(session, lines[-1])
    return StoreRead(line=str(lines[-1]))


def store_line(session: Any, since: Optional[float]) -> Optional[str]:
    """``read_store``'s line alone (None: none, or unreadable)."""
    return read_store(session, since).line


def _record_line(session: Any, line: Any) -> None:
    """The out-of-store line in the safety net's facts, once per line: the session, the line and
    its own time (``line_at``, None when the reading has none)."""
    own = vars(session) if hasattr(session, "__dict__") else {}
    at = getattr(line, "at", None)
    seen = own.setdefault("_store_lines_recorded", set())
    if (at, str(line)) in seen:
        return
    seen.add((at, str(line)))
    safety_net.record("out_of_store", session_id=str(getattr(session, "session_id", "")),
                      line=str(line)[:300], line_at=at)


@dataclasses.dataclass(frozen=True)
class ProverDeath:
    """What the records say about a prover found dead."""

    line: Optional[str] = None  # Poly/ML's out-of-store line since the call began
    rc: Optional[int] = None  # Isabelle's return code; None: it could not be read
    rc_text: str = ""  # Isabelle's words for it ("Return code: 137 (KILL SIGNAL)")
    oom_rose: bool = False  # the cgroup's OOM-kill count rose during the call

    @property
    def killed(self) -> bool:
        """Killed by signal 9 with no out-of-store line: a memory error by its return code."""
        return self.line is None and self.rc == KILL_SIGNAL_RC

    @property
    def memory(self) -> bool:
        """The prover's records say it died of memory."""
        return self.line is not None or self.killed

    def how(self) -> str:
        """How the prover ended, in Isabelle's words, or that it could not be read."""
        return f"Isabelle: {self.rc_text}" if self.rc is not None else UNREAD_END

    def memory_cause(self) -> Optional[str]:
        """The memory error's own line: Poly/ML's, else the kill's words; None when the death
        is no memory error."""
        if self.line is not None:
            return self.line
        if self.killed:
            return f"{KILLED_TEXT} ({self.how()})"
        return None

    def died_text(self) -> str:
        """The answer of a call whose prover died of something else (``error_kind
        prover_died``)."""
        return (f"prover process died ({self.how()}); the session has been discarded, open a "
                f"new one")

    def ended_why(self) -> str:
        """Why the session ended, for its next caller and a fill job's record."""
        if self.line is not None:
            return (f"its prover ran out of memory and died (Poly/ML: {self.line[:300]}), so "
                    f"the server discarded it")
        if self.killed:
            return f"{KILLED_TEXT} ({self.how()}), so the server discarded it"
        return (f"its prover process died (error_kind prover_died; {self.how()}), so the "
                f"server discarded it")


def oom_count(manager: Any) -> Optional[int]:
    """The cgroup's OOM-kill count where it can be read (``MemoryMonitor.oom_kills``), else
    None."""
    read = getattr(getattr(manager, "memory", None), "oom_kills", None)
    try:
        got = read() if callable(read) else None
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    return got if isinstance(got, int) else None


def read_death(session: Any, since: Optional[float], manager: Any = None,
               oom_before: Optional[int] = None) -> ProverDeath:
    """The records of a prover found dead: Poly/ML's out-of-store line since ``since`` (the call's
    start; None reads none), else Isabelle's return code; and whether the OOM-kill count rose
    since ``oom_before``. Blocks (bounded): call it in a worker thread, before the session is
    discarded."""
    line = store_line(session, since)
    rc: Optional[int] = None
    text = ""
    if line is None:
        end = getattr(session, "prover_end", None)
        got = end() if callable(end) else None
        if got is not None:
            rc, text = got
    now = oom_count(manager) if oom_before is not None else None
    return ProverDeath(line=line, rc=rc, rc_text=text,
                       oom_rose=now is not None and oom_before is not None and now > oom_before)


def remember(session: Any, death: ProverDeath) -> ProverDeath:
    """Keep the death on the session, for its call's answer and the discard's ``why``."""
    if hasattr(session, "__dict__"):
        vars(session)["prover_death"] = death
    return death


def death_of(session: Any) -> Optional[ProverDeath]:
    """The death the hooks read for this session, or None."""
    got = vars(session).get("prover_death") if hasattr(session, "__dict__") else None
    return got if isinstance(got, ProverDeath) else None
