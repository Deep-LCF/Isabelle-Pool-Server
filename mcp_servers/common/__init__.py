"""Shared pieces of the two MCP servers: the gym-client mixin, the session registry,
memory advice and the per-tool guard (each server reads its own settings, config.py)."""

from .client import GymPool, dump_json, is_discarded, is_lost, is_not_found
from .guard import make_guard
from .memory_advice import (
    ToolNames,
    advise,
    others_summary,
    parse_http_error,
    reminder,
    translate_http_error,
    with_reminder,
)
from .registry import (
    KIND_BATCH,
    KIND_BINDING,
    KIND_SCRATCH,
    KIND_THEORY,
    Entry,
    SessionRegistry,
)

__all__ = [
    "GymPool",
    "dump_json",
    "is_discarded",
    "is_lost",
    "is_not_found",
    "make_guard",
    "ToolNames",
    "advise",
    "others_summary",
    "parse_http_error",
    "reminder",
    "translate_http_error",
    "with_reminder",
    "KIND_BATCH",
    "KIND_BINDING",
    "KIND_SCRATCH",
    "KIND_THEORY",
    "Entry",
    "SessionRegistry",
]
