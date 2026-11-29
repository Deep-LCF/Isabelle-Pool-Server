"""Response models of the health endpoints (``routes/health.py``: the summary, liveness,
readiness)."""

from typing import Optional

from pydantic import BaseModel, Field


class HealthSummaryResponse(BaseModel):
    """``GET /``: the human-readable summary (the pool, the memory reading, the mode). A number
    the pool has not read is 0."""

    service: str
    version: str
    status: str = Field(description="healthy, or degraded while the gateway is not alive.")
    gateway_alive: bool
    active_sessions: int
    busy_sessions: int
    max_pool_size: int
    max_concurrent_sledgehammer: int
    memory_management_enabled: bool
    ml_mode: str = Field(description="strict | permissive (ISABELLE_ALLOW_ML_COMMANDS).")
    memory_used_mb: float | int
    memory_limit_mb: float | int
    memory_pressure_pct: float | int
    memory_source: str = Field(description="Where the reading comes from, e.g. cgroup_v2.")
    memory_state: str = Field(description="ok | warning | critical | unknown.")
    sessions_rss_mb: float | int = Field(description="The pool's provers' resident memory.")
    external_pressure: Optional[bool] = None
    host_available_mb: Optional[float | int] = None
    host_others_used_mb: Optional[float | int] = None
    timestamp: str = Field(description="The server's local time, ISO 8601.")


class LivenessResponse(BaseModel):
    """``GET /healthz``: the process serves."""

    status: str = Field(description="alive.")


class ReadinessResponse(BaseModel):
    """``GET /readyz``: the session manager is up and the gateway is alive."""

    status: str = Field(description="ready.")
    gateway_alive: bool
