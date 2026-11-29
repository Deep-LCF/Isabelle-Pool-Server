"""Request and response models of the heap-pool endpoints (``routes/heaps.py``: verified
per-project heaps and task-group tenancy)."""

from typing import Any, List, Optional

from pydantic import BaseModel, Field, field_validator

from server.app.core.validate import validate_project_path, validate_safe_name


def _opt_safe_name(what: str) -> Any:
    """Field validator: an optional path-segment-safe identifier (as
    ``field_validators.opt_safe_name``, as a classmethod)."""

    def _v(cls: Any, v: Optional[str]) -> Optional[str]:
        return None if v is None else validate_safe_name(v, what)

    return classmethod(_v)


# ---------------------------------------------------------------------------
# Heap pool: verified per-project heaps + task-group tenancy
# ---------------------------------------------------------------------------


class HeapBuildRequest(BaseModel):
    task_group: str = Field(description="Owning task group (required; namespace isolation).")
    project: str = Field(
        description="Absolute path of the project dir (theories = top-level .thy files)."
    )
    session_name: Optional[str] = Field(
        default=None,
        description="Isabelle session name for the heap. Default: parsed from a "
        "user-provided ROOT, else derived from the project dir name.",
    )

    check_task_group = field_validator("task_group")(_opt_safe_name("task_group"))
    check_session_name = field_validator("session_name")(_opt_safe_name("session_name"))

    @field_validator("project")
    @classmethod
    def _project_under_allowed_roots(cls, v: str) -> str:
        return validate_project_path(v)


class HeapTheoryFile(BaseModel):
    path: str
    sha256: str
    mtime: float


class HeapEntryResponse(BaseModel):
    task_group: str
    project: str
    session_name: str
    root_dir: str
    fingerprint: str
    status: str = Field(description="One of: building | ready | stale | failed.")
    built_at: Optional[float] = None
    built_by: Optional[str] = None
    build_log_tail: str = ""


class HeapListResponse(BaseModel):
    heaps: List[HeapEntryResponse]


class HeapManifestResponse(HeapEntryResponse):
    """The full inspection record: what the heap was built from."""

    root_text: str
    theory_files: List[HeapTheoryFile]


class HeapGroupInfo(BaseModel):
    task_group: str
    heap_count: int
    ready: int


class AvailableHeap(BaseModel):
    """One heap image on disk (base session image or pool-built)."""

    session: str
    platform: str
    size_mb: float
    modified: str
    origin: str = Field(description="One of: pool | user | distribution.")
    path: str


class AvailableHeapsResponse(BaseModel):
    heaps: List[AvailableHeap]


class HeapGroupsResponse(BaseModel):
    groups: List[HeapGroupInfo]


class HeapImageDeletedResponse(BaseModel):
    """A base heap image deleted from the user heaps directory."""

    deleted: str = Field(description="The session whose image was deleted.")
    platform: str = Field(description="The platform directory of the user heaps it was in.")
    freed_mb: float


class HeapDeletedResponse(BaseModel):
    """A heap record deleted (its manifest and scratch ROOT)."""

    deleted: bool
    task_group: str
    project: str


class HeapGroupDeletedResponse(BaseModel):
    """A task group's heap records deleted."""

    deleted: int = Field(description="How many heap records were deleted.")
    task_group: str
