"""State management: checkpoints, restore, rollback."""

from fastapi import APIRouter

from server.app.core.config import Timeouts
from server.app.core.logging import get_logger
from server.app.errors import Retry, State
from server.app.smallstep.internal_models import CheckpointUnknown, SessionExecutionError
from server.app.smallstep.success_checker import get_error_message
from server.app.smallstep.session_ops import op_wait_s, run_op

from ..answers import failure_response
from server.app.memory.memory_hooks import checked

from ..deps import EditingSession, LeasedSession, SessionManagerDep
from ..schemas.checkpoint_models import StateCheckpoint

router = APIRouter(tags=["checkpoints"])
logger = get_logger(__name__)


@router.post("/api/v1/sessions/{session_id}/checkpoints", response_model=StateCheckpoint)
async def save_checkpoint(session: LeasedSession, session_manager: SessionManagerDep):
    logger.info("saving checkpoint")
    cp = await run_op(
        session,
        checked(session.save_checkpoint, session, session_manager, "a checkpoint save"),
        Timeouts.CHECKPOINT_SAVE + Timeouts.BACKEND_GRACE_S,
    )
    if isinstance(cp, SessionExecutionError):  # the save failed: a 502 through the contract
        return failure_response(
            502,
            "checkpoint_not_saved",
            f"{cp.error}; no checkpoint was saved",
            State.UNCHANGED,
            Retry.SAFE,
        )
    logger.info("checkpoint saved checkpoint_id=%s", getattr(cp, "checkpoint_id", None))
    return StateCheckpoint(
        checkpoint_id=int(getattr(cp, "checkpoint_id")),
        timestamp=float(getattr(cp, "timestamp")),
    )


@router.post("/api/v1/sessions/{session_id}/checkpoints/{checkpoint_id}/restore")
async def restore_checkpoint(
    checkpoint_id: int, session: EditingSession, session_manager: SessionManagerDep
):
    logger.info("restoring checkpoint checkpoint_id=%s", checkpoint_id)
    success = await run_op(
        session,
        checked(
            lambda: session.restore_checkpoint(checkpoint_id),
            session,
            session_manager,
            "a checkpoint restore",
        ),
        Timeouts.CHECKPOINT_RESTORE + Timeouts.BACKEND_GRACE_S,
    )
    ok = success is True
    logger.info("checkpoint restore finished success=%s checkpoint_id=%s", ok, checkpoint_id)
    if ok:
        return {
            "success": True,
            "checkpoint_id": checkpoint_id,
            "message": "State restored successfully",
        }
    reason = getattr(success, "error", None) or "the restore failed"
    if isinstance(success, CheckpointUnknown):  # an unknown id: a 404 through the contract
        return failure_response(
            404,
            "checkpoint_unknown",
            reason,
            State.UNCHANGED,
            Retry.NEVER,
            checkpoint_id=checkpoint_id,
        )
    return failure_response(
        502,
        "backend_error",
        f"{reason}; what the restore changed is unknown",
        State.UNKNOWN,
        Retry.CHECK_STATE,
        checkpoint_id=checkpoint_id,
    )


@router.post("/api/v1/sessions/{session_id}/rollback")
async def rollback(session: EditingSession, session_manager: SessionManagerDep):
    logger.info("rolling back latest command")
    result = await run_op(
        session, checked(session.rollback, session, session_manager, "a rollback"), op_wait_s()
    )
    output = result.total_output() if hasattr(result, "total_output") else ""
    why = get_error_message(result)  # the backend rolled nothing back: refused
    if why:
        return failure_response(
            409,
            "nothing_to_roll_back",
            f"{why}; nothing was rolled back",
            State.UNCHANGED,
            Retry.NEVER,
            success=False,
            output=output,
        )
    return {"success": True, "output": output}
