"""Per-call tracing of the HTTP requests a client makes (httpx only; no server imports).

A caller (the MCP tool guard) opens a :class:`CallTrace` for one logical call, e.g. one MCP tool
call, with :func:`traced_call`. While it is open, every request ``ClientBase._request`` sends
carries the headers ``X-Client-Id``, ``X-Call-Id`` and ``X-Tool`` (the server writes them into
its request log), and the trace records each request: method, path, status, round-trip time and the server's
own processing time (response header ``X-Server-Duration-Ms``). With the two logs one call can be
split into client-side time, network/HTTP time and server time.

The trace lives in a ``ContextVar``: requests of the call's own task and of tasks it awaits are
recorded; a background task that must not be attributed to a call starts with
:func:`detach_call`.
"""
from __future__ import annotations

import contextvars
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

CLIENT_ID_HEADER = "X-Client-Id"
CALL_ID_HEADER = "X-Call-Id"
TOOL_HEADER = "X-Tool"
SERVER_DURATION_HEADER = "X-Server-Duration-Ms"
REQUEST_ID_HEADER = "X-Request-ID"


@dataclass
class CallTrace:
    client_id: str
    tool: str = ""
    call_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    requests: list[dict[str, Any]] = field(default_factory=list)
    open: bool = True

    def headers(self) -> dict[str, str]:
        headers = {CLIENT_ID_HEADER: self.client_id, CALL_ID_HEADER: self.call_id}
        if self.tool:
            headers[TOOL_HEADER] = self.tool
        return headers

    def record(self, entry: dict[str, Any]) -> None:
        if self.open:
            self.requests.append(entry)


_CURRENT: contextvars.ContextVar[Optional[CallTrace]] = contextvars.ContextVar(
    "ips_call_trace", default=None
)


def current_call() -> Optional[CallTrace]:
    """The open trace of the current context, or None."""
    trace = _CURRENT.get()
    return trace if trace is not None and trace.open else None


@contextmanager
def traced_call(client_id: str, tool: str = "") -> Iterator[CallTrace]:
    """Open a trace for one call; closed (no more records) when the block ends."""
    trace = CallTrace(client_id=client_id, tool=tool)
    token = _CURRENT.set(trace)
    try:
        yield trace
    finally:
        trace.open = False
        _CURRENT.reset(token)


def detach_call() -> None:
    """Drop the trace from the current context (call at the start of a background task:
    a task copies the context of the call that created it)."""
    _CURRENT.set(None)


def request_entry(
    method: str, path: str, started: float, status: Optional[int], headers: Any, error: str = ""
) -> dict[str, Any]:
    """One request's record: times in ms, wall-clock start as Unix seconds."""
    entry: dict[str, Any] = {
        "method": method,
        "path": path,
        "start": round(started, 3),
        "rtt_ms": round((time.time() - started) * 1000, 2),
        "status": status,
    }
    if headers is not None:
        server_ms = headers.get(SERVER_DURATION_HEADER)
        if server_ms is not None:
            try:
                entry["server_ms"] = float(server_ms)
            except ValueError:
                pass
        request_id = headers.get(REQUEST_ID_HEADER)
        if request_id:
            entry["request_id"] = request_id
    if error:
        entry["error"] = error
    return entry
