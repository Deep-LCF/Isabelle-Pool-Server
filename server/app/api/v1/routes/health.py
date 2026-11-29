"""Health: human summary, liveness, readiness."""

import asyncio
from datetime import datetime

from fastapi import APIRouter, Request

from server.app.core.config import API
from server.app.core.logging import get_logger
from server.app.errors import Retry, State
from server.app.strict.input_guards import ml_mode

from ..answers import JSON_DUMPS, failure_response
from ..deps import SessionManagerDep
from ..schemas.answer_fields import failures
from ..schemas.health_models import HealthSummaryResponse, LivenessResponse, ReadinessResponse
from ..tags import Tag

router = APIRouter(tags=[Tag.OPERATIONS])
logger = get_logger(__name__)


@router.get("/", response_model=HealthSummaryResponse, response_class=JSON_DUMPS)
async def root(session_manager: SessionManagerDep):
    # get_lru_info runs the (cached, up to 5 s) gateway liveness probe — a Py4J
    # round-trip — so it goes to a worker thread, never the event loop.
    lru = (
        await asyncio.to_thread(session_manager.get_lru_info)
        if hasattr(session_manager, "get_lru_info")
        else {}
    )
    logger.debug("root health endpoint requested")
    gateway_alive = lru.get("gateway_alive", True)
    return {
        "service": "Isabelle Pool Server",
        "version": API.VERSION,
        "status": "healthy" if gateway_alive else "degraded",
        "gateway_alive": gateway_alive,
        "active_sessions": lru.get("active_sessions", 0),
        "busy_sessions": lru.get("busy_sessions", 0),
        "max_pool_size": lru.get("max_pool_size", 0),
        "max_concurrent_sledgehammer": lru.get("max_concurrent_sledgehammer", 0),
        "memory_management_enabled": lru.get("memory_management_enabled", False),
        "ml_mode": ml_mode(),  # strict | permissive; the evaluation scripts check it
        "memory_used_mb": lru.get("memory_used_mb", 0),
        "memory_limit_mb": lru.get("memory_limit_mb", 0),
        "memory_pressure_pct": lru.get("memory_pressure_pct", 0),
        "memory_source": lru.get("memory_source", "unknown"),
        "memory_state": lru.get("memory_state", "unknown"),
        "sessions_rss_mb": lru.get("sessions_rss_mb", 0),
        "external_pressure": lru.get("external_pressure"),
        "host_available_mb": lru.get("host_available_mb"),
        "host_others_used_mb": lru.get("host_others_used_mb"),
        "timestamp": datetime.now().isoformat(),
    }


@router.get("/healthz", response_model=LivenessResponse, response_class=JSON_DUMPS)
async def healthz():
    """Liveness probe: 200 as long as the process serves requests.

    Deliberately does NOT depend on the session manager / gateway — a live but
    not-yet-ready process should restart on readiness, not liveness.
    """
    return {"status": "alive"}


@router.get(
    "/readyz",
    response_model=ReadinessResponse,
    response_class=JSON_DUMPS,
    responses=failures({503: "not_ready: the gateway is starting (1-2 min) or restarting."}),
)
async def readyz(request: Request):
    """Readiness probe: 200 only when the session manager is up and the REPL
    gateway is alive; 503 otherwise (so traffic isn't routed to a degraded
    instance)."""
    sm = getattr(request.app.state, "session_manager", None)
    # Probe off the loop: a stale cache means a Py4J round-trip of up to 5 s.
    alive = bool(sm is not None and await asyncio.to_thread(sm.gateway_life.alive))
    if alive:
        return {"status": "ready", "gateway_alive": True}
    return failure_response(
        503,
        "not_ready",
        "the REPL gateway is not alive (it is starting, which takes 1-2 min, or restarting)",
        State.UNCHANGED,
        Retry.AFTER_SECONDS,
        retry_after_s=10,
        # through ``extra``: ``status`` is also failure_response's own parameter, the HTTP status
        extra={"status": "not_ready", "gateway_alive": alive},
    )
