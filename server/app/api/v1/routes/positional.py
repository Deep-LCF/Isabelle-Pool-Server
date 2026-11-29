"""Position-based (jEdit/LSP-style) read-only queries on the current
document: command at line, goals at line, hover, definition, and the
overlay-driven sledgehammer at a line."""

import time

from fastapi import APIRouter, Query

from server.app.automation.sledgehammer_results import (
    SH_PROVED,
    classify_sledgehammer,
    resting_error,
    resting_retry,
    sledgehammer_fields,
    sledgehammer_resting,
)
from server.app.core.budgets import http_wait_at_s
from server.app.core.logging import get_logger
from server.app.errors import State
from server.app.memory.memory_hooks import checked, track_atps
from server.app.smallstep.session_ops import read_wait_s, run_op

from ..deps import LeasedSession, SessionManagerDep, sledgehammer_slot
from ..schemas.automation_models import SledgehammerAtRequest, SledgehammerAtResponse
from ..schemas.positional_models import (
    CommandAtLineResponse,
    DefinitionResponse,
    DefinitionTarget,
    GoalsResponse,
    HoverResponse,
)
from ..serializers import parse_command_range, parse_located_command, to_ascii
from ..tags import Tag

router = APIRouter()
logger = get_logger(__name__)


@router.get(
    "/api/v1/sessions/{session_id}/command_at_line",
    tags=[Tag.POSITION_QUERIES],
    response_model=CommandAtLineResponse,
)
async def command_at_line(
    session: LeasedSession, session_manager: SessionManagerDep, line: int = Query(..., ge=1)
):
    """Read-only jEdit-style query: the command containing `line` (1-based) of the
    current node. Snapshot-based — the proof script, rollback chain, and command
    history are untouched, and it works past a trailing theory `end`."""
    result = await run_op(
        session,
        checked(lambda: session.command_at_line(line), session, session_manager, "a command read"),
        read_wait_s(),
    )
    return CommandAtLineResponse(
        found=bool(result.get("found", False)),
        kind=result.get("kind"),
        source=result.get("source"),
        range=parse_command_range(result.get("range")),
        error=result.get("error"),
    )


@router.get(
    "/api/v1/sessions/{session_id}/goals", tags=[Tag.POSITION_QUERIES], response_model=GoalsResponse
)
async def goals_at_line(
    session: LeasedSession, session_manager: SessionManagerDep, line: int = Query(..., ge=1)
):
    """Read-only jEdit-style query: rendered goal state before/after the command
    containing `line` (1-based). Snapshot-based like command_at_line. Requires
    show_states on (ISABELLE_SHOW_STATES, default true); goal lists are empty
    otherwise."""
    result = await run_op(
        session,
        checked(lambda: session.goals_at_line(line), session, session_manager, "a goals read"),
        read_wait_s(),
    )
    return GoalsResponse(
        found=bool(result.get("found", False)),
        command=parse_located_command(result.get("command")),
        goals_before=[to_ascii(str(g)) for g in (result.get("goals_before") or [])],
        goals_after=[to_ascii(str(g)) for g in (result.get("goals_after") or [])],
        error=result.get("error"),
    )


@router.get(
    "/api/v1/sessions/{session_id}/hover", tags=[Tag.POSITION_QUERIES], response_model=HoverResponse
)
async def hover_at(
    session: LeasedSession,
    session_manager: SessionManagerDep,
    line: int = Query(..., ge=1),
    col: int = Query(..., ge=1),
):
    """Hover info at a 1-based line/col (UTF-16 columns). Snapshot + Rendering —
    no evaluation, no edits; works at any document position."""
    result = await run_op(
        session,
        checked(lambda: session.hover_at(line, col), session, session_manager, "a hover read"),
        read_wait_s(),
    )
    return HoverResponse(
        found=bool(result.get("found", False)),
        range=parse_command_range(result.get("range")),
        contents=[to_ascii(str(c)) for c in (result.get("contents") or [])],
        error=result.get("error"),
    )


@router.get(
    "/api/v1/sessions/{session_id}/definition",
    tags=[Tag.POSITION_QUERIES],
    response_model=DefinitionResponse,
)
async def definition_at(
    session: LeasedSession,
    session_manager: SessionManagerDep,
    line: int = Query(..., ge=1),
    col: int = Query(..., ge=1),
):
    """Go-to-definition at a 1-based line/col. Heap/source entities resolve to
    file positions; entry-document entities to in-node line ranges."""
    result = await run_op(
        session,
        checked(
            lambda: session.definition_at(line, col), session, session_manager, "a definition read"
        ),
        read_wait_s(),
    )
    targets = [
        DefinitionTarget(**{k: v for k, v in t.items() if k in DefinitionTarget.model_fields})
        for t in (result.get("targets") or [])
        if isinstance(t, dict)
    ]
    return DefinitionResponse(
        found=bool(result.get("found", False)),
        targets=targets,
        error=result.get("error"),
    )


@router.post(
    "/api/v1/sessions/{session_id}/sledgehammer_at",
    tags=[Tag.AUTOMATION],
    response_model=SledgehammerAtResponse,
)
async def sledgehammer_at(
    request: SledgehammerAtRequest,
    session: LeasedSession,
    session_manager: SessionManagerDep,
):
    """Position-explicit sledgehammer (overlay print op; no text edits). Shares
    the server-wide sledgehammer slots with the tip-based endpoint."""
    start = time.time()
    async with (
        sledgehammer_slot(session_manager, http_wait_at_s(request.timeout_s)) as take_slot,
        track_atps(session_manager, session),
    ):
        result = await run_op(
            session,
            checked(
                lambda: session.sledgehammer_at(  # lock, then slot
                    request.line, request.subgoal, request.timeout_s
                ),
                session,
                session_manager,
                "a sledgehammer call",
            ),
            http_wait_at_s(request.timeout_s),
            take_slot,
        )  # the lock, then the slot
    results = [to_ascii(str(r)) for r in (result.get("results") or [])]
    # `found` is not the backend's flag, which is true whenever the overlay
    # answered — including "No proof found". A proof is found only on "Try this:".
    outcome, method = classify_sledgehammer(results, error=result.get("error"))
    resting = sledgehammer_resting(
        results
    )  # found, but not offered (rests on sorry, or its check could not run)
    results, fields = sledgehammer_fields(results)  # structured lines are not shown
    unused = bool(resting) and outcome != SH_PROVED  # what is left, whether a retry helps
    return SledgehammerAtResponse(
        found=outcome == SH_PROVED,
        preplay=fields.get("preplay"),
        results=results,
        error=result.get("error") or (resting_error(resting) if unused else None),
        execution_time=time.time() - start,
        outcome=outcome,
        method=method,
        rests_on_sorry=resting,
        state=State.UNCHANGED.value if unused else None,
        retry=resting_retry(resting) if unused else None,
    )
