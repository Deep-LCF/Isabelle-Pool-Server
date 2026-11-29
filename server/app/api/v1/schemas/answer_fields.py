"""Descriptions of the failure-answer fields (the caller is told why, the state left and
whether a retry helps; server/app/errors.py), and the failure answer's model for a route's
``responses=``."""

from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field

from server.app.core.config import Timeouts

ANSWER_NOTE = (
    "What the caller must know beyond the verdict: that a failed text stays in the "
    "document, or that the oracle walk could not run (the flags are then assumed)."
)
ANSWER_ERROR = (
    "Why the call failed or did nothing; null on success (the caller "
    "is told why, the state left and whether a retry helps)."
)
ANSWER_STATE = (
    "What the call left when it failed or did nothing: unchanged | rolled_back | kept | "
    "reset | discarded | unknown; null on success."
)
NO_WALK = (
    "null: no walk ran, as in every big-step answer (a build runs none: in the strict mode "
    "its check theory refuses sorry and every oracle; in the permissive mode the build's "
    "own verdict holds, which the text can relax with quick_and_dirty), and "
    "in a step, chunk or load whose prover ended (error_kind prover_died: no check ran)."
)
# big-step's request budget: bounded, and it covers the waits; a build that timed out without
# its full time is the server's error
BIGSTEP_TIMEOUT = (
    "Seconds for the whole request, above 0 and at most the server's cap "
    "(ISABELLE_REQUEST_TIMEOUT_CAP). The waits for a build slot, for the same text's build sent "
    "earlier, for the memory admission and for Isabelle's global-theory table count in it, and "
    "the build gets what they leave; a wait that uses it up answers 409 bigstep_busy (nothing was "
    "built). A build that times out answers in one of two ways. When the waits took at most "
    f"the larger of {Timeouts.BIGSTEP_SETUP_ALLOWANCE_S:g} s and "
    f"{Timeouts.BIGSTEP_SETUP_ALLOWANCE_FRACTION:.0%} of the timeout, the build had its full "
    "time: 200, success false, state unchanged, retry larger_timeout (the text did not build in "
    "this time). When they took more, the build did not have its full time: 503 "
    "bigstep_time_cut, state unchanged, retry unknown (no wait advised); its detail says how "
    "long the build ran and the waits took; nothing was verified, so it is no verdict on the text."
)
RETRY_WORDS = (
    "Whether a retry can help: safe | after_seconds | larger_timeout | change_input | "
    "new_session | check_state | never | unknown (the server cannot tell; the caller "
    "decides from the facts)"
)
ANSWER_RETRY = RETRY_WORDS + "; null on success."

# A timed-out answer's memory facts (``memory/timeout_facts.py``): the server cannot tell why a run
# was slow, so it gives what it has and the caller decides.
TIMEOUT_MEMORY_STATE = (
    "Only when retry is larger_timeout: the server's memory tier (ok | warning | critical | "
    "unknown) on a fresh reading when the call ended. Neither the server nor Isabelle records why "
    "a run was slow; this and the heap reading are the facts the server has, and the caller "
    "decides whether a larger timeout or less memory pressure comes first. null otherwise."
)
TIMEOUT_HEAP_MB = (
    "Only when retry is larger_timeout: the session's prover's latest ML heap (Poly/ML "
    "size_heap, MB) from Isabelle's statistics stream; null when none was read, and for a "
    "big-step build (no session)."
)
TIMEOUT_PROBE_AGE = "The age (s) of that heap reading; null with heap_mb."


class FailureAnswer(BaseModel):
    """A failure answer's body (``api/v1/answers.py``, ``errors.failure_body``): why the call
    failed or did nothing, what it left and whether a retry helps, beside the facts its error
    word carries (more fields, named by the error)."""

    model_config = ConfigDict(extra="allow")

    error: str = Field(description="A word to branch on, e.g. session_gone, session_busy.")
    detail: Any = Field(description="Why, for people.")
    state: str = Field(
        description="What the call left: unchanged | rolled_back | kept | reset | discarded | "
        "unknown."
    )
    retry: str = Field(description=RETRY_WORDS + ".")
    retry_after_s: Optional[int] = Field(
        default=None,
        description="With retry after_seconds: the seconds to wait (also the Retry-After header).",
    )


# A 2xx answer whose ``success`` cannot be false: the route answers every failure with a
# failure answer (tests/api/test_outcomes.py).
ALWAYS_TRUE = "Always true: a failure is a 4xx or 5xx answer (FailureAnswer)."

# The failure answers several routes share, for their ``responses=``.
LEASE_INVALID = "lease_invalid: no X-Lease-Id header, or not this session's lease; nothing ran."
SESSION_NOT_FOUND = (
    "session_not_found, or session_gone (the server ended the session: when and why) or "
    "session_poisoned (its state was unknown, so it was discarded); nothing ran."
)
SESSION_BUSY = (
    "session_busy: another operation held the session for the request's wait; nothing ran "
    "(Retry-After)."
)
FILL_IN_FLIGHT = (
    "fill_in_flight: a fill_sorries job works on the session's document; nothing ran. Also "
    "session_busy."
)
MEMORY_PRESSURE = (
    "memory_pressure: the call's own memory error (Poly/ML's out-of-store line, or a prover "
    "found dead whose records show memory); retry unknown."
)
BACKEND_ERROR = "backend_error: the prover could not answer; Isabelle's own line."
ADMIN_TOKEN = (
    "admin_token_required: no admin token is configured, or X-Admin-Token is missing or "
    "wrong; nothing was done."
)


def failures(by_status: Dict[int, str]) -> Dict[int | str, Dict[str, Any]]:
    """A route's ``responses=`` for its failure answers, by status: what each one says."""
    return {
        status: {"model": FailureAnswer, "description": why} for status, why in by_status.items()
    }
