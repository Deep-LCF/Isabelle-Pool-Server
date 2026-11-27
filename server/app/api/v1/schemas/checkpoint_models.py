"""Response model of the checkpoint endpoints (``routes/checkpoints.py``)."""

from pydantic import BaseModel


class StateCheckpoint(BaseModel):
    checkpoint_id: int
    timestamp: float
