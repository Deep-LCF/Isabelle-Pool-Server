"""Descriptions of the failure-answer fields (owner, 2026-11-17: the caller is told why, the
state left and whether a retry helps; server/app/errors.py)."""

from server.app.core.config import Timeouts

ANSWER_NOTE = ("What the caller must know beyond the verdict: that a failed text stays in the "
               "document, or that the oracle walk could not run (the flags are then assumed).")
ANSWER_ERROR = ("Why the call failed or did nothing; null on success (owner, 2026-11-17: the caller "
                "is told why, the state left and whether a retry helps).")
ANSWER_STATE = ("What the call left when it failed or did nothing: unchanged | rolled_back | kept | "
                "reset | discarded | unknown; null on success.")
NO_WALK = ("null: no walk ran, as in every big-step answer (a build runs none: in the strict mode "
           "its check theory refuses sorry and every oracle; in the permissive mode the build's "
           "own verdict holds, which the text can relax with quick_and_dirty; isolation B4), and "
           "in a step, chunk or load whose prover ended (error_kind prover_died: no check ran).")
# big-step's request budget (isolation B9: it had no bound and did not cover the waits; round 2
# B3, owner Q2 = (c): a build that timed out without its full time is the server's error)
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
    "long the build ran and the waits took; nothing was verified, so it is no verdict on the text.")
ANSWER_RETRY =("Whether a retry can help: safe | after_seconds | larger_timeout | change_input | "
                "new_session | check_state | never | unknown (the server cannot tell; the caller "
                "decides from the facts); null on success.")

# A timed-out answer's memory facts (``memory/timeout_facts.py``): the server cannot tell why a run
# was slow, so it gives what it has and the caller decides.
TIMEOUT_MEMORY_STATE = (
    "Only when retry is larger_timeout: the server's memory tier (ok | warning | critical | "
    "unknown) on a fresh reading when the call ended. Neither the server nor Isabelle records why "
    "a run was slow; this and the heap reading are the facts the server has, and the caller "
    "decides whether a larger timeout or less memory pressure comes first. null otherwise.")
TIMEOUT_HEAP_MB = (
    "Only when retry is larger_timeout: the session's prover's latest ML heap (Poly/ML "
    "size_heap, MB) from Isabelle's statistics stream; null when none was read, and for a "
    "big-step build (no session).")
TIMEOUT_PROBE_AGE = "The age (s) of that heap reading; null with heap_mb."
