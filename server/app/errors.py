"""Errors that reach callers, and the one shape every failure answer takes.

The rule: every call that fails or does nothing tells the caller why, the
state it left (``State``) and whether a retry can help (``Retry``). Every class here states all
four (``status``, ``error_word``, ``state``, ``retry``) in its own body, so no class inherits a
guess; a raise site may override ``state`` and ``retry`` when it knows better
(tests/repo/test_caller_contract.py)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class State(str, Enum):
    """What the call left behind."""

    UNCHANGED = "unchanged"  # nothing ran or changed
    ROLLED_BACK = "rolled_back"  # the text ran and was removed: the document is as before
    KEPT = "kept"  # the text stays in the document (failed, or still running)
    RESET = "reset"  # the whole document was reset
    DISCARDED = "discarded"  # the session was ended
    UNKNOWN = "unknown"  # a wait ended while the backend still ran


class Retry(str, Enum):
    """Whether a retry can help, and how."""

    SAFE = "safe"  # repeat the same call as it is
    AFTER_SECONDS = "after_seconds"  # repeat it after ``retry_after_s`` (Retry-After)
    LARGER_TIMEOUT = "larger_timeout"  # repeat it with a larger timeout
    CHANGE_INPUT = "change_input"  # the same input fails again: change it
    NEW_SESSION = "new_session"  # this session is gone: open a new one
    CHECK_STATE = "check_state"  # read the session's state before repeating anything
    NEVER = "never"  # no retry can help
    UNKNOWN = "unknown"  # the server cannot tell whether a retry helps (memory):
    #                                    the caller decides from the facts, no wait is advised


#: The ``error_kind`` words a step, chunk or document result carries (null for a plain failure).
ERROR_KIND_MEMORY = "memory"  # the ML runtime ran out of memory
ERROR_KIND_PROVER_DIED = "prover_died"
ERROR_KIND_PROBE_FAILED = "probe_failed"  # a post-report probe failed
ERROR_KIND_SESSION_POISONED = "session_poisoned"  # the state is unknown: the session was discarded

CONTRACT_FIELDS = ("error", "detail", "state", "retry", "retry_after_s")
MEMORY_CHECK = "/api/v1/memory"  # where a memory answer's caller reads the memory


def failure_body(
    error: str,
    detail: Any,
    state: State,
    retry: Retry,
    retry_after_s: Optional[int] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The body of every failure answer: ``error`` (a word to branch on), ``detail`` (why, for
    people), ``state``, ``retry`` and, for ``after_seconds``, ``retry_after_s``. ``extra``
    adds fields; it can never replace one of these (an error class renames a clashing fact)."""
    body: Dict[str, Any] = {k: v for k, v in (extra or {}).items() if k not in CONTRACT_FIELDS}
    body.update(error=error, detail=detail, state=State(state).value, retry=Retry(retry).value)
    if retry_after_s is not None:
        body["retry_after_s"] = retry_after_s
    return body


class SessionError(Exception):
    """A session-layer failure the server could not classify further: 500, state unknown."""

    status = 500
    error_word = "session_error"
    state = State.UNKNOWN
    retry = Retry.CHECK_STATE
    retry_after_s: Optional[int] = None
    timed_out = False  # the failing step's own budget expired (a header step's)

    def __init__(
        self,
        message: str | None = None,
        *,
        error: str | None = None,
        execution_time: float | None = None,
        state: State | None = None,
        retry: Retry | None = None,
    ) -> None:
        detail = error or message or self.__class__.__name__
        super().__init__(detail)
        self.error = detail
        self.execution_time = execution_time
        if state is not None:
            self.state = state
        if retry is not None:
            self.retry = retry

    def extra(self) -> Dict[str, Any]:
        """Fields the failure body carries beside the four."""
        return {}


class Refused(SessionError):
    """A route's own refusal, every part given at the raise site."""

    status = 400
    error_word = "refused"
    state = State.UNCHANGED
    retry = Retry.NEVER

    def __init__(
        self,
        status: int,
        error_word: str,
        detail: str,
        state: State,
        retry: Retry,
        retry_after_s: Optional[int] = None,
        **extra: Any,
    ) -> None:
        super().__init__(error=detail, state=state, retry=retry)
        self.status, self.error_word, self.retry_after_s = status, error_word, retry_after_s
        self._extra = extra

    def extra(self) -> Dict[str, Any]:
        return dict(self._extra)


class HeaderTimedOut(SessionError):
    """A theory header whose own step budget expired (``SessionError.timed_out``): the step was
    undone (``state``: rolled back, or the load's reset), so no verdict on the imports; a larger
    timeout may help. The route adds the memory facts every timed-out answer carries."""

    status = 504
    error_word = "header_timed_out"
    state = State.ROLLED_BACK
    retry = Retry.LARGER_TIMEOUT

    def __init__(
        self, message: str, state: State = State.ROLLED_BACK, facts: Optional[Dict[str, Any]] = None
    ) -> None:
        super().__init__(error=message, state=state, retry=Retry.LARGER_TIMEOUT)
        self._facts = dict(facts or {})

    def extra(self) -> Dict[str, Any]:
        return dict(self._facts)

    def with_facts(self, facts: Dict[str, Any]) -> "HeaderTimedOut":
        """The same answer with ``facts`` (``memory_state``, ``heap_mb``, ``probe_age_s``)."""
        return HeaderTimedOut(str(self.error or self), self.state, {**self._facts, **facts})


class SessionNotFound(SessionError):
    status = 404
    error_word = "session_not_found"
    state = State.UNCHANGED
    retry = Retry.NEVER


class SessionGone(SessionNotFound):
    """A session the server ended (closed, reaped, evicted, its prover died, its gateway
    restarted): the 404 says when and why, and carries the last state of a fill job it ran
    (``fill_job``)."""

    status = 404
    error_word = "session_gone"
    state = State.DISCARDED
    retry = Retry.NEW_SESSION

    def __init__(self, message: str, extra: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self._extra = dict(extra or {})

    def extra(self) -> Dict[str, Any]:
        return dict(self._extra)


class ProverEnded(SessionGone):
    """The session's prover was found ended by the memory hooks around a backend call
    (``memory.memory_hooks``): the session was discarded, and ``verdict`` is the judge's answer
    (``memory.prover_judge``). A 404 ``session_gone``; the three routes that report a failed run
    in their result answer a 200 from the verdict instead."""

    status = 404
    error_word = "session_gone"
    state = State.DISCARDED
    retry = Retry.NEW_SESSION

    def __init__(self, message: str, verdict: Any = None) -> None:
        super().__init__(message)
        self.verdict = verdict

    def extra(self) -> Dict[str, Any]:
        """The judge's fields (``killed_by``, ``memory_cause``, ``memory_record``, ``call_ran``)."""
        return {**super().extra(), **(self.verdict.fields() if self.verdict is not None else {})}


class SessionPoisoned(SessionNotFound):
    """A Py4J network error on a worker call: the JVM's state for this session is
    unknown, so the session is refused and discarded."""

    status = 404
    error_word = "session_poisoned"
    state = State.DISCARDED
    retry = Retry.NEW_SESSION

    def extra(self) -> Dict[str, Any]:
        return {"error_kind": "session_poisoned"}


class ResetStartFailed(SessionPoisoned):
    """A reset stopped the old prover and the JVM raised while it started the new one: no prover
    runs. ``line`` is Isabelle's line of the failure. Inside the memory hooks it is judged as the
    prover's death (``memory_hooks``); outside them it answers as ``SessionPoisoned``."""

    status = 404
    error_word = "session_poisoned"
    state = State.DISCARDED
    retry = Retry.NEW_SESSION

    def __init__(self, message: str, line: str = "") -> None:
        super().__init__(message)
        self.line = line


class BackendTimeout(SessionError, TimeoutError):
    """A backend call did not answer within its wall budget (the Py4J future
    wait in `Session._call_backend`). Also a `TimeoutError`, so callers that
    already catch the builtin keep working. Mapped to 504 by main.py so the
    client learns *what* ran out of time instead of the generic 500 that the
    uncaught builtin produces."""

    status = 504
    error_word = "backend_timeout"
    state = State.UNCHANGED  # the job had not started: it was never run
    retry = Retry.SAFE


class BackendRunningTimeout(BackendTimeout):
    """A backend call's wait expired while it ran: it may still finish in the backend,
    unchecked. The strict mode discards the session; a 504 otherwise."""

    status = 504
    error_word = "backend_timeout_running"
    state = State.UNKNOWN
    retry = Retry.CHECK_STATE


class BackendError(SessionError):
    """The backend raised an error the server has no other word for: 502 with Isabelle's own
    line (never the Java stack). What it changed is unknown."""

    status = 502
    error_word = "backend_error"
    state = State.UNKNOWN
    retry = Retry.CHECK_STATE


class SnapshotOutdated(SessionError):
    """The backend refused to read an outdated snapshot (the document was still being
    updated): nothing was read and nothing changed, so a retry is safe. 409
    ``snapshot_outdated``."""

    status = 409
    error_word = "snapshot_outdated"
    state = State.UNCHANGED
    retry = Retry.AFTER_SECONDS
    retry_after_s: Optional[int] = 1


class ImportsNotCovered(SessionError):
    """enter_theory asked for imports the session's context does not include:
    IPS fixes a session's theory context when it is acquired, and the imports
    of a theory header only gate loading, so the theory would be checked
    without them. 409."""

    status = 409
    error_word = "imports_not_covered"
    state = State.UNCHANGED
    retry = Retry.NEW_SESSION

    def __init__(self, uncovered: list[str], session_theories: list[str]) -> None:
        super().__init__(
            error=(
                f"imports not covered by this session's theories {session_theories}: "
                f"{uncovered}; acquire a session with these imports"
            )
        )
        self.uncovered = list(uncovered)
        self.session_theories = list(session_theories)

    def extra(self) -> Dict[str, Any]:
        return {"uncovered": self.uncovered, "session_theories": self.session_theories}


class HeaderFailed(SessionError):
    """enter_theory's generated header was rejected by Isabelle: an import that
    cannot be loaded, an illegal or malformed name. The client's input, not a
    server failure: 422."""

    status = 422
    error_word = "header_failed"
    state = State.KEPT  # the raise site says which
    retry = Retry.CHANGE_INPUT

    def extra(self) -> Dict[str, Any]:
        return {"message": str(self)}


class HeaderUnreadable(SessionError):
    """A theory header Isabelle's ``Thy_Header`` cannot read: Isabelle's own error. The
    client's input, read without a session: 422, nothing changed."""

    status = 422
    error_word = "header_unreadable"
    state = State.UNCHANGED
    retry = Retry.CHANGE_INPUT


class TheoryNameRefused(SessionError):
    """A big-step ``theory_name`` that Isabelle resolves to a global theory (``Main``,
    ``Complex_Main``, ``Pure``, ...): the build would check the library's theory, not the
    submitted file. The client's input: 422."""

    status = 422
    error_word = "theory_name_refused"
    state = State.UNCHANGED
    retry = Retry.CHANGE_INPUT


class StrictRefused(SessionError):
    """The strict mode's door check refused a text: a cheat word or an unnamed
    goal, found by Isabelle's lexer with the theory's keywords; or the walk refused it. Nothing
    ran, what ran was rolled back, or the document was reset: the raise site says which
    (``state``). 422."""

    status = 422
    error_word = "strict_refused"
    state = State.UNCHANGED
    retry = Retry.CHANGE_INPUT
    STATE_TEXT = {
        State.UNCHANGED: "nothing ran; the document is unchanged",
        State.ROLLED_BACK: "the text was rolled back; the document is as before it",
        State.RESET: "the document was reset; it is empty now",
    }

    def __init__(self, findings: list[str], state: State = State.UNCHANGED) -> None:
        self.findings = list(findings)
        super().__init__(
            "IPS strict check: not accepted in strict mode ("
            + self.STATE_TEXT[state]
            + "; the same text is refused again):\n"
            + "\n".join("  " + f for f in self.findings),
            state=state,
        )

    def extra(self) -> Dict[str, Any]:
        return {"findings": self.findings}


class SessionStartError(SessionError):
    """A new session could not start; nothing was created."""

    status = 500
    error_word = "session_start_failed"
    state = State.UNCHANGED
    retry = Retry.SAFE


class GatewayUnavailable(SessionError):
    status = 503
    error_word = "gateway_unavailable"
    state = State.UNCHANGED
    retry = Retry.AFTER_SECONDS
    retry_after_s: Optional[int] = 10


class PoolExhausted(SessionError):
    """Raised when the session pool is full and all sessions are actively
    processing requests, so no eviction candidate is available."""

    status = 503
    error_word = "pool_full"
    state = State.UNCHANGED
    retry = Retry.UNKNOWN  # no wait advised: the caller decides


class MemoryPressure(PoolExhausted):
    """Raised when memory admission refuses new work (session create/acquire,
    big-step or heap build). Carries the structured facts the 503 body shows:
    numbers, state, and the sessions involved — never lease ids. The wording of
    any advice is the client's (MCP's) job."""

    status = 503
    error_word = "memory_pressure"
    state = State.UNCHANGED
    retry = Retry.UNKNOWN  # no wait advised: the caller decides

    def __init__(
        self,
        message: str | None = None,
        *,
        facts: dict[str, object] | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(message, **kwargs)  # type: ignore[arg-type]
        self.facts: dict[str, object] = dict(facts or {})

    def extra(self) -> Dict[str, Any]:
        """The memory facts; their tier is ``memory_state`` here, since ``state`` is the
        call's (nothing was admitted)."""
        facts = {k: v for k, v in self.facts.items() if k not in ("state", "retry_after_s")}
        if "state" in self.facts:
            facts["memory_state"] = self.facts["state"]
        facts.setdefault("memory_scope", "container")  # an admission refusal: no room
        facts.setdefault("check", MEMORY_CHECK)
        return facts


class ProverDiedOfMemory(MemoryPressure):
    """The session's prover was found dead of memory by the memory hooks (the judge's memory
    death): 503 ``memory_pressure``, ``state: discarded``; ``verdict`` is the judge's answer."""

    status = 503
    error_word = "memory_pressure"
    state = State.DISCARDED
    retry = Retry.UNKNOWN

    def __init__(
        self,
        message: str | None = None,
        *,
        verdict: Any = None,
        facts: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message, facts=facts)
        self.verdict = verdict


#: The two answers of a prover found ended (``memory.memory_hooks``).
PROVER_ENDED = (ProverEnded, ProverDiedOfMemory)


class SessionLeaseError(SessionError):
    """Raised when a caller uses an invalid or missing lease token."""

    status = 403
    error_word = "lease_invalid"
    state = State.UNCHANGED
    retry = Retry.NEVER


class SessionBusyError(SessionError):
    """Another operation holds the session, or a release / close met work in flight: nothing
    was done."""

    status = 409
    error_word = "session_busy"
    state = State.UNCHANGED
    retry = Retry.AFTER_SECONDS
    retry_after_s: Optional[int] = 5


class SlotsBusyError(SessionBusyError):
    """Every sledgehammer slot stayed in use for the request's wait: a shortage of the
    server-wide slots, not of this session. Nothing ran."""

    status = 409
    error_word = "sledgehammer_slots_busy"
    state = State.UNCHANGED
    retry = Retry.AFTER_SECONDS
    retry_after_s: Optional[int] = 5


class BigStepBusy(SessionBusyError):
    """A big-step request's timeout ran out while it waited for a build slot, or for the same
    text's build sent before it. Nothing was built."""

    status = 409
    error_word = "bigstep_busy"
    state = State.UNCHANGED
    retry = Retry.AFTER_SECONDS
    retry_after_s: Optional[int] = 5

    def __init__(self, message: str, *, memory: bool = False) -> None:
        """``memory``: the memory admission check did not finish in time, a memory answer:
        ``retry: unknown`` with its scope and where to look, no wait; the slot and lock
        reasons keep ``after_seconds``."""
        super().__init__(message, retry=Retry.UNKNOWN if memory else None)
        self.memory = memory
        if memory:
            self.retry_after_s = None

    def extra(self) -> Dict[str, Any]:
        return {"memory_scope": "unknown", "check": MEMORY_CHECK} if self.memory else {}


class BigStepTimeCut(SessionError):
    """A big-step build timed out after the request's waits (a build slot, the same text's
    build, the memory admission, Isabelle's global-theory table) had used more of its timeout
    than the setup allowance (``build_verify.setup_allowance``: max(1 s, 5 % of the timeout)):
    the build did not have its full time, so its timeout is the server's fault, not a verdict
    on the text. The build was killed; nothing was verified or kept. Not ``internal_error``:
    the state is known."""

    status = 503
    error_word = "bigstep_time_cut"
    state = State.UNCHANGED
    retry = Retry.UNKNOWN  # no wait advised: the caller decides

    def __init__(
        self,
        message: str,
        *,
        build_s: float | None = None,
        waited_s: float | None = None,
        timeout_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.facts = {"build_s": build_s, "waited_s": waited_s, "timeout_s": timeout_s}

    def extra(self) -> Dict[str, Any]:
        """How long the build ran, how long the waits took, and the request's timeout (s)."""
        return {k: round(v, 3) for k, v in self.facts.items() if v is not None}


class BuildKilled(SessionError):
    """A big-step build whose process was killed by signal 9 while the container's OOM-kill count
    did not rise, or could not be compared (``memory.build_memory``): the server cannot tell who
    sent the signal, so the answer is no verdict on the text and no memory error. Nothing was
    verified or kept; ``killed_by`` and ``memory_cause`` are the fields of the sessions' kill rule
    (``memory.prover_judge``)."""

    status = 503
    error_word = "build_killed"
    state = State.UNCHANGED
    retry = Retry.UNKNOWN  # no wait advised: the caller decides

    def extra(self) -> Dict[str, Any]:
        """The kill's fields: killed by signal 9, the cause unknown."""
        return {"killed_by": "signal_9", "memory_cause": "unknown"}
