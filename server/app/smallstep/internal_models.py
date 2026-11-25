from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class SessionStatus(str, Enum):
    ACTIVE = "active"
    CLOSED = "closed"


class SmallStepExecuteResult(BaseModel):
    success: bool
    output: Optional[str] = None
    error: Optional[str] = None
    subgoal_error: Optional[str] = None
    subgoals: List[str]
    execution_time: float
    # The step's errors and warnings with their severity (REPL-25, D9)
    messages: List[Dict[str, str]] = Field(default_factory=list)
    # The backend kept the step's text in the node (Scala `Repl_Result.in_node`; round 3 W-round
    # review IR-60): false after a timeout, a strict rollback or a step after `end`. Internal.
    in_node: bool = False
    inserted: bool = False   # the backend inserted the text (it may have been discarded since)
    timed_out: bool = False  # the step's budget expired, so the backend discarded it


class BigStepExecuteResult(BaseModel):
    success: bool
    output: Optional[str] = None
    error: Optional[str] = None
    execution_time: float
    subgoals: List[str] = Field(default_factory=list)
    mode: str = "strict_full"
    theory_verified: bool = False
    # caller-reporting G31: a server fault is no verdict on the text; how a retry can help
    error_kind: Optional[str] = None
    retry: str = "change_input"


class SessionExecutionError(BaseModel):
    execution_time: float
    error: str


class CheckpointUnknown(SessionExecutionError):
    """A restore of a checkpoint this session does not hold (never saved here, or dropped by a
    document load or reset since): nothing was restored. The route answers 404
    ``checkpoint_unknown`` (owner, review CR-3)."""


class ProofState(BaseModel):
    subgoals: List[str]
    proof_finished: bool
    pending_qed: bool = False
    current_theory: str


class CheckPointInfo(BaseModel):
    checkpoint_id: int
    timestamp: float
