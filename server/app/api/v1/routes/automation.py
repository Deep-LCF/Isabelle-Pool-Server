"""Proof automation on the current goal: tip sledgehammer (with the
server-wide sledgehammer slots and their metrics)."""

import time

from fastapi import APIRouter

from server.app.automation.sledgehammer_results import (
    SH_ERROR,
    SH_NOT_RUN,
    SH_PROVED,
    SH_TIMEOUT,
    classify_sledgehammer,
    resting_error,
    resting_retry,
    sledgehammer_fields,
    sledgehammer_resting,
)
from server.app.core import metrics
from server.app.core.budgets import http_wait_tip_s
from server.app.core.logging import get_logger
from server.app.errors import Retry, State
from server.app.memory.memory_hooks import Call, override_error, run_with_memory_hooks, track_atps
from server.app.memory.timeout_facts import timeout_facts
from server.app.smallstep.session_ops import run_op
from server.app.smallstep.unicode_normaliser import ascii_output

from ..deps import LeasedSession, SessionManagerDep, sledgehammer_slot
from ..schemas.automation_models import SledgehammerRequest, SledgehammerResponse
from ..serializers import to_ascii
from ..tags import Tag

router = APIRouter(tags=[Tag.AUTOMATION])
logger = get_logger(__name__)


@router.post("/api/v1/sessions/{session_id}/sledgehammer", response_model=SledgehammerResponse)
async def sledgehammer(
    request: SledgehammerRequest,
    session: LeasedSession,
    session_manager: SessionManagerDep,
):
    logger.info("sledgehammer requested timeout_s=%s", request.timeout_s)
    start = time.time()
    try:
        async with (
            sledgehammer_slot(session_manager, http_wait_tip_s(request.timeout_s)) as take_slot,
            track_atps(session_manager, session),
        ):  # the slot is taken after the session lock
            suggestions, override = await run_op(
                session,
                lambda: run_with_memory_hooks(
                    lambda: list(session.sledgehammer(request.timeout_s)),
                    session,
                    session_manager,
                    Call("a sledgehammer call"),
                ),
                http_wait_tip_s(request.timeout_s),
                take_slot,
            )
    except Exception:
        metrics.sledgehammer_total.labels("failure").inc()
        raise
    finally:
        metrics.sledgehammer_seconds.observe(time.time() - start)
    elapsed = time.time() - start
    if override or suggestions is None:  # state unknown: nothing trustworthy; session discarded
        suggestions = []
    # success means a proof was found ("Try this: ..."), not merely that
    # sledgehammer printed something: "No proof found" is no success.
    outcome, method = classify_sledgehammer(suggestions)
    resting = sledgehammer_resting(
        suggestions
    )  # found, but not offered (rests on sorry, or its check could not run)
    suggestions, fields = sledgehammer_fields(suggestions)  # structured lines are not shown
    found = outcome == SH_PROVED
    error = error_kind = state = retry = None  # the caller is told why nothing ran
    if override:  # the session is gone: not "no proof found"
        outcome, error, error_kind = SH_ERROR, override_error(override, None), override
        state, retry = State.DISCARDED.value, Retry.NEW_SESSION.value
    elif outcome == SH_NOT_RUN:
        error, state, retry = fields.get("reason"), State.UNCHANGED.value, Retry.NEVER.value
    elif outcome == SH_TIMEOUT:  # stopped at the server's budget (reason), or the provers' own
        error, state = fields.get("reason"), State.UNCHANGED.value
        retry = (Retry.CHANGE_INPUT if fields.get("reason") else Retry.LARGER_TIMEOUT).value
    elif resting and outcome != SH_PROVED:  # never `safe`: the same call meets the same
        error, state, retry = resting_error(resting), State.UNCHANGED.value, resting_retry(resting)
    metrics.sledgehammer_total.labels("success" if found else "failure").inc()
    logger.info(
        "sledgehammer finished found=%s suggestions=%s elapsed=%.2f",
        found,
        len(suggestions),
        elapsed,
    )
    return SledgehammerResponse(
        success=found,
        suggestions=[to_ascii(str(s)) for s in suggestions],
        raw_output=(  # state unknown (session_poisoned)
            override_error(override, None) or ""
            if override
            else "\n".join(to_ascii(str(s)) for s in suggestions)
        ),
        execution_time=elapsed,
        outcome=outcome,
        method=method,
        preplay=fields.get("preplay"),
        rests_on_sorry=[dict(r, method=ascii_output(r["method"])) for r in resting],
        error=error,
        error_kind=error_kind,
        state=state,
        retry=retry,
        **await timeout_facts(session_manager, session, retry),
    )
