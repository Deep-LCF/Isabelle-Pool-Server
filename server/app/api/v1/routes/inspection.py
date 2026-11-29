"""Read-only inspection of a session: diagnostic queries, proof state,
subgoals, facts, source. None of these mutate the proof script."""

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from server.app.core.config import Logging, Timeouts
from server.app.core.logging import get_logger
from server.app.errors import Retry, State
from server.app.memory.memory_hooks import checked
from server.app.memory.timeout_facts import timeout_facts
from server.app.smallstep.internal_models import SessionExecutionError
from server.app.smallstep.session_ops import global_facts_wait_s, op_wait_s, read_wait_s, run_op
from server.app.strict.diagnostic_guard import is_query_operation

from ..answers import JSON_DUMPS, failure_response
from ..deps import LeasedSession, SessionManagerDep, editing_session
from ..schemas.answer_fields import (
    BACKEND_ERROR,
    LEASE_INVALID,
    MEMORY_PRESSURE,
    SESSION_BUSY,
    SESSION_NOT_FOUND,
    failures,
)
from ..schemas.inspection_models import (
    DiagnosticRequest,
    DiagnosticResponse,
    FactsResponse,
    ProofStateResponse,
    SourceResponse,
    SubgoalsResponse,
)
from ..serializers import preview, to_ascii
from ..tags import Tag

router = APIRouter(tags=[Tag.INSPECT])
logger = get_logger(__name__)

#: the failure answers of a proof-state read
STATE_READ = failures(
    {
        403: LEASE_INVALID,
        404: SESSION_NOT_FOUND,
        409: SESSION_BUSY,
        502: BACKEND_ERROR + " Nothing was changed; a retry is safe.",
        503: MEMORY_PRESSURE,
    }
)


@router.post("/api/v1/sessions/{session_id}/diagnostic", response_model=DiagnosticResponse)
async def run_diagnostic(
    request: DiagnosticRequest, session: LeasedSession, session_manager: SessionManagerDep
):
    """Run a single READ-ONLY diagnostic command (thm, term, find_theorems, print_*, ...)
    and return its output. The command runs transiently and does not alter the proof. Input
    is gatekept by the DiagnosticRequest validator (allowlist of diagnostic keywords + denylist
    of code-execution/IO commands); rejected input returns HTTP 422 before reaching here."""
    # find_theorems and find_consts run as Isabelle's query operations, which edit no document,
    # so they run while a fill job works on the session; every other command is inserted and
    # removed again, which the fill job's document does not allow (409 fill_in_flight).
    if not is_query_operation(request.command):
        editing_session(session)
    logger.info(
        "diagnostic requested preview=%s",
        preview(request.command, Logging.COMMAND_PREVIEW_CHARS),
    )
    result = await run_op(
        session,
        checked(
            lambda: session.run_diagnostic(request.command, request.timeout),
            session,
            session_manager,
            "a diagnostic",
        ),
        op_wait_s(request.timeout),
    )
    logger.info(
        "diagnostic finished success=%s execution_time=%s",
        getattr(result, "success", False),
        float(getattr(result, "execution_time", 0.0) or 0.0),
    )
    ok = bool(getattr(result, "success", False))
    retry = Retry.LARGER_TIMEOUT if getattr(result, "timed_out", False) else Retry.CHANGE_INPUT
    return DiagnosticResponse(  # a failed query left nothing behind
        success=ok,
        output=to_ascii(getattr(result, "output", None)),
        error=getattr(result, "error", None),
        state=None if ok else State.UNCHANGED.value,
        retry=None if ok else retry.value,
        execution_time=float(getattr(result, "execution_time", 0.0) or 0.0),
        **await timeout_facts(session_manager, session, None if ok else retry.value),
    )


def _read_failed(state: SessionExecutionError) -> JSONResponse:
    """A read the backend could not answer: 502, nothing changed, a retry is safe."""
    return failure_response(
        502,
        "backend_error",
        f"reading the proof state failed: {state.error}; nothing was changed",
        State.UNCHANGED,
        Retry.SAFE,
        execution_time=state.execution_time,
    )


@router.get(
    "/api/v1/sessions/{session_id}/state",
    response_model=ProofStateResponse,
    response_class=JSON_DUMPS,
    responses=STATE_READ,
)
async def get_proof_state(session: LeasedSession, session_manager: SessionManagerDep):
    logger.debug("fetching proof state")
    state = await run_op(
        session,
        checked(session.get_proof_state, session, session_manager, "a proof-state read"),
        Timeouts.PROOF_STATE,
    )
    if isinstance(state, SessionExecutionError):
        logger.warning("proof state fetch failed: %s", state.error)
        return _read_failed(state)
    return ProofStateResponse(
        subgoals=[to_ascii(s) for s in (state.subgoals or [])],
        proof_finished=state.proof_finished,
        pending_qed=state.pending_qed,
        current_theory=state.current_theory,
    )


@router.get(
    "/api/v1/sessions/{session_id}/subgoals",
    response_model=SubgoalsResponse,
    response_class=JSON_DUMPS,
    responses=STATE_READ,
)
async def get_subgoals(session: LeasedSession, session_manager: SessionManagerDep):
    state = await run_op(
        session,
        checked(session.get_proof_state, session, session_manager, "a subgoals read"),
        Timeouts.PROOF_STATE,
    )
    if isinstance(state, SessionExecutionError):
        logger.warning("subgoals fetch failed: %s", state.error)
        return _read_failed(state)
    subgoals = [to_ascii(s) for s in (state.subgoals or [])]
    logger.debug("returning %s subgoals", len(subgoals))
    return {
        "subgoals": subgoals,
        "count": len(subgoals),
        "proof_finished": state.proof_finished,
    }


@router.get("/api/v1/sessions/{session_id}/facts/local", response_model=FactsResponse)
async def get_local_facts(session: LeasedSession, session_manager: SessionManagerDep):
    """Read-only probe: facts in the current local proof context. Transient —
    the proof script, rollback chain, and command history are untouched."""
    facts = [
        to_ascii(f)
        for f in await run_op(
            session,
            checked(session.local_facts, session, session_manager, "a facts read"),
            read_wait_s(),
        )
    ]
    logger.debug("returning %s local facts", len(facts))
    return FactsResponse(facts=facts, count=len(facts))


@router.get("/api/v1/sessions/{session_id}/facts/global", response_model=FactsResponse)
async def get_global_facts(
    session: LeasedSession,
    session_manager: SessionManagerDep,
    limit: int = Query(100, ge=1, le=1000),
):
    """Read-only probe: theory-level facts, sorted by name, capped at ``limit``.
    Transient — the proof script, rollback chain, and command history are untouched."""
    facts = [
        to_ascii(f)
        for f in await run_op(
            session,
            checked(lambda: session.global_facts(limit), session, session_manager, "a facts read"),
            global_facts_wait_s(),
        )
    ]
    logger.debug("returning %s global facts (limit=%s)", len(facts), limit)
    return FactsResponse(facts=facts, count=len(facts))


@router.get(
    "/api/v1/sessions/{session_id}/source",
    response_model=SourceResponse,
    response_class=JSON_DUMPS,
    responses=failures({403: LEASE_INVALID, 404: SESSION_NOT_FOUND, 409: SESSION_BUSY}),
)
async def get_source(session: LeasedSession):
    logger.debug("fetching theory source")
    source_result, current_thy = await run_op(
        session, lambda: (session.get_source(), session.current_thy), read_wait_s()
    )
    source_text = (
        source_result.total_output()
        if hasattr(source_result, "total_output")
        else str(source_result)
    )
    return {"source": source_text, "theory": current_thy}
