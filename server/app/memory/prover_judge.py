"""The judge of a prover's end (``docs/MEMORY.md``, "A prover's death"): one pure function from
the prover's records (``prover_records.Record``), the trigger (which call found it, and whether
that call ran) and the memory facts to the caller's answer, the discard's ``why`` and a fill
job's end words. No I/O: the memory hooks (``memory_hooks``) and the sweep read, this decides.

The memory verdict, from records only:

1. The gateway ended (``gateway_end``: its process exited, or the server replaced it): not the
   prover's own death; the answer names the gateway's end, a 404 on every route. After the
   gateway's memory end (the JVM's own out-of-memory record, or its kill by signal 9 with the
   kernel's OOM-kill count risen) a fill job ends ``memory_error``, scope ``gateway``.
2. Poly/ML's memory exit ("Failed to recover - exiting", then its exit code 1) is in the dead
   prover's record, or an out-of-store line was printed during the call: a memory death
   (``DEAD_PROVER_WINDOW``).
3. Return code 137 (killed by signal 9): a memory death of the container only when the cgroup's
   OOM-kill count rose since the prover was last seen alive; otherwise a death, its facts in
   fields (``killed_by: signal_9``, ``memory_cause: unknown``) and words that say the server
   cannot tell who sent the signal (the common procedure: Kubernetes, Docker and systemd never
   read a bare 137 as memory).
4. The record could not be read: a death, and the answer says the server cannot tell whether it
   was memory.
5. A reset's new prover did not start (``start_failed``): a death, ``memory_cause: unknown``, and
   the words say why the server cannot tell the cause (Isabelle records no exit for a prover that
   ends before its start completes); a rise of the OOM-kill count during the call is said as a
   fact, never as a memory death.
6. Any other code: a death, told with Isabelle's words for the code.

The answer has three shapes, by kind: a memory death is 503 ``memory_pressure``; another death is
a 200 ``error_kind: prover_died`` on a route that reports failed runs in its result (step, chunk,
document load), else 404 ``session_gone``. Every one says ``state: discarded`` and carries the
fields ``killed_by`` (the session's prover's kill: the record's return code 137, whatever the
verdict), ``gateway_killed_by`` (the gateway's), ``memory_cause``, ``memory_record`` and
``call_ran``. A death found before the call ran says so,
and names no text of the call.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Dict, Literal, Optional

from server.app.errors import ERROR_KIND_PROVER_DIED, Retry, State
from server.app.memory.prover_records import KILL_SIGNAL_RC, POLY_EXIT_RC, Record

#: Which of Poly/ML's lines make a dead prover's end a memory death. "life": its memory exit
#: anywhere since the prover started (a kept run that died between calls is memory), or an
#: out-of-store line printed during the call. "call": only lines printed since the call began.
#: The switch-back rule (``docs/MEMORY.md``): set "call" when the life window is found to give a
#: wrong verdict.
DEAD_PROVER_WINDOW: Literal["life", "call"] = "life"

OOM_KILL_TEXT = (
    "the prover was killed by signal 9, and the kernel's OOM-kill count in this "
    "container rose since the prover was last seen alive"
)
GATEWAY_OOM_ROSE = (
    "and the kernel's OOM-kill count in this container rose since the session's "
    "prover was last seen alive"
)
UNREAD_END = "the server could not read how the prover ended"
UNREAD_STORE = (
    "the server could not read the prover's memory record (Poly/ML's out-of-store "
    "lines), so it cannot tell whether it ran out of memory"
)
#: The two readings of a kill by signal 9 that is no memory death, by whether both OOM-kill counts
#: were read; each ends "so the server cannot tell who sent it".
NO_OOM_KILL = "the kernel recorded no OOM kill in this container since it was last seen alive"
NO_OOM_COUNT = (
    "the server has no reading of the kernel's OOM-kill count to compare (it cannot "
    "be read here, or was not read while it was seen alive)"
)
SENDERS = "the kernel's OOM killer, an operator, another program"
BEFORE = "the session's prover had already ended before this call ran"
#: What every memory 503 says of the rest of the server.
LOCAL_TEXT = "Only this call was affected: no other session's work was stopped"
UNKNOWN_TEXT = (
    "Whether a retry helps is unknown: the caller decides from the memory facts "
    "(GET /api/v1/memory)"
)
UNDONE = {
    State.ROLLED_BACK: "the text was rolled back: the document is as before",
    State.RESET: "the document was reset: it is empty now",
    State.UNCHANGED: "nothing was kept",
    State.DISCARDED: "the prover died and the session was discarded: open a new session",
}


@dataclasses.dataclass(frozen=True)
class Trigger:
    """Which call found the end: its words (``what``), whether it reports a failed run in a 200
    result (``reports``), when its operation began (``since``: its own out-of-store lines), and
    whether it ran before the end was found (``ran``)."""

    what: str = "a call"
    reports: bool = False
    since: Optional[float] = None
    ran: bool = True


@dataclasses.dataclass(frozen=True)
class Facts:
    """The memory facts at the end's finding: the tier, the facts a memory 503 carries, and the
    prover's last heap and RSS readings with their ages (``memory_error.probe_facts``)."""

    tier: Optional[str] = None
    memory: Dict[str, Any] = dataclasses.field(default_factory=dict)
    probe: Dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class Verdict:  # pylint: disable=too-many-instance-attributes
    """The judged answer."""

    memory: bool
    status: int  # 503 memory_pressure, 404 session_gone, or 200 (a report route's result)
    state: State
    retry: Retry
    error_kind: Optional[str]
    memory_scope: Optional[str]
    detail: str  # the call's text
    why: str  # the discard's why: the next call's 404
    cause: str  # the memory error's own line, or the end in Isabelle's words
    killed: bool  # killed by signal 9
    stopped_by: str  # a fill job's end word: memory_error | session_lost
    gateway_end: bool = False  # the gateway's end: every session on it ended
    call_ran: bool = True
    memory_record: Optional[str] = None  # "unreadable" when the record could not be read
    killed_by: Optional[str] = None  # "signal_9": the session's prover was killed
    gateway_killed_by: Optional[str] = None  # "signal_9": the gateway JVM was killed
    memory_cause: Optional[str] = None  # poly_ml_out_of_store | kernel_oom_kill |
    #   gateway_out_of_memory | unknown (the server cannot tell whether memory caused the end)
    facts: Dict[str, Any] = dataclasses.field(default_factory=dict)

    def fields(self) -> Dict[str, Any]:
        """The judge's fields every answer of this end carries."""
        return {
            "killed_by": self.killed_by,
            "memory_cause": self.memory_cause,
            "memory_record": self.memory_record,
            "call_ran": self.call_ran,
            "gateway_killed_by": self.gateway_killed_by,
        }


def scope_of(tier: Optional[str], container: bool = False) -> str:
    """``memory_scope``: ``container`` when the tier was critical or a fact of the caller's says so
    (``container``: the OOM-kill count rose, a build killed by signal 9); ``prover_cap`` below
    critical; else ``unknown``."""
    if tier == "critical" or container:
        return "container"
    return "prover_cap" if tier in ("ok", "warning") else "unknown"


def kill_words(subject: str, count: str, code: str = "") -> str:
    """The words of a kill by signal 9 that is no memory death: ``subject`` was killed (``code``:
    its exit status in words, if any), and ``count`` says what the kernel's OOM-kill count shows."""
    return (
        f"{subject} was killed by signal 9{code}; {count}, so the server cannot tell who sent "
        f"it ({SENDERS})"
    )


def hedged_kill(subject: str, record: Record) -> str:
    """The words of a kill by signal 9 that is no memory death: ``subject`` ("the prover", "the
    gateway JVM") was killed, and whether the kernel's count says anything."""
    return kill_words(subject, NO_OOM_KILL if record.oom_compared else NO_OOM_COUNT)


#: A reset whose new prover did not start, whatever the JVM's error.
START_FAILED = (
    "the reset's new prover did not start: the reset stopped the old prover and the "
    "JVM failed to start the new one (Isabelle: {line}); when a prover ends before its "
    "start completes, Isabelle records return code 127, not its exit, so the server "
    "cannot tell why"
)
START_OOM = "the kernel's OOM-kill count in this container rose during this call"


def _how(record: Record) -> str:
    if record.start_failed is not None:
        how = START_FAILED.format(line=record.start_failed)
        return f"{how}; {START_OOM}" if record.oom_rose else how
    how = f"Isabelle: {record.rc_text}" if record.rc is not None else UNREAD_END
    return how if record.readable else f"{how}; {UNREAD_STORE}"


def _memory_line(record: Record, trigger: Trigger) -> Optional[str]:
    """Poly/ML's line that makes the death a memory death, or None. Over the prover's life only
    its memory exit counts, and only as Poly/ML records it: followed by its own exit code (1), or
    by an end Isabelle could not read; another code (a kill by signal 9) is not that exit."""
    own = (
        record.since(trigger.since if trigger.since is not None else record.window)
        if trigger.ran
        else ()
    )
    if (
        DEAD_PROVER_WINDOW == "life"
        and record.exit_line is not None
        and record.rc in (POLY_EXIT_RC, None)
    ):
        return record.exit_line
    return own[-1].text if own else None


def judge(record: Record, trigger: Trigger, facts: Facts) -> Verdict:
    """The answer for a prover found ended (module docstring)."""
    if record.gateway_end is not None:
        return _gateway_end(record, trigger)
    line = _memory_line(record, trigger) if record.readable else None
    signal_9 = record.rc == KILL_SIGNAL_RC  # the record's fact (killed_by), whatever the verdict
    killed = line is None and signal_9  # the verdict's: a kill with no memory line
    unread = None if record.readable else "unreadable"
    if line is not None:
        return _memory(
            trigger,
            facts,
            line,
            False,
            scope_of(facts.tier, record.oom_rose),
            "poly_ml_out_of_store",
            unread,
            signal_9,
        )
    if killed and record.oom_rose:
        return _memory(
            trigger,
            facts,
            f"{OOM_KILL_TEXT} ({_how(record)})",
            True,
            scope_of(facts.tier, True),
            "kernel_oom_kill",
            unread,
            signal_9,
        )
    how = f"{hedged_kill('the prover', record)} ({_how(record)})" if killed else _how(record)
    why = (
        f"its prover process died (error_kind {ERROR_KIND_PROVER_DIED}; {how}), "
        "so the server discarded it"
    )
    when = "prover process died" if trigger.ran else f"{trigger.what} did not run: {BEFORE}"
    detail = f"{when} ({how}); the session has been discarded, open a new one"
    return Verdict(
        memory=False,
        status=200 if trigger.reports else 404,
        state=State.DISCARDED,
        retry=Retry.NEW_SESSION,
        error_kind=ERROR_KIND_PROVER_DIED,
        memory_scope=None,
        detail=detail,
        why=why,
        cause=how,
        killed=killed,
        stopped_by="session_lost",
        call_ran=trigger.ran,
        memory_record=unread,
        killed_by="signal_9" if killed else None,
        memory_cause="unknown" if killed or record.start_failed is not None else None,
    )


def _memory(
    trigger: Trigger,
    facts: Facts,
    cause: str,
    killed: bool,
    scope: str,
    memory_cause: str,
    memory_record: Optional[str],
    signal_9: bool,
) -> Verdict:
    head = cause.splitlines()[0][:300] if cause else "out of store"
    if not trigger.ran:
        said = f"{trigger.what} did not run: {BEFORE} ({head if killed else 'Poly/ML: ' + head})"
    else:
        said = (
            f"{trigger.what} failed: {head}"
            if killed
            else f"{trigger.what} ran out of memory: {head}"
        )
    why = (
        f"{head}, so the server discarded it"
        if killed
        else f"its prover ran out of memory and died (Poly/ML: {head}), so the server discarded it"
    )
    verdict = Verdict(
        memory=True,
        status=503,
        state=State.DISCARDED,
        retry=Retry.UNKNOWN,
        error_kind=None,
        memory_scope=scope,
        detail=(
            f"{said}; {UNDONE[State.DISCARDED]}; this is no verdict on the text. "
            f"{LOCAL_TEXT}. {UNKNOWN_TEXT}"
        ),
        why=why,
        cause=head,
        killed=killed,
        stopped_by="memory_error",
        call_ran=trigger.ran,
        killed_by="signal_9" if signal_9 else None,
        memory_cause=memory_cause,
        memory_record=memory_record,
    )
    body = {**facts.memory, **facts.probe, "memory_scope": scope, **verdict.fields()}
    return dataclasses.replace(verdict, facts=body)


def _gateway_end(record: Record, trigger: Trigger) -> Verdict:
    memory = record.gateway_memory or (record.gateway_killed and record.oom_rose)
    hedged = record.gateway_killed and not record.oom_rose
    cause = (
        hedged_kill("the gateway JVM", record)
        if hedged
        else (record.gateway_cause or "it was judged dead")
    )
    if record.gateway_killed and record.oom_rose:  # the kill rule's fact, never a sender's way
        cause = f"{cause}, {GATEWAY_OOM_ROSE}"
    why = (
        f"the server restarted its gateway ({cause}), and every session on it ended"
        if record.gateway_end == "replaced"
        else f"its gateway ended ({cause}), and every session on it ended"
    )
    return Verdict(
        memory=False,
        status=404,
        state=State.DISCARDED,
        retry=Retry.NEW_SESSION,
        error_kind=None,
        memory_scope="gateway" if memory else None,
        detail=f"the session ended: {why}; open a new session",
        why=why,
        cause=why,
        killed=False,
        stopped_by="memory_error" if memory else "session_lost",
        gateway_end=True,
        call_ran=trigger.ran,
        gateway_killed_by="signal_9" if record.gateway_killed else None,
        memory_cause=(
            "gateway_out_of_memory"
            if record.gateway_memory
            else "kernel_oom_kill"
            if memory
            else "unknown"
            if hedged
            else None
        ),
    )
