"""Request and response models of the inspection endpoints (``routes/inspection.py``: the proof
state, the subgoals, the facts, the source, a diagnostic command)."""

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from server.app.core.config import Timeouts
from server.app.strict.diagnostic_guard import validate_diagnostic_command

from .answer_fields import (
    ANSWER_RETRY,
    ANSWER_STATE,
    TIMEOUT_HEAP_MB,
    TIMEOUT_MEMORY_STATE,
    TIMEOUT_PROBE_AGE,
)


class ProofStateResponse(BaseModel):
    subgoals: List[str]
    proof_finished: bool
    pending_qed: bool = False
    current_theory: str


class SubgoalsResponse(BaseModel):
    subgoals: List[str]
    count: int
    proof_finished: bool


class SourceResponse(BaseModel):
    source: str = Field(description="The session's theory text as the prover holds it.")
    theory: Optional[str] = Field(description="The current theory's name.")


class FactsResponse(BaseModel):
    facts: List[str]
    count: int


class DiagnosticRequest(BaseModel):
    command: str = Field(
        description="A single READ-ONLY Isabelle diagnostic command: thm, term, prop, typ, "
        "prf, find_theorems, find_consts, or any print_*/find_* inspector. The command runs "
        "transiently (it does NOT alter the proof script). Code-executing / IO commands (ML, "
        "setup, *_file, ...) are rejected with HTTP 422.",
    )
    timeout: Optional[float] = Field(
        default=Timeouts.COMMAND_DEFAULT, gt=0, le=Timeouts.REQUEST_CAP_S
    )

    @field_validator("command")
    @classmethod
    def _gatekeep_command(cls, v: str) -> str:
        # Raises ValueError -> FastAPI returns 422 with the reason. Keeps the
        # allowlist/denylist policy in one place (strict.diagnostic_guard).
        return validate_diagnostic_command(v)


class DiagnosticResponse(BaseModel):
    success: bool = Field(description="False if the command produced an error message.")
    output: str | None = Field(
        default=None,
        description="The diagnostic's writeln/state output: "
        "the theorem for `thm`, the matches for `find_theorems`, the term for `term`.",
    )
    error: str | None = None
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)  # a failure: unchanged
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
    execution_time: float
    memory_state: Optional[str] = Field(default=None, description=TIMEOUT_MEMORY_STATE)
    heap_mb: Optional[float] = Field(default=None, description=TIMEOUT_HEAP_MB)
    probe_age_s: Optional[float] = Field(default=None, description=TIMEOUT_PROBE_AGE)
