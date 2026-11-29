"""Session lifecycle: create, acquire, release, info, close, listings, history, stats."""

import asyncio
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header

from server.app.core import metrics
from server.app.core.config import Heap, Server
from server.app.core.logging import get_logger, logging_context
from server.app.errors import Refused, Retry, SessionBusyError, State
from server.app.fill import fill_rows
from server.app.fill.fill_ends import StoppedBy
from server.app.gateway.backend_waits import discard_state_unknown

from ..answers import JSON_DUMPS
from ..deps import (
    HeapPoolDep,
    LeasedSession,
    SessionManagerDep,
    get_session_manager,
    require_admin_token,
    require_lease_id,
)
from ..schemas.answer_fields import (
    ADMIN_TOKEN,
    LEASE_INVALID,
    SESSION_BUSY,
    SESSION_NOT_FOUND,
    failures,
)
from ..schemas.session_models import (
    AdminSessionListResponse,
    CommandHistoryResponse,
    SessionAcquireRequest,
    SessionAcquireResponse,
    SessionCloseResponse,
    SessionCreateRequest,
    SessionInfoResponse,
    SessionListResponse,
    SessionReleaseResponse,
    SessionResponse,
    SessionStatsResponse,
)
from ..serializers import session_status
from ..tags import Tag

router = APIRouter(tags=[Tag.SESSION_POOL])
logger = get_logger(__name__)

#: the failure answers of a route that resolves a session under its lease
LEASED = failures({403: LEASE_INVALID, 404: SESSION_NOT_FOUND})


def _normalise_field(field: Optional[str]) -> Optional[str]:
    if (
        field is None
        or str(field).strip() == ""
        or str(field).lower() in {"null", "none", "default"}
    ):
        return None
    return field


async def _resolve_heap_for_session(
    heap_pool, task_group: str, heap_session: Optional[str], project: Optional[str]
):
    """Resolve + gate a heap for session creation (staleness included: Isabelle's check, a JVM,
    awaited off the event loop).

    Returns (theories, field, session_dirs, dependency_extra): the wrapper states
    the QUALIFIED heap theory names (load-bearing — the document's visible context
    comes from the wrapper), the session starts on field=<heap session name> with
    dirs=[root_dir]. HeapPoolError subclasses carry their HTTP status (mapped in
    main.py)."""
    entry = await heap_pool.resolve_for_session(task_group, heap_session, project)
    theories = [
        f"{entry['session_name']}.{Path(f['path']).stem}" for f in entry.get("theory_files", [])
    ]
    # the build's time too: after a rebuild, an idle session started on the old image (the old
    # code) never matches, so an acquire starts a new one
    dependency_extra = f"{task_group}:{entry['fingerprint']}:{entry.get('built_at')}"
    return theories, entry["session_name"], [entry["root_dir"]], dependency_extra


async def _session_inputs(request, heap_pool):
    """Shared create/acquire preamble → (theories, field, task_group, session_dirs,
    dependency_extra)."""
    theories = request.theories if request.theories else None
    field = _normalise_field(request.field)
    task_group = request.task_group or Heap.DEFAULT_TASK_GROUP
    session_dirs = None
    dependency_extra = None
    if request.heap_session or request.project:
        heap_theories, field, session_dirs, dependency_extra = await _resolve_heap_for_session(
            heap_pool, task_group, request.heap_session, request.project
        )
        # order kept: the later import wins a shared short name
        theories = list(dict.fromkeys((theories or []) + heap_theories))
    return theories, field, task_group, session_dirs, dependency_extra


@router.post("/api/v1/sessions", response_model=SessionResponse)
async def create_session(
    session_manager: SessionManagerDep,
    heap_pool: HeapPoolDep,
    request: Optional[SessionCreateRequest] = None,
):
    if request is None:
        request = SessionCreateRequest()
    theories, field, task_group, session_dirs, dependency_extra = await _session_inputs(
        request, heap_pool
    )

    with logging_context(field=field or "default"):
        logger.info("creating session theories=%s task_group=%s", theories or [], task_group)
        session, lease_id = await session_manager.create_leased_session(
            theories=theories,
            field=field,
            task_group=task_group,
            session_dirs=session_dirs,
            dependency_extra=dependency_extra,
        )
        session.label = request.label

        logger.info(
            "session created session_id=%s lease_id=%s label=%s task_group=%s",
            session.session_id,
            lease_id,
            request.label,
            task_group,
        )
        return SessionResponse(
            session_id=str(session.session_id),
            created_at=session.created_at,
            theories=session.theories or [],
            status=session_status(session),
            lease_id=lease_id,
            label=session.label,
            task_group=task_group,
        )


@router.get("/api/v1/sessions", response_model=SessionListResponse, response_class=JSON_DUMPS)
async def list_sessions(session_manager: SessionManagerDep):
    """Public pool listing. Never carries lease ids: a lease token is an
    ownership proof for mutation endpoints, so publishing it would let any
    caller destroy any session. The full listing lives behind the
    token-gated admin endpoint below."""
    sessions = session_manager.list_sessions()
    logger.debug("listed %s sessions", len(sessions))
    return {"sessions": sessions} if sessions else {"sessions": []}


@router.get(
    "/api/v1/admin/sessions",
    response_model=AdminSessionListResponse,
    response_class=JSON_DUMPS,
    responses=failures({403: ADMIN_TOKEN}),
)
async def list_sessions_admin(
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    session_manager=Depends(get_session_manager),
):
    """Admin pool listing WITH lease ids (for the admin console's force-close).
    Requires ISABELLE_ADMIN_TOKEN configured server-side and a matching
    X-Admin-Token header; 403 when unset or mismatched."""
    require_admin_token(x_admin_token)
    sessions = session_manager.list_sessions(include_lease=True)
    return {"sessions": sessions} if sessions else {"sessions": []}


@router.post("/api/v1/sessions/acquire", response_model=SessionAcquireResponse)
async def acquire_session(
    request: SessionAcquireRequest,
    session_manager: SessionManagerDep,
    heap_pool: HeapPoolDep,
):
    theories, field, task_group, session_dirs, dependency_extra = await _session_inputs(
        request, heap_pool
    )

    with logging_context(field=field or "default"):
        logger.info(
            "acquire_session requested theories=%s reuse_dirty=%s task_group=%s",
            theories or [],
            request.reuse_dirty,
            task_group,
        )

        session, reused, lease_id = await session_manager.acquire_session(
            theories=theories,
            field=field,
            reuse_dirty=request.reuse_dirty,
            task_group=task_group,
            session_dirs=session_dirs,
            dependency_extra=dependency_extra,
        )
        # Label follows the CURRENT holder: applied on every acquire, fresh or
        # reused, so the admin console never shows a stale creator's label.
        session.label = request.label

        logger.info(
            "acquire_session result session_id=%s reused=%s lease_id=%s",
            session.session_id,
            reused,
            lease_id,
        )
        return SessionAcquireResponse(
            session_id=str(session.session_id),
            created_at=session.created_at,
            theories=session.theories or [],
            status=session_status(session),
            reused=reused,
            lease_id=lease_id,
            task_group=task_group,
        )


FILL_CANCELLED_NOTE = (
    "a fill job was running: it was cancelled; fill_job is its last state "
    "(the proofs it found are in its results and patched_text)"
)
DISCARDED_NOTE = (
    "the session's state was unknown (session_poisoned), so it was discarded, not "
    "returned to the pool: create a new session"
)


async def _cancel_fill_job(
    session_manager: Any,
    session_id: str,
    session: Any = None,
    stopped_by: StoppedBy = StoppedBy.CLOSE,
) -> Dict[str, Any]:
    """Cancel + await the session's fill job; what the answer says about it: the job's last
    state and a note, or nothing when no job was running. ``cancel_job`` returns once the job's
    last step has left the session (bounded), so release and both closes may go on at once.
    ``stopped_by``: which end."""
    if not await session_manager.fill.cancel_job(session_id, session, stopped_by=stopped_by):
        return {}
    return {"fill_job": session_manager.fill.fill_status(session_id), "note": FILL_CANCELLED_NOTE}


def closed_answer(told: Dict[str, Any]) -> Dict[str, Any]:
    """A close's own answer: the cancelled job's last state, whose document flag now says the
    closed session's document holds no ``patched_text`` (``fill_rows.ended_record``, as the 404
    records say)."""
    job = told.get("fill_job")
    if not isinstance(job, dict):
        return told
    return {**told, "fill_job": fill_rows.ended_record(job, "the session was closed")}


def _busy_after_cancel(exc: SessionBusyError, told: Dict[str, Any], what: str) -> Exception:
    """The 409 of a release or close that cancelled a fill job and still found the session
    busy: it says the job was cancelled and carries its last state."""
    if not told:
        return exc
    return Refused(
        409,
        "session_busy",
        f"{exc}; its fill job was cancelled first (fill_job is its "
        f"last state); the session was not {what}",
        State.UNCHANGED,
        Retry.AFTER_SECONDS,
        retry_after_s=5,
        **told,
    )


@router.post(
    "/api/v1/sessions/{session_id}/release",
    response_model=SessionReleaseResponse,
    response_model_exclude_unset=True,
    response_class=JSON_DUMPS,
    responses=failures(
        {
            403: LEASE_INVALID,
            404: SESSION_NOT_FOUND,
            409: SESSION_BUSY + " A fill job it cancelled first is in fill_job.",
        }
    ),
)
async def release_session(
    session_id: str,
    session_manager: SessionManagerDep,
    x_lease_id: Optional[str] = Header(None, alias="X-Lease-Id"),
):
    """Release the exclusive lease on a session, returning it to the pool
    for reuse.  Unlike DELETE, the backend stays alive."""
    with logging_context(session_id=session_id):
        lease_id = require_lease_id(x_lease_id)
        # Validate the lease BEFORE touching the job: a caller without the lease must
        # not be able to cancel another client's job.
        session = session_manager.get_session(session_id, lease_id=lease_id, require_lease=True)
        told = await _cancel_fill_job(
            session_manager,
            session_id,
            session,  # a fill job ends with the lease
            StoppedBy.RELEASE,
        )
        logger.info("releasing session lease")
        try:
            session_manager.release_session(session_id, lease_id)
        except SessionBusyError as exc:
            raise _busy_after_cancel(exc, told, "released") from None
        logger.info("session lease released")
        if getattr(session, "poisoned", False):  # never back into the pool
            await asyncio.to_thread(
                discard_state_unknown, session, session_manager, "released while poisoned"
            )
            told["note"] = "; ".join(filter(None, [told.get("note"), DISCARDED_NOTE]))
        return {"success": True, "session_id": session_id, **told}


@router.get(
    "/api/v1/sessions/{session_id}",
    response_model=SessionInfoResponse,
    response_class=JSON_DUMPS,
    responses=LEASED,
)
async def get_session_info(session: LeasedSession):
    logger.debug("fetching session info")
    return {
        "session_id": str(session.session_id),
        "created_at": session.created_at,
        "last_activity": session.last_activity,
        "status": session_status(session),
        "theories": session.theories,
        "loaded_theories": session.loaded_theories,
        "wrapper_theory": session.wrapper_theory,
        "dependency_key": session.dependency_key,
        "commands_executed": len(session.command_history),
        "checkpoints": len(session.checkpoints),
        "verified_theories": session.verified_theories
        if hasattr(session, "verified_theories")
        else [],
        "in_use": session.in_use,
        "active_requests": session.active_request_count,
        "label": session.label,
        "task_group": session.task_group,
        "background_since": getattr(session, "background_since", None),  # a kept document run
    }


@router.delete(
    "/api/v1/sessions/{session_id}",
    response_model=SessionCloseResponse,
    response_model_exclude_unset=True,
    response_class=JSON_DUMPS,
    responses=failures(
        {
            400: "lease_or_admin_token_required: no X-Lease-Id and no matching X-Admin-Token; "
            "nothing was closed.",
            403: LEASE_INVALID,
            404: SESSION_NOT_FOUND,
            409: SESSION_BUSY + " A fill job it cancelled first is in fill_job.",
        }
    ),
)
async def close_session(
    session_id: str,
    x_lease_id: Optional[str] = Header(None, alias="X-Lease-Id"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    session_manager=Depends(get_session_manager),
):
    with logging_context(session_id=session_id):
        lease_id = x_lease_id
        if not lease_id:
            # A session released back to the pool carries NO lease to present,
            # so it is uncloseable by lease check alone. Closing one is an
            # admin action instead: X-Admin-Token against ISABELLE_ADMIN_TOKEN.
            if not (Server.ADMIN_TOKEN and x_admin_token == Server.ADMIN_TOKEN):
                raise Refused(
                    400,
                    "lease_or_admin_token_required",
                    "no X-Lease-Id header, and no matching X-Admin-Token (closing a session "
                    "without its lease is an admin call); nothing was closed",
                    State.UNCHANGED,
                    Retry.CHANGE_INPUT,
                )
            logger.info("force-closing unleased session via admin token")
            told = await _cancel_fill_job(  # authorised: cancel BEFORE the backend stops
                session_manager, session_id
            )
            try:
                await asyncio.to_thread(
                    session_manager.close_session, session_id, require_lease=False
                )
            except SessionBusyError as exc:
                raise _busy_after_cancel(exc, told, "closed") from None
        else:
            logger.info("closing session")
            # Validate the lease BEFORE the job is touched.
            session = session_manager.get_session(session_id, lease_id=lease_id, require_lease=True)
            told = await _cancel_fill_job(session_manager, session_id, session)
            try:
                await asyncio.to_thread(
                    session_manager.close_session, session_id, lease_id=lease_id
                )
            except SessionBusyError as exc:
                raise _busy_after_cancel(exc, told, "closed") from None
        # Destroy is unrecoverable for in-flight work: audit every one.
        metrics.sessions_force_closed.inc()
        logger.warning(
            "session force-closed via DELETE session_id=%s lease_prefix=%s",
            session_id,
            (lease_id or "admin")[:6],
        )
        return {"success": True, **closed_answer(told)}  # a cancelled fill job's last state


@router.get(
    "/api/v1/sessions/{session_id}/history",
    response_model=CommandHistoryResponse,
    response_class=JSON_DUMPS,
    responses=LEASED,
)
async def get_command_history(session_id: str, session: LeasedSession, limit: int = 50):
    history = session.command_history[-limit:]
    logger.debug("returning command history entries=%s", len(history))
    return {
        "session_id": session_id,
        "total_commands": len(session.command_history),
        "history": history,
    }


@router.get(
    "/api/v1/sessions/{session_id}/stats",
    response_model=SessionStatsResponse,
    response_class=JSON_DUMPS,
    responses=LEASED,
)
async def get_session_stats(session_id: str, session: LeasedSession):
    successful = sum(1 for cmd in session.command_history if cmd.get("success"))
    failed = len(session.command_history) - successful
    logger.debug("returning session stats")
    return {
        "session_id": session_id,
        "created_at": session.created_at,
        "duration": time.time() - session.created_at,
        "last_activity": session.last_activity,
        "total_commands": len(session.command_history),
        "successful_commands": successful,
        "failed_commands": failed,
        "success_rate": (successful / len(session.command_history))
        if session.command_history
        else 0,
        "checkpoints_saved": len(session.checkpoints),
    }
