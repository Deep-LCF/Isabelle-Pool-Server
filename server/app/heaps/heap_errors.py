"""The heap pool's errors. Each states its answer's four parts (server/app/errors.py: the
caller is told why, the state left and whether a retry helps); heap_pool re-exports them."""

from __future__ import annotations

from typing import Optional

from server.app.errors import Retry, State

__all__ = [
    "HeapPoolError",
    "HeapNotFound",
    "HeapCrossGroup",
    "HeapBuildInProgress",
    "HeapNotReady",
    "HeapCheckFailed",
    "HeapBuildFailed",
    "HeapRejected",
]


class HeapPoolError(Exception):
    """Base error for heap-pool operations; every class states its answer's four parts
    (server/app/errors.py)."""

    status_code = 500
    error_word = "heap_error"
    state = State.UNKNOWN
    retry = Retry.CHECK_STATE
    retry_after_s: Optional[int] = None


class HeapNotFound(HeapPoolError):
    status_code = 404
    error_word = "heap_not_found"
    state = State.UNCHANGED
    retry = Retry.CHANGE_INPUT  # build it first


class HeapCrossGroup(HeapPoolError):
    """The named heap exists, but in another task group (isolation rule)."""

    status_code = 403
    error_word = "heap_cross_group"
    state = State.UNCHANGED
    retry = Retry.NEVER


class HeapBuildInProgress(HeapPoolError):
    """A build of this project is running: nothing was started; poll its status."""

    status_code = 409
    error_word = "heap_build_in_progress"
    state = State.UNCHANGED
    retry = Retry.AFTER_SECONDS
    retry_after_s: Optional[int] = 30


class HeapNotReady(HeapPoolError):
    """Entry exists but is building/failed/stale — not usable for sessions."""

    status_code = 422
    error_word = "heap_not_ready"
    state = State.UNCHANGED
    retry = Retry.CHANGE_INPUT  # rebuild; the raise site says when waiting is enough

    def __init__(self, message: str, *, building: bool = False) -> None:
        super().__init__(message)
        if building:
            self.retry, self.retry_after_s = Retry.AFTER_SECONDS, 30


class HeapCheckFailed(HeapPoolError):
    """Isabelle's check that a heap is current gave no answer (it could not start, ended with
    neither verdict nor error, or ran past its time): nothing was started, and the heap's status
    is unchanged."""

    status_code = 502
    error_word = "heap_check_failed"
    state = State.UNCHANGED
    retry = Retry.UNKNOWN


class HeapBuildFailed(HeapPoolError):
    """The project's build failed (its sources, as Isabelle read them): the client's input."""

    status_code = 422
    error_word = "heap_build_failed"
    state = State.UNCHANGED
    retry = Retry.CHANGE_INPUT


class HeapRejected(HeapPoolError):
    """Input refused by policy: unsafe name, project outside the allowed
    roots, path escaping its container, or code-executing Isar in the
    project sources (ISABELLE_ALLOW_ML_COMMANDS=false)."""

    status_code = 422
    error_word = "heap_rejected"
    state = State.UNCHANGED
    retry = Retry.CHANGE_INPUT
