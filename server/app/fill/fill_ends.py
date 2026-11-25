"""Why a fill job stopped, and why its final check did not run or did not confirm (fourth fix
round C1; owner, 2026-11-23, Q4: "the server states a memory stop as a field; the LSP reads only
fields, no phrases").

Two fields, each word defined here once (a caller acts on the field, never on a phrase of a
``reason`` or ``error`` text, which stay as they are):

- ``stopped_by``, on the job's status body and on the 404 ``fill_job`` record: who stopped the
  job (``StoppedBy``); null when the job ended by itself (``done``, or an error of its own). The
  first end that stops a job names it (``mark_stopped``); a later one does not change it.
- ``final_check.cause``: why the final check did not run or did not confirm (``CheckCause``);
  null when it confirmed or was not needed. The words of an end that stops the job are the same
  words as in ``stopped_by``. Memory being critical is not a memory error: ``memory_critical``
  says the tier alone kept the load from starting, ``memory_error`` that a memory error did.

A row's ``cut_by`` (fifth fix round C3; ``fill_results.row_facts``) is one of these words too: the
``StoppedBy`` word of the end that left some of the row's work untried (a cancel, a release, a
memory error, …), or ``max_total_s``, ``job_error`` (the job's own exception) or ``load_failed``
(the split pass's reload failed); null when nothing of it was cut. A final check that did not
confirm a found proof is no cut: ``final_check.cause`` says why.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class StoppedBy(str, Enum):
    """Who stopped a fill job (``stopped_by``)."""

    MEMORY_ERROR = "memory_error"  # a memory error: a suspension's stop (at critical), or the
    #                                job's prover ran out of store and died
    CANCEL = "cancel"              # DELETE …/fill_sorries
    RELEASE = "release"            # POST …/release
    CLOSE = "close"                # DELETE …/sessions/{id} (its lease or the admin token)
    REAP = "reap"                  # the idle or abandoned-lease reaper closed the session
    SESSION_LOST = "session_lost"  # the session was discarded: a dead prover, a poisoned
    #                                session, a lost helper session, a gateway restart


class CheckCause(str, Enum):
    """Why the final check did not run or did not confirm (``final_check.cause``)."""

    MAX_TOTAL_S = "max_total_s"          # the job's wall budget ran out before a load or a check
    MEMORY_CRITICAL = "memory_critical"  # the tier was critical (memory management on); no
    #                                      memory error happened
    MEMORY_ERROR = StoppedBy.MEMORY_ERROR.value  # a memory error: its own load's, or a suspension
    RELEASE = StoppedBy.RELEASE.value
    CLOSE = StoppedBy.CLOSE.value
    REAP = StoppedBy.REAP.value
    SESSION_LOST = StoppedBy.SESSION_LOST.value
    JOB_ERROR = "job_error"              # the job's own exception
    LOAD_FAILED = "load_failed"          # a load that timed out, was refused or failed
    SECOND_CHECK = "second_check"        # the second check still disagreed
    LATE_PROOF = "late_proof"            # a proof landed after the final check fixed its text, which
    #                                      had no other cause: no load covered it (LEMMA8-6; a late
    #                                      proof never replaces another cause, owner 2026-11-25)


#: The rows' reason when an end that stops the job names no text of its own (EVAL5-3: a
#: release, a close and the reap each say which it was).
STOP_REASONS: Dict[StoppedBy, str] = {
    StoppedBy.RELEASE: "the session's lease ended with the job",
    StoppedBy.CLOSE: "the session was closed, and the job ended with it",
    StoppedBy.REAP: ("the server closed the session (an idle session, or a lease idle for over "
                     "ISABELLE_MAX_LEASE_AGE), and the job ended with it"),
    StoppedBy.CANCEL: "the job was cancelled",
    StoppedBy.SESSION_LOST: "the job's session was lost",
    StoppedBy.MEMORY_ERROR: "a memory error stopped the job",
}


def mark_stopped(job: Any, by: StoppedBy) -> None:
    """The first end that stops ``job`` names it in ``stopped_by``; a later one does not."""
    if getattr(job, "stopped_by", None) is None:
        job.stopped_by = by


def check_cause(by: Optional[StoppedBy]) -> Optional[CheckCause]:
    """The final check's cause when the end ``by`` kept it from running: the same word. A DELETE
    (``cancel``) runs the check, so it is no cause of its own."""
    if by is None or by is StoppedBy.CANCEL:
        return None
    return CheckCause(by.value)


def word(value: Optional[Enum]) -> Optional[str]:
    """The field's value in a body: the word, or None."""
    return None if value is None else str(value.value)
