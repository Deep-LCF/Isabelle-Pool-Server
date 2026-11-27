"""Request-path memory hooks for the routes that reach the prover and the fill job.

Lives in ``memory`` so the fill job can use it without importing the API layer.

``run_with_memory_hooks`` wraps a backend call IN THE SAME WORKER THREAD (never on the event
loop), right around the call, so a death is found before any undo or reset in the route runs:

- before the call: the pid is known and its process is gone (``/proc`` + start time,
  microseconds): the call is skipped (a corpse would burn the whole subgoal budget);
- the call raised: the dead-prover check (``/proc``, else Isabelle's ``Session.phase``);
- after the call: the same check; then, on the routes that change or run proofs, the prover's
  pid (while unknown) and heap figures (``refresh_memory``).

Each time the prover is seen alive (``/proc``, its pid known: at the call's start and end), the
cgroup's OOM-kill count is kept on the session (``ProverEndState.seen_alive``): a later kill by
signal 9 is a memory death only when the count rose since then (``prover_judge``). A sighting
reads the count first and counts only a prover the kernel does not record as dying
(``session_memory.prover_seen_alive``); only a sighting sets that baseline.

A prover found dead is judged once (``ended``): its records are read and kept on the session
(``prover_records``, the first read wins), the judge (``prover_judge``) gives the answer, kept
beside the record for the discard to reuse, the session is discarded, and the answer is raised: ``ProverDiedOfMemory`` (503) or ``ProverEnded``
(404, or the 200 a report route builds from it). The gateway is asked first: when its JVM process
has exited, every session on it ended with it, and the record is the gateway's end
(``gateway_ended``), not the prover's own. A Py4J network error on a living gateway leaves the
session's state unknown: it is discarded at once and the call answers ``session_poisoned``. A
reset whose new prover did not start (``ResetStartFailed``: the reset stopped the old prover and
the JVM failed to start the new one) is that prover's death: its record is Isabelle's line and the
OOM-kill count against the last sighting, read with no wire call (the wire still names the old
prover), and the one judge answers it. A call whose session the server had already ended (the gateway's replacement, or a discard by
another path) answers that end, on every branch (``ended``).

The routes that only read the prover (the proof state, the facts, the positional reads, the
diagnostic, ``sledgehammer_at``, the checkpoints) use the same checks with no heap read and no JVM
read unless the prover is gone or the call raised (``Call.read_only``).
"""

from __future__ import annotations

import contextlib
import dataclasses
import time
from typing import Any, Callable, Optional, Tuple, TypeVar

from server.app.core.logging import get_logger
from server.app.errors import (ERROR_KIND_SESSION_POISONED, ProverDiedOfMemory, ProverEnded,
                               ResetStartFailed, SessionError, SessionPoisoned)
from server.app.gateway.backend_waits import POISONED_TEXT, discard_state_unknown
from server.app.gateway.repl_backend_gateway import exit_cause
from server.app.memory import prover_records
from server.app.memory.memory_error import facts_now, probe_facts
from server.app.memory.prover_judge import Facts, Trigger, Verdict, judge
from server.app.memory.prover_records import ProverEndState, Record
from server.app.memory.session_memory import (
    check_prover_dead,
    prover_dead,
    prover_seen_alive,
    refresh_memory,
)

logger = get_logger(__name__)

T = TypeVar("T")

@dataclasses.dataclass(frozen=True)
class Call:
    """The hooked call: its words for an answer (``what``), whether its route reports a failed
    run in a 200 result (``reports``: step, chunk, document load), and whether it only reads the
    prover (``read_only``: the death check only)."""

    what: str = "a call on this session"
    reports: bool = False
    read_only: bool = False


def window(session: Any) -> Optional[float]:
    """The start of the session's last hooked call, taken inside its operation: the window of
    that call's own Poly/ML lines (None before any hooked call)."""
    state: ProverEndState = session.prover_end_state
    return state.call_began


def answer(verdict: Verdict) -> SessionError:
    """The judged answer as the error a route raises."""
    if verdict.memory:
        return ProverDiedOfMemory(verdict.detail, verdict=verdict, facts=dict(verdict.facts))
    return ProverEnded(verdict.detail, verdict=verdict)


def seen_alive(session: Any, manager: Any, oom_count: Optional[int] = None) -> None:
    """The prover is seen alive now (``/proc``, running and not dying): the cgroup's OOM-kill
    count of this sighting (``oom_count``, read now when None, always before the ``/proc`` check:
    the kernel raises the count before its kill) is the baseline of a later kill."""
    count = prover_records.oom_count(manager) if oom_count is None else oom_count
    if prover_seen_alive(session):
        session.prover_end_state.seen_alive(count)


#: ``Popen.returncode`` of a JVM killed by signal 9 (directly, or through its launcher's shell).
GATEWAY_KILLED_CODES = (-9, 137)


def gateway_ended(session: Any, manager: Any) -> Optional[Record]:
    """The gateway's end, when its JVM process has exited: every session on it ended with it, so
    this is the session's end record (its kill by signal 9 judged against the session's last
    sighting alive). None while the process runs."""
    gw = manager.gateway
    if gw is None or not gw.has_terminated():
        return None
    rc = gw.process.returncode
    return Record(gateway_end="exited", gateway_cause=exit_cause(rc),
                  gateway_killed=rc in GATEWAY_KILLED_CODES,
                  oom_before=session.prover_end_state.oom_seen,
                  oom_after=prover_records.oom_count(manager))


def record_of(session: Any, manager: Any, window: Optional[float] = None) -> Record:
    """The session's end record, read once and kept on the session (the first read wins): the
    gateway's end when its process has exited, else the dead prover's records. Blocks (bounded):
    a worker thread, before the session is discarded."""
    state: ProverEndState = session.prover_end_state
    if state.record is None:
        try:
            state.record = gateway_ended(session, manager) or prover_records.read(
                session, state, manager, window)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("reading the dead prover's records failed for %s", session.session_id)
            state.record = Record(readable=False, window=window)
    return state.record


def judged(session: Any, manager: Any, trigger: Trigger) -> Verdict:
    """The prover's end, judged for this call from its record, with the memory facts now."""
    record = record_of(session, manager, trigger.since)
    try:
        refresh_memory(session)  # the prover's latest heap figures (Heap_Watch keeps the last)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.debug("heap read after a prover's end failed", exc_info=True)
    memory = facts_now(manager)
    verdict = judge(record, trigger, Facts(tier=memory.get("state"), memory=memory,
                                           probe=probe_facts(session)))
    session.prover_end_state.verdict = verdict  # the discard tells the same end
    return verdict


def ended(session: Any, manager: Any, trigger: Trigger) -> SessionError:
    """The session's prover ended: judge it, discard the session, return the answer. A session
    the server had already ended (its gateway replaced, or a discard by another path) answers
    that end: its ended record, the 404 every later call gets (``manager.missing``), with this
    call's own ``call_ran``: a call that ran is told that it ran and that its result was lost."""
    verdict = judged(session, manager, trigger)
    logger.error("prover died session_id=%s (%s); discarding", session.session_id, verdict.why)
    try:
        discarded = manager.discard_dead(session.session_id)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("discard_dead failed for %s", session.session_id)
        discarded = True
    if discarded is False:  # it had left the pool already: the server's end answers
        gone: SessionError = manager.missing(session.session_id, session.lease_id,
                                             ran=trigger.ran)
        return gone
    return answer(verdict)


def run_with_memory_hooks(
    fn: Callable[[], T], session: Any, session_manager: Any, call: Call = Call()
) -> Tuple[Optional[T], Optional[str]]:
    """Run ``fn`` (a blocking backend call) bracketed by the hooks (module docstring). Returns
    ``(result, override)`` where ``override`` is ``"session_poisoned"`` or None (``result`` None
    then); a prover found ended raises the judged answer. Call it in the operation's thread."""
    began, oom_start = time.time(), prover_records.oom_count(session_manager)
    state: ProverEndState = session.prover_end_state
    state.call_began = began
    trigger = Trigger(what=call.what, reports=call.reports, since=began, ran=False)
    if prover_dead(session):
        raise ended(session, session_manager, trigger)
    seen_alive(session, session_manager, oom_start)  # a sighting only with its pid known
    trigger = dataclasses.replace(trigger, ran=True)
    try:
        result = fn()
    except ResetStartFailed as exc:  # the reset stopped the old prover; the new one did not start
        if state.record is None:  # the gateway first; the wire still names the old prover
            state.record = gateway_ended(session, session_manager) or Record(
                start_failed=exc.line, oom_before=state.oom_seen,
                oom_after=prover_records.oom_count(session_manager), window=began)
        raise ended(session, session_manager, trigger) from None
    except SessionPoisoned:  # a Py4J network error
        if gateway_ended(session, session_manager) is None:  # a living gateway: state unknown
            if call.read_only:
                raise  # the app's handler discards it
            if discard_state_unknown(session, session_manager, "Py4J network error"):
                return None, ERROR_KIND_SESSION_POISONED
        # the gateway's end, or the server had ended the session first (``ended``)
        raise ended(session, session_manager, trigger) from None
    except Exception:
        if check_prover_dead(session):
            raise ended(session, session_manager, trigger) from None
        raise
    dead = prover_dead(session) if call.read_only else check_prover_dead(session)
    if dead:
        raise ended(session, session_manager, trigger)
    if not call.read_only:
        try:
            refresh_memory(session)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("memory hook failed (ignored)")
    seen_alive(session, session_manager)
    return result, None


def checked(fn: Callable[[], T], session: Any, session_manager: Any, what: str) -> Callable[[], T]:
    """``fn`` (a read of the prover) under the death check only, for ``session_ops.run_op``."""
    def run() -> T:
        result, _override = run_with_memory_hooks(fn, session, session_manager,
                                                  Call(what=what, read_only=True))
        return result  # type: ignore[return-value]  # a read-only call has no override
    return run


def override_error(override: Optional[str], fallback: Optional[str]) -> Optional[str]:
    """The error text for a hook override: the poisoned text when nothing more specific was
    reported; otherwise ``fallback``."""
    if override == ERROR_KIND_SESSION_POISONED:
        return fallback or POISONED_TEXT
    return fallback


def track_atps(session_manager: Any, session: Any) -> Any:
    """The manager's ATP-attribution tracker for ``session`` (fill_sorries §1.6),
    or a null context for managers without one (tests, stubs)."""
    track = getattr(session_manager, "track_sledgehammer", None)
    if track is None:
        return contextlib.nullcontext()
    return track(session)


def first_error_text(commands: Any) -> Optional[str]:
    """The first error message of a chunk report's commands, for classification."""
    for c in commands or []:
        for m in c.get("messages") or []:
            if m.get("sev") == "error" and m.get("text"):
                return str(m["text"])
    return None
