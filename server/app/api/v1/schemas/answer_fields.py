"""Descriptions of the failure-answer fields (owner, 2026-11-17: the caller is told why, the
state left and whether a retry helps; server/app/errors.py)."""

ANSWER_NOTE = ("What the caller must know beyond the verdict: that a failed text stays in the "
               "document, or that the oracle walk could not run (the flags are then assumed).")
ANSWER_ERROR = ("Why the call failed or did nothing; null on success (owner, 2026-11-17: the caller "
                "is told why, the state left and whether a retry helps).")
ANSWER_STATE = ("What the call left when it failed or did nothing: unchanged | rolled_back | kept | "
                "reset | discarded | unknown; null on success.")
NO_WALK = ("null: no walk ran, as in every big-step answer (a build runs none: in the strict mode "
           "its check theory refuses sorry and every oracle; in the permissive mode the build's "
           "own verdict holds, which the text can relax with quick_and_dirty; isolation B4).")
# big-step's request budget (isolation B9: it had no bound and did not cover the waits)
BIGSTEP_TIMEOUT = ("Seconds for the whole request, above 0 and at most the server's cap "
                   "(ISABELLE_REQUEST_TIMEOUT_CAP). The waits for a build slot, or for the same "
                   "text's build sent earlier, count in it, and the build gets what they leave; "
                   "a wait that uses it up answers 409 bigstep_busy (nothing was built).")
ANSWER_RETRY =("Whether a retry can help: safe | after_seconds | larger_timeout | change_input | "
                "new_session | check_state | never; null on success.")
