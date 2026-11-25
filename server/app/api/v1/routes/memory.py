"""Memory facts for clients (plan §3.2): the snapshot and tier, builds in
flight, every pool session with its expiry and attributed memory, and the
safety net's recent actions (round 2 decision 8, F6) — no lease ids, no
advice (the MCP words the advice; owner decision D4)."""

import asyncio
from typing import Optional

from fastapi import APIRouter

from server.app.core.logging import get_logger
from server.app.services import memory_suspension, safety_net

from ..deps import SessionManagerDep

router = APIRouter(tags=["memory"])
logger = get_logger(__name__)

_SESSION_FIELDS = (
    "session_id",
    "label",
    "task_group",
    "field",
    "status",
    "leased",
    "in_use",
    "idle_s",
    "idle_expires_at",
    "lease_expires_at",
    "expires_in_s",
    "rss_mb",
    "heap_mb",
    "mem_sampled_at",
    "mem_probe_error",
    "sledgehammer_mb",
    "sledgehammer_peak_mb",
    "sledgehammer_shared_with",
    "background_since",  # a kept document run (SRV-23)
    "last_gc_at",  # the safety net's idle GC (round 2 fixes F1)
    "gc_freed_mb",
)


@router.get("/api/v1/memory")
async def memory_status(session_manager: SessionManagerDep, field: Optional[str] = None):
    """Memory facts: ``state`` (ok / warning / critical), ``memory`` (used,
    limit, available, pressure, source), ``builds_in_flight``,
    ``sledgehammer_inflight``, ``evictable`` / ``leased`` (capped, by RSS),
    ``sessions`` (every pool session: expiry + rss_mb / heap_mb, and ``suspended``) and
    ``safety_net`` (``safety_net.snapshot()``: the ladder's recent actions, newest first, and
    its standing facts). The same facts a memory 503 carries, readable at any time; also
    ``admission`` (whether the server's own rule would admit a new session per field, or a
    build, now, with the headroom) and ``suspension`` (round 2 fixes B3). Facts only: the
    check under the lock decides a call; the safety net is shown here only."""
    facts = await asyncio.to_thread(session_manager.memory_facts, None, True, field)  # any field (M3)
    listing = await asyncio.to_thread(session_manager.list_sessions)
    suspension = memory_suspension.suspension_facts(session_manager)  # B3, A9
    marked = set(suspension.pop("marked"))
    facts["suspension"] = suspension
    facts["sessions"] = [{**{k: e.get(k) for k in _SESSION_FIELDS},
                          "suspended": e.get("session_id") in marked} for e in listing]
    facts["safety_net"] = safety_net.snapshot()
    logger.debug("memory status state=%s sessions=%s", facts.get("state"), len(listing))
    return facts
