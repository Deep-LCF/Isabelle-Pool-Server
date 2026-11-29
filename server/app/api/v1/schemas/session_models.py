"""Request and response models of the session endpoints (``routes/sessions.py``: create, acquire,
list, release, info, close, history, stats)."""

from typing import Any, Dict, List, Literal

from pydantic import BaseModel, Field, field_validator

from .answer_fields import ALWAYS_TRUE
from .field_validators import opt_imports, opt_project, opt_safe_name


class SessionCreateRequest(BaseModel):
    theories: List[str] | None = None
    field: str | None = None
    label: str | None = Field(
        default=None,
        description="Free-form observability label (e.g. the file path a "
        "file-synced client is mirroring). Echoed in session info; "
        "no pooling behavior change.",
    )
    task_group: str | None = Field(
        default=None,
        description="Task group for heap-pool tenancy (default: 'default'). Sessions "
        "may only use heaps of their own group.",
    )
    heap_session: str | None = Field(
        default=None,
        description="Name of a ready heap-pool session to start on (resolves within "
        "task_group). The wrapper then states the heap's theories.",
    )
    project: str | None = Field(
        default=None,
        description="Project dir of a heap-pool entry (alternative to heap_session).",
    )

    check_theories = field_validator("theories")(classmethod(opt_imports))
    check_task_group = field_validator("task_group")(classmethod(opt_safe_name("task_group")))
    check_heap_session = field_validator("heap_session")(classmethod(opt_safe_name("heap_session")))
    check_project = field_validator("project")(classmethod(opt_project))


class SessionAcquireRequest(BaseModel):
    theories: List[str] = Field(default_factory=list)
    field: str | None = None
    reuse_dirty: bool = Field(
        default=True,
        description="True: a used session may be handed out, False: never (a new one starts). "
        "A used session starts clean either way (records cleared, document reset).",
    )
    task_group: str | None = Field(
        default=None,
        description="Task group for heap-pool tenancy (default: 'default').",
    )
    heap_session: str | None = Field(
        default=None,
        description="Name of a ready heap-pool session to start on (within task_group).",
    )
    project: str | None = Field(
        default=None,
        description="Project dir of a heap-pool entry (alternative to heap_session).",
    )
    label: str | None = Field(
        default=None,
        description="Human-readable label shown in the admin console; applied on "
        "EVERY acquire (fresh or reused) so it follows the current "
        "holder rather than the original creator.",
    )

    check_theories = field_validator("theories")(classmethod(opt_imports))
    check_task_group = field_validator("task_group")(classmethod(opt_safe_name("task_group")))
    check_heap_session = field_validator("heap_session")(classmethod(opt_safe_name("heap_session")))
    check_project = field_validator("project")(classmethod(opt_project))


class SessionResponse(BaseModel):
    session_id: str
    created_at: float
    theories: List[str]
    status: str
    lease_id: str = Field(
        description="Exclusive lease identifier required for session-specific endpoints."
    )
    label: str | None = None
    task_group: str | None = None


class SessionAcquireResponse(BaseModel):
    session_id: str
    created_at: float
    theories: List[str]
    status: str
    reused: bool = Field(
        description="True if an existing session was returned, False if a new one was created."
    )
    lease_id: str = Field(
        description="Exclusive lease identifier. Pass to /release to return the session to the "
        "pool."
    )
    task_group: str | None = None


FILL_JOB = (
    "Only when a fill_sorries job was running: it was cancelled first, and this is its last state "
    "(the body GET …/fill_sorries answers; a close's says the closed session's document holds "
    "no patched_text)."
)
FILL_NOTE = (
    "Only when a fill job was cancelled or the session was discarded (its state was unknown): "
    "what happened."
)


class SessionListing(BaseModel):
    """One pool session as the listing shows it: never its lease id or its prover's pid."""

    session_id: str
    created_at: float
    last_activity: float
    status: str
    theories: List[str]
    loaded_theories: List[str]
    wrapper_theory: str | None = None
    dependency_key: str | None = None
    field: str | None = None
    commands_executed: int
    verified_theories: List[str]
    in_use: bool
    active_requests: int
    leased: bool
    label: str | None = None
    task_group: str | None = None
    background_since: float | None = Field(
        default=None, description="Since when a kept document run goes on (epoch s)."
    )
    idle_s: float
    idle_expires_at: float | None = Field(
        default=None, description="When the idle reaper closes it (epoch s); null when leased."
    )
    lease_expires_at: float | None = Field(
        default=None, description="When its unused lease expires (epoch s); null when unleased."
    )
    expires_in_s: float = Field(description="Seconds until the time that applies of the two.")
    rss_mb: float | None = Field(
        default=None, description="Its prover's resident memory with its children (MB)."
    )
    heap_mb: float | None = Field(
        default=None, description="Its prover's ML heap (Poly/ML size_heap, MB)."
    )
    mem_sampled_at: float | None = None
    sledgehammer_mb: float
    sledgehammer_peak_mb: float
    sledgehammer_shared_with: int


class AdminSessionListing(SessionListing):
    """One pool session as the admin listing shows it: with its lease id."""

    lease_id: str | None = None


class SessionListResponse(BaseModel):
    sessions: List[SessionListing]


class AdminSessionListResponse(BaseModel):
    sessions: List[AdminSessionListing]


class SessionReleaseResponse(BaseModel):
    success: Literal[True] = Field(description=ALWAYS_TRUE)
    session_id: str
    fill_job: Dict[str, Any] | None = Field(default=None, description=FILL_JOB)
    note: str | None = Field(default=None, description=FILL_NOTE)


class SessionCloseResponse(BaseModel):
    success: Literal[True] = Field(description=ALWAYS_TRUE)
    fill_job: Dict[str, Any] | None = Field(default=None, description=FILL_JOB)
    note: str | None = Field(default=None, description=FILL_NOTE)


class SessionInfoResponse(BaseModel):
    session_id: str
    created_at: float
    last_activity: float
    status: str
    theories: List[str]
    loaded_theories: List[str]
    wrapper_theory: str | None = None
    dependency_key: str | None = None
    commands_executed: int
    checkpoints: int
    verified_theories: List[str]
    in_use: bool
    active_requests: int
    label: str | None = None
    task_group: str | None = None
    background_since: float | None = Field(
        default=None, description="Since when a kept document run goes on (epoch s)."
    )


class CommandHistoryResponse(BaseModel):
    session_id: str
    total_commands: int
    history: List[Dict[str, Any]] = Field(
        description="The last `limit` entries, oldest first, each {type, command, timestamp, "
        "success, subgoal_error, subgoals_count}: type small_step, document_load or "
        "document_sync."
    )


class SessionStatsResponse(BaseModel):
    session_id: str
    created_at: float
    duration: float
    last_activity: float
    total_commands: int
    successful_commands: int
    failed_commands: int
    success_rate: float | int = Field(description="0 before the first command.")
    checkpoints_saved: int
