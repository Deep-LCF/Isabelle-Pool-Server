"""Response models of the checkpoint endpoints (``routes/checkpoints.py``: save, restore,
rollback)."""

from typing import Literal

from pydantic import BaseModel, Field

from .answer_fields import ALWAYS_TRUE


class StateCheckpoint(BaseModel):
    checkpoint_id: int
    timestamp: float


class CheckpointRestoreResponse(BaseModel):
    success: Literal[True] = Field(description=ALWAYS_TRUE)
    checkpoint_id: int
    message: str


class RollbackResponse(BaseModel):
    success: Literal[True] = Field(description=ALWAYS_TRUE)
    output: str = Field(description="The backend's output of the rollback.")
