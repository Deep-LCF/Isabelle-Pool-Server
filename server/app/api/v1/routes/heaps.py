"""Heap pool: verified per-project heaps + task-group tenancy.

Task groups are namespace isolation / accident-proofing, NOT a security
boundary. Hardening: task_group / session / platform path
segments are validated (422), `project` must live under
ISABELLE_HEAP_POOL_ALLOWED_ROOTS (422), and the DESTRUCTIVE endpoints (delete
heap, delete image, delete group) require X-Admin-Token; build stays open.
Project paths contain slashes, so manifest/delete use a `:path` converter:
GET /api/v1/heaps/alpha//tmp/hp1 (note the doubled slash).

Registration order matters: `/heaps/available` and `/heaps/images/{session}`
are declared before the generic `/heaps/{task_group}/{project:path}` routes.
"""

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query

from server.app.core.config import Heap
from server.app.core.logging import get_logger, logging_context
from server.app.errors import MEMORY_CHECK, Refused, Retry, State
from server.app.heaps.heap_errors import HeapBuildInProgress
from server.app.sessions.session_manager import SessionManager

from ..answers import JSON_DUMPS
from ..deps import (
    HeapPoolDep,
    get_heap_pool,
    get_session_manager,
    require_admin_token,
    safe_segment,
)
from ..schemas.answer_fields import ADMIN_TOKEN, failures
from ..schemas.heap_models import (
    AvailableHeapsResponse,
    HeapBuildRequest,
    HeapDeletedResponse,
    HeapEntryResponse,
    HeapGroupDeletedResponse,
    HeapGroupInfo,
    HeapGroupsResponse,
    HeapImageDeletedResponse,
    HeapListResponse,
    HeapManifestResponse,
    HeapTheoryFile,
)
from ..serializers import heap_entry_response
from ..tags import Tag

router = APIRouter(tags=[Tag.HEAP_IMAGES])
logger = get_logger(__name__)


@router.post("/api/v1/heaps/build", response_model=HeapEntryResponse)
async def build_heap(
    request: HeapBuildRequest,
    heap_pool=Depends(get_heap_pool),
    session_manager: SessionManager = Depends(get_session_manager),
):
    """Build or rebuild the heap for (task_group, project). 409 while a build
    for that key is in progress; build passing IS the verification gate.
    503 memory_pressure (retry unknown) while the memory gate has no room for a build
    process; 409 heap_busy when its first check does not finish within
    ``Heap.ADMISSION_WAIT_S`` (it runs on the admission threads)."""
    with logging_context():
        logger.info("heap build requested group=%s project=%s", request.task_group, request.project)
        # Order: schema validation (done) -> already building (409) -> memory
        # gate (503) -> build, so an invalid or duplicate request keeps its
        # real answer under pressure. The gate runs again once the build slot
        # is held: a queued build meets the memory of its start.
        existing = heap_pool.get(request.task_group, request.project)
        if existing and existing.get("status") == "building":
            raise HeapBuildInProgress(
                f"build already in progress for {request.task_group}:{request.project}; nothing "
                f"was started: poll GET /api/v1/heaps/{request.task_group}/{request.project}"
            )
        try:  # on the admission threads, bounded
            await session_manager.memory_policy.build_admit("heap", within=Heap.ADMISSION_WAIT_S)
        except asyncio.TimeoutError:
            raise Refused(
                409,
                "heap_busy",
                (
                    f"the memory admission check (is there room for another build?) did not finish "
                    f"within {Heap.ADMISSION_WAIT_S:g} s; nothing was built. "
                    "Whether a retry helps is "
                    "unknown: GET /api/v1/memory shows the server's memory"
                ),
                State.UNCHANGED,
                Retry.UNKNOWN,
                memory_scope="unknown",
                check=MEMORY_CHECK,
            ) from None
        entry = await heap_pool.build(
            request.task_group,
            request.project,
            request.session_name,
            built_by=request.task_group,
            admit=lambda: session_manager.memory_policy.build_admit("heap"),
        )
        return heap_entry_response(entry)


@router.get("/api/v1/heaps", response_model=HeapListResponse)
async def list_heaps(heap_pool: HeapPoolDep, task_group: Optional[str] = Query(None)):
    """Pool listing; omit task_group to list all groups (admin)."""
    with logging_context():
        return HeapListResponse(heaps=[heap_entry_response(e) for e in heap_pool.list(task_group)])


@router.get("/api/v1/heaps/available", response_model=AvailableHeapsResponse)
async def list_available_heaps(heap_pool: HeapPoolDep):
    """Admin: every heap image on disk — base session images (user-built, e.g.
    HOL-Analysis, and distribution ones, origin user/distribution) plus
    pool-built images (origin pool). The pool listing above only covers
    pool-built heaps; this is the full "what can sessions start from" view."""
    with logging_context():
        return AvailableHeapsResponse(heaps=heap_pool.list_available_heaps())


@router.get("/api/v1/heaps/{task_group}/{project:path}", response_model=HeapManifestResponse)
async def get_heap_manifest(task_group: str, project: str, heap_pool: HeapPoolDep):
    """Full manifest: theory files with sha256/mtime, ROOT text, fingerprint,
    status, log tail. The project path follows the group segment verbatim
    (`:path` converter) — e.g. /api/v1/heaps/alpha//tmp/hp1."""
    with logging_context():
        safe_segment(task_group, "task_group")
        entry = heap_pool.get(task_group, project)
        if entry is None:
            raise Refused(
                404,
                "heap_not_found",
                f"no heap for group {task_group!r} project "
                f"{project!r}; build it with POST /api/v1/heaps/build",
                State.UNCHANGED,
                Retry.CHANGE_INPUT,
            )
        return HeapManifestResponse(
            **heap_entry_response(entry).model_dump(),
            root_text=entry.get("root_text", ""),
            theory_files=[HeapTheoryFile(**f) for f in entry.get("theory_files", [])],
        )


@router.delete(
    "/api/v1/heaps/images/{session}",
    response_model=HeapImageDeletedResponse,
    response_class=JSON_DUMPS,
    responses=failures(
        {403: ADMIN_TOKEN, 404: "heap_not_found: no user heap image of that session."}
    ),
)
async def delete_heap_image(
    session: str,
    platform: Optional[str] = Query(None),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    heap_pool=Depends(get_heap_pool),
):
    """Admin (X-Admin-Token): delete a base heap image from the USER heaps dir
    (frees disk). Distribution images can never be deleted through this path.
    Declared before the generic {task_group}/{project} DELETE so `images` wins."""
    with logging_context():
        require_admin_token(x_admin_token)
        safe_segment(session, "session")
        if platform is not None:
            safe_segment(platform, "platform")
        result = heap_pool.delete_heap_image(session, platform)  # HeapNotFound: 404 (main.py)
        logger.warning(
            "heap image deleted via admin token session=%s platform=%s", session, platform
        )
        return result


@router.delete(
    "/api/v1/heaps/{task_group}/{project:path}",
    response_model=HeapDeletedResponse,
    response_class=JSON_DUMPS,
    responses=failures(
        {403: ADMIN_TOKEN, 404: "heap_not_found: no heap of that group and project."}
    ),
)
async def delete_heap(
    task_group: str,
    project: str,
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    heap_pool=Depends(get_heap_pool),
):
    """Admin (X-Admin-Token): remove the heap record (manifest + scratch ROOT).
    The heap image under ~/.isabelle/heaps is GC'd when unreferenced; live
    sessions are unaffected."""
    with logging_context():
        require_admin_token(x_admin_token)
        safe_segment(task_group, "task_group")
        if not heap_pool.delete(task_group, project):
            raise Refused(
                404,
                "heap_not_found",
                f"no heap for group {task_group!r} project {project!r}; nothing was deleted",
                State.UNCHANGED,
                Retry.NEVER,
            )
        return {"deleted": True, "task_group": task_group, "project": project}


@router.get("/api/v1/heap_groups", response_model=HeapGroupsResponse)
async def list_heap_groups(heap_pool: HeapPoolDep):
    with logging_context():
        return HeapGroupsResponse(groups=[HeapGroupInfo(**g) for g in heap_pool.groups()])


@router.delete(
    "/api/v1/heap_groups/{group}",
    response_model=HeapGroupDeletedResponse,
    response_class=JSON_DUMPS,
    responses=failures({403: ADMIN_TOKEN}),
)
async def delete_heap_group(
    group: str,
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    heap_pool=Depends(get_heap_pool),
):
    """Admin (X-Admin-Token): delete all of a group's heap records. Does NOT
    kill live sessions (they keep their loaded heaps); blocks new session
    creation against it."""
    with logging_context():
        require_admin_token(x_admin_token)
        safe_segment(group, "task_group")
        removed = heap_pool.delete_group(group)
        logger.warning("heap group deleted via admin token group=%s removed=%s", group, removed)
        return {"deleted": removed, "task_group": group}
