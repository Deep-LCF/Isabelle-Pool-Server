"""Per-tool-call timing log of an MCP server (one JSON line per tool call).

Enabled by ``ISABELLE_MCP_CALL_LOG=<path>`` (append; unset or empty = off). Every tool call gets
a call id; while it runs, each HTTP request to the Pool Server carries ``X-Client-Id`` /
``X-Call-Id`` (client/call_trace.py), so the server's request log
(``ISABELLE_SERVER_REQUEST_LOG``) names the agent and the tool call of every request. A record:

    {"ts": <start, Unix s>, "client_id", "call_id", "tool", "args": {scalar args},
     "total_ms", "outcome": "ok" | "http_<status>" | "error:<Type>",
     "requests": [{"method", "path", "start", "rtt_ms", "status", "server_ms", "request_id"}]}

``ISABELLE_MCP_CLIENT_ID`` names the agent (default ``<host>-<pid>``: one MCP process per agent
over stdio). The ids are sent whether or not the log is on, so the server log alone also
separates agents and calls. Nothing is added to tool results: the agent sees the same output.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import time
from typing import Any, Dict, Optional

from client.call_trace import CallTrace

logger = logging.getLogger(__name__)

_ARG_CHARS = 200


def client_id() -> str:
    return os.environ.get("ISABELLE_MCP_CLIENT_ID") or f"{socket.gethostname()}-{os.getpid()}"


def log_path() -> Optional[str]:
    return os.environ.get("ISABELLE_MCP_CALL_LOG") or None


def summarize_args(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Scalar arguments as given; long strings cut to their first characters and length;
    lists by length; other objects (e.g. the MCP Context) left out."""
    out: Dict[str, Any] = {}
    for key, value in kwargs.items():
        if value is None or isinstance(value, (bool, int, float)):
            out[key] = value
        elif isinstance(value, str):
            out[key] = value if len(value) <= _ARG_CHARS else (
                value[:_ARG_CHARS] + f"...<{len(value)} chars>")
        elif isinstance(value, (list, tuple)):
            out[key] = f"<{len(value)} items>"
    return out


def write_record(  # pylint: disable=too-many-arguments
    *, tool: str, kwargs: Dict[str, Any], trace: CallTrace, started: float, outcome: str,
    path: Optional[str] = None,
) -> None:
    """Append the call's record; a failure to write never fails the tool."""
    path = path or log_path()
    if not path:
        return
    record = {
        "ts": round(started, 3),
        "client_id": trace.client_id,
        "call_id": trace.call_id,
        "tool": tool,
        "args": summarize_args(kwargs),
        "total_ms": round((time.time() - started) * 1000, 2),
        "outcome": outcome,
        "requests": trace.requests,
    }
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
    except OSError as exc:
        logger.warning("call log %s not written: %s", path, exc)
