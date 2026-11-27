"""Request and response models of the session endpoints (``routes/sessions.py``: create, acquire,
list, release, close)."""

from typing import List

from pydantic import BaseModel, Field, field_validator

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
    lease_id: str = Field(description="Exclusive lease identifier required for session-specific endpoints.")
    label: str | None = None
    task_group: str | None = None


class SessionAcquireResponse(BaseModel):
    session_id: str
    created_at: float
    theories: List[str]
    status: str
    reused: bool = Field(description="True if an existing session was returned, False if a new one was created.")
    lease_id: str = Field(description="Exclusive lease identifier. Pass to /release to return the session to the pool.")
    task_group: str | None = None
