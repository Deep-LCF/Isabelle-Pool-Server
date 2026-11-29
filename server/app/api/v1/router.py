"""v1 API aggregate router.

The endpoints live in ``server/app/api/v1/routes/`` (one module per concern);
this module composes them in registration order (route matching is ordered).
"""

from fastapi import APIRouter

from .routes import (
    automation,
    checkpoints,
    execution,
    fill,
    health,
    heaps,
    inspection,
    memory,
    positional,
    sessions,
    symbols,
)

router = APIRouter()
for _module in (
    health,
    sessions,
    execution,
    inspection,
    positional,
    automation,
    checkpoints,
    heaps,
    memory,
    fill,
    symbols,
):
    router.include_router(_module.router)

__all__ = ["router"]
