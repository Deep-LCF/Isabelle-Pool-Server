"""The per-tool guard both MCP servers wrap every tool with (plan §2.C B3).

- an ``httpx.HTTPStatusError`` from the server becomes the structured,
  agent-facing JSON of ``memory_advice.translate_http_error`` instead of the
  bare ``"Server error '503 ...' for url ..."`` text (the 503 body used to be
  lost — research gap G5);
- after a successful call, while the client's last ``X-Memory-State`` is
  warning / critical, a MEMORY REMINDER is attached to the result (owner
  decision D3) and the optional ``on_reminder(state)`` hook runs (the LSP
  server retires idle warm scratch sessions there, by tier — the MCP frees its
  own first);
- with ``connections`` (common.connections, owner decision M8), the call is counted in flight
  for its connection, so the idle release never takes a connection while a call runs, and the
  first call after an idle release carries the notice: ``mcp_note`` on a JSON object answer,
  an ``MCP NOTE:`` paragraph after any other answer, and the message of an error;
- with ``on_lost``, a failure that says the caller's session is gone (``client.is_lost``: a
  404 that says so, or ``state: discarded``) first drops it from the pool (stepwise's current
  theory, re-audit MCP3-2), so the answer lists it no more and the next call starts anew;
  ``on_lost(owner, session_id)`` names the session the answer is about (``client.session_of``),
  so a late answer never drops a theory entered after it (re-audit MCP5-1).

``functools.wraps`` keeps the tool's signature, docstring and ``Context``
parameter, so FastMCP's schema is unchanged (verified on mcp 1.30).
"""

from __future__ import annotations

import functools
import json
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

import httpx

from .client import is_lost, session_of
from .connections import Conn, Connections
from .memory_advice import ToolNames, reminder, translate_http_error, with_reminder
from .registry import SessionRegistry

OwnerOf = Callable[[Tuple[Any, ...], Dict[str, Any]], Any]
NOTE_KEY = "mcp_note"  # what the MCP itself tells the caller (an idle release, M8)


def with_note(out: Any, note: str) -> Any:
    """Attach the MCP's own note to a tool result: JSON objects get ``mcp_note``, anything
    else gets an ``MCP NOTE:`` paragraph appended."""
    if not isinstance(out, str):
        return out
    try:
        obj = json.loads(out)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        obj[NOTE_KEY] = note
        return json.dumps(obj, default=str)
    return out + "\n\nMCP NOTE: " + note


def make_guard(  # pylint: disable=too-many-arguments
    *,
    registry: SessionRegistry,
    tools: ToolNames,
    get_client: Callable[[], Awaitable[Any]],
    owner_of: OwnerOf,
    idle_s: float = 120.0,
    on_reminder: Optional[Callable[[str], Awaitable[Any]]] = None,
    connections: Optional[Connections] = None,
    on_lost: Optional[Callable[[Any, Optional[str]], None]] = None,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Build the decorator for one server (its registry, tool names, client)."""

    async def answer(fn: Callable[..., Awaitable[Any]], owner: Any, args: Tuple[Any, ...],
                     kwargs: Dict[str, Any]) -> Any:
        streak = registry.memory_failures(owner)
        try:
            out = await fn(*args, **kwargs)
        except httpx.HTTPStatusError as exc:
            if on_lost is not None and is_lost(exc):
                # that session is gone: the pool drops it first (MCP3-2), and only it (MCP5-1)
                on_lost(owner, session_of(exc))
            return json.dumps(
                translate_http_error(exc, registry, owner, tools=tools, idle_s=idle_s),
                default=str,
            )
        # a call that answered a memory 503 itself (a multi_attempt candidate, a verify_batch
        # item) keeps the streak; any other answer ends it (M3)
        if registry.memory_failures(owner) <= streak:
            registry.clear_memory_failures(owner)
        try:
            client = await get_client()
            state = getattr(client, "last_memory_state", "unknown")
        except Exception:  # pylint: disable=broad-exception-caught
            return out
        note = reminder(state, registry.owned(owner), tools=tools, idle_s=idle_s)
        if note is None:
            return out
        if on_reminder is not None:
            try:
                await on_reminder(state)  # the hook may act by tier (warning / critical)
            except Exception:  # pylint: disable=broad-exception-caught
                pass
        return with_reminder(out, note)

    def guard(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            owner = owner_of(args, kwargs)
            conns = connections if isinstance(owner, Conn) else None
            if conns is not None:
                conns.begin(owner)
            try:
                out = await answer(fn, owner, args, kwargs)
            except Exception as exc:
                notice = conns.end(owner) if conns is not None else None
                if notice:
                    raise RuntimeError(f"{exc} (MCP NOTE: {notice})") from exc
                raise
            except BaseException:  # cancelled: the notice waits for the next call
                if conns is not None:
                    conns.end(owner, deliver=False)
                raise
            notice = conns.end(owner) if conns is not None else None
            return with_note(out, notice) if notice else out

        return wrapper

    return guard
