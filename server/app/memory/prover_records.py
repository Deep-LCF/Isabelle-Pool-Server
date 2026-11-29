"""A prover's own records (``docs/MEMORY.md``, "A memory error" and "A prover's death"): what
Poly/ML and Isabelle recorded of the session's current prover, read through the JVM's wire
methods off the session's worker (``session_memory``).

- Poly/ML's out-of-store lines on the prover's stderr ("Run out of store - interrupting threads",
  "Failed to recover - exiting"), each with its time: read since the prover started (a time the
  server stamps at the prover's start and at each replacement), so a call's own lines and the
  prover's whole life come from one read. Three ways: lines, none, or unreadable.
- For a prover found dead, Isabelle's record of how it ended: the return code of its
  ``Terminated`` phase and Isabelle's words for it, read even when a line exists.
- The cgroup's OOM-kill count when the prover was last seen alive (``ProverEndState.oom_seen``:
  the session's start, each hooked call's start and end, each sweep; a sighting reads the count
  first and counts only a prover the kernel does not record as dying) and when the end was found.

A dead prover's record is read once and kept on the session (``ProverEndState.record``, the first
read wins); the judge (``prover_judge``) gives every answer of that end from it, and its verdict
for the call that found the end is kept beside the record (``ProverEndState.verdict``), so the
discard tells the same end (one judgment per death).
"""

from __future__ import annotations

import dataclasses
import time
from typing import TYPE_CHECKING, Any, List, Optional, Tuple

from server.app.memory import safety_net

if TYPE_CHECKING:  # pragma: no cover  (prover_judge imports this module)
    from server.app.memory.memory_host import MonitorHost
    from server.app.memory.prover_judge import Verdict

#: 128 + 9: a process killed by signal 9 (SIGKILL); Isabelle's words: "KILL SIGNAL".
KILL_SIGNAL_RC = 137
#: Poly/ML's memory exit: printed on stderr just before it exits with code 1.
EXIT_LINE = "Failed to recover"
#: Poly/ML's own exit code, the one its memory exit has.
POLY_EXIT_RC = 1
#: The second read's bound: Isabelle delivers the prover's last stderr lines on its dispatcher
#: thread, after the ``Terminated`` phase is set, so a code 1 with no exit line yet is read once
#: more after this long.
EXIT_LINE_WAIT_S = 0.5

#: What an answer says when Poly/ML's record could not be read: no memory word, and no "not
#: memory" either.
UNREAD_STORE = (
    "the server could not read the prover's memory record (Poly/ML's out-of-store "
    "lines), so it cannot tell whether this call ran out of memory"
)


@dataclasses.dataclass(frozen=True)
class PolyLine:
    """One of Poly/ML's out-of-store lines and its own time (epoch s; None when unknown)."""

    text: str
    at: Optional[float] = None


@dataclasses.dataclass(frozen=True)
class Record:  # pylint: disable=too-many-instance-attributes
    """What the records say of a prover found ended."""

    rc: Optional[int] = None  # Isabelle's return code; None: it could not be read
    rc_text: str = ""  # Isabelle's words for it ("Return code: 137 (KILL SIGNAL)")
    lines: Tuple[PolyLine, ...] = ()  # Poly/ML's lines since the prover started
    readable: bool = True  # Poly/ML's record could be read
    gateway_end: Optional[str] = None  # the gateway's end, not the prover's: exited | replaced
    gateway_cause: Optional[str] = None  # its words (the gateway's death cause)
    gateway_memory: bool = False  # the gateway JVM's own out-of-memory record
    gateway_killed: bool = False  # the gateway JVM's process was killed by signal 9
    oom_before: Optional[int] = None  # the cgroup's OOM-kill count when last seen alive
    oom_after: Optional[int] = None  # ... and when the end was found (None: not readable)
    window: Optional[float] = None  # the start of the call that found the end (its own lines)
    start_failed: Optional[str] = None  # a reset's new prover did not start: Isabelle's line

    def since(self, at: Optional[float]) -> Tuple[PolyLine, ...]:
        """The lines printed at or after ``at`` (none when ``at`` is None)."""
        if at is None:
            return ()
        cut = int(at * 1000) / 1000.0  # the JVM keeps each line's time in whole milliseconds
        return tuple(ln for ln in self.lines if ln.at is None or ln.at >= cut)

    @property
    def exit_line(self) -> Optional[str]:
        """Poly/ML's memory exit line ("Failed to recover - exiting"), if the prover printed it."""
        return next((ln.text for ln in reversed(self.lines) if EXIT_LINE in ln.text), None)

    @property
    def oom_compared(self) -> bool:
        """Both counts were read: the server can say whether the kernel recorded an OOM kill."""
        return self.oom_before is not None and self.oom_after is not None

    @property
    def oom_rose(self) -> bool:
        """The cgroup's OOM-kill count rose since the prover was last seen alive (container-wide:
        a process in this container, not necessarily this prover)."""
        return (
            self.oom_before is not None
            and self.oom_after is not None
            and self.oom_after > self.oom_before
        )


@dataclasses.dataclass
class ProverEndState:
    """The server's side of a session's prover (one per session object)."""

    started_at: float = dataclasses.field(default_factory=time.time)  # the prover's start
    record: Optional[Record] = None  # the first record read of its death: every answer's source
    verdict: Optional["Verdict"] = None  # the judge's answer from it, for the call that found it
    call_began: Optional[float] = None  # the hooked call's start: the window of its own lines
    oom_seen: Optional[int] = (
        None  # the cgroup's OOM-kill count when the prover was last seen alive
    )

    def new_prover(self) -> None:
        """A reset replaced the prover: its own start, and no record or verdict yet. The last
        sighting's count stays: it is older than the new prover, so a later kill's window is
        wider, never narrower."""
        self.started_at, self.record, self.verdict = time.time(), None, None

    def seen_alive(self, oom_count: Optional[int]) -> None:
        """The prover was seen alive when the cgroup's OOM-kill count was ``oom_count`` (None:
        it cannot be read; the last count stays)."""
        if oom_count is not None:
            self.oom_seen = oom_count


@dataclasses.dataclass(frozen=True)
class StoreRead:
    """The read of Poly/ML's out-of-store lines since a call began: the newest ``line``, or none
    (``line`` None, ``readable``), or the record could not be read (``readable`` False)."""

    line: Optional[str] = None
    readable: bool = True


def _lines(session: Any, since: float) -> Optional[List[PolyLine]]:
    """Poly/ML's lines at or after ``since`` (epoch s), with their own times; None when the
    record could not be read."""
    try:
        got = session.prover.store_lines_since(since)
    except Exception:  # pylint: disable=broad-exception-caught
        got = None
    if got is None:
        return None
    return [PolyLine(str(x), getattr(x, "at", None)) for x in got]


def read_store(session: Any, since: Optional[float]) -> StoreRead:
    """Poly/ML's newest out-of-store line on the session's prover stderr since ``since`` (the
    call's start, epoch s), a signal a client's text cannot write. ``since`` None asks nothing.
    Blocks up to ``session_memory.STORE_READ_S``: call it in a worker thread."""
    if since is None:
        return StoreRead()
    lines = _lines(session, since)
    if lines is None:
        return StoreRead(readable=False)
    if not lines:
        return StoreRead()
    _record_line(session, lines[-1])
    return StoreRead(line=lines[-1].text)


def _record_line(session: Any, line: PolyLine) -> None:
    """The out-of-store line in the safety net's facts, once per line: the session, the line and
    its own time (``line_at``, None when the reading has none)."""
    own = vars(session) if hasattr(session, "__dict__") else {}
    seen = own.setdefault("_store_lines_recorded", set())
    if (line.at, line.text) in seen:
        return
    seen.add((line.at, line.text))
    safety_net.record(
        "out_of_store",
        session_id=str(getattr(session, "session_id", "")),
        line=line.text[:300],
        line_at=line.at,
    )


def oom_count(manager: Optional["MonitorHost"]) -> Optional[int]:
    """The cgroup's OOM-kill count where it can be read (``MemoryMonitor.oom_kills``), else
    None (also with no pool)."""
    if manager is None:
        return None
    try:
        got = manager.memory.oom_kills()
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    return got if isinstance(got, int) else None


def read(
    session: Any,
    state: ProverEndState,
    manager: Optional["MonitorHost"] = None,
    window: Optional[float] = None,
) -> Record:
    """The records of a prover found dead, read once: Isabelle's return code and its words first
    (the JVM waits up to ``session_memory.END_WAIT_MS`` for them), then Poly/ML's lines since the
    prover started (``state.started_at``), read once more after ``EXIT_LINE_WAIT_S`` when the
    code is Poly/ML's own (1) and no exit line is there yet; and the OOM-kill count now against
    the count of the prover's last sighting alive (``state.oom_seen``). ``window``: the start of
    the call that found the end. Blocks (bounded): call it in a worker thread, before the
    session is discarded."""
    got = session.prover.prover_end()
    rc, text = got if got is not None else (None, "")
    lines = _lines(session, state.started_at)
    if rc == POLY_EXIT_RC and lines is not None and not any(EXIT_LINE in ln.text for ln in lines):
        time.sleep(EXIT_LINE_WAIT_S)
        lines = _lines(session, state.started_at) or lines
    for line in lines or []:
        _record_line(session, line)
    return Record(
        rc=rc,
        rc_text=text,
        lines=tuple(lines or ()),
        readable=lines is not None,
        oom_before=state.oom_seen,
        oom_after=oom_count(manager),
        window=window,
    )
