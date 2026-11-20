"""Release what an MCP connection holds once its MCP session ends (re-audit MCP-1).

Both MCP servers key what they hold on the prover server (the LSP's file bindings, stepwise's
current theory) by the caller's MCP session, ``ctx.session``. Nothing used to release those
sessions when the MCP session ended: the leases stayed until the server's reaper
(``ISABELLE_MAX_LEASE_AGE``, 7200 s after the last use), and the pool kept the dead session's
objects for the life of the process.

One call of the low-level ``Server.run`` serves one MCP session: stdio runs it once for the
process, streamable HTTP once per ``mcp-session-id`` (it returns on the client's DELETE or when
the transport closes, and is cancelled at shutdown), SSE once per connection.
``release_on_end`` wraps that method on the server instance (``FastMCP._mcp_server``; every
transport calls it through the instance). The wrapper marks its run in a context variable;
each tool call of the run runs in a task the run starts, so it sees the mark, and the pool's
``conn_key`` notes the caller's key there (``note_connection``). When the run ends, the wrapper
calls ``on_end(key)`` for each key, shielded from the run's cancellation and bounded by
``END_BUDGET_S``.

Chosen over a sweep of keys whose session left the streamable-HTTP session manager: the release
happens when the session ends, on every transport, and needs neither the manager's private
table nor the garbage collector's timing. Ownership: the run's note set lives only while the run
does, and ``on_end`` removes every record the pool kept of the key (bindings, registry entries,
the memory-failure streak), so no structure of the pool holds a session that has ended.

A client that leaves without ending its MCP session (no DELETE) keeps its streamable-HTTP
session open, so its sessions stay until the server's reaper, as before.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Optional, Set

import anyio
import httpx

from .client import is_not_found

log = logging.getLogger(__name__)

END_BUDGET_S = 60.0  # wall bound of the release when one MCP session ends
RETRY_EVERY_S = 5.0  # how often a session still busy is offered its close again

_RUN: ContextVar[Optional[Set[Any]]] = ContextVar("ips_mcp_session_run", default=None)


def note_connection(key: Any) -> None:
    """Record ``key`` (the caller's MCP session) as one the current run must release at its
    end; outside a run (a direct call) this does nothing."""
    keys = _RUN.get()
    if keys is not None:
        keys.add(key)


def release_on_end(server: Any, on_end: Callable[[Any], Awaitable[Any]],
                   budget_s: Optional[float] = None) -> None:
    """Wrap ``server.run`` (the low-level server of a FastMCP) so that each MCP session's keys
    are handed to ``on_end`` once the session ends; installed once per server object."""
    run = server.run
    if getattr(run, "releases_on_end", False):
        return

    @functools.wraps(run)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        keys: Set[Any] = set()
        token = _RUN.set(keys)
        try:
            return await run(*args, **kwargs)
        finally:
            _RUN.reset(token)
            await _end(keys, on_end, END_BUDGET_S if budget_s is None else budget_s)

    wrapped.releases_on_end = True  # type: ignore[attr-defined]
    server.run = wrapped


async def _end(keys: Set[Any], on_end: Callable[[Any], Awaitable[Any]],
               budget_s: float) -> None:
    if not keys:
        return
    # the run may end by cancellation (shutdown, the memory transport): the release still runs
    with anyio.CancelScope(shield=True):
        with anyio.move_on_after(budget_s):
            for key in list(keys):
                try:
                    await on_end(key)
                except Exception:  # pylint: disable=broad-exception-caught
                    log.exception("releasing the sessions of an ended MCP session failed")
    keys.clear()


async def close_when_free(client: Any, session_id: str, lease_id: Optional[str],
                          budget_s: float = END_BUDGET_S) -> bool:
    """Close a session the server refused to release because an operation still runs on it
    (409): offer the close again every ``RETRY_EVERY_S`` until it is accepted, the session is
    gone, or ``budget_s`` ends (then the server's reaper takes it). True once closed or gone."""
    loop = asyncio.get_running_loop()
    end = loop.time() + budget_s
    while loop.time() < end:
        await asyncio.sleep(RETRY_EVERY_S)
        try:
            await client.close_session(session_id, lease_id=lease_id)
            return True
        except httpx.HTTPStatusError as exc:
            if is_not_found(exc):
                return True
            if exc.response is None or exc.response.status_code != 409:
                return False
        except Exception:  # pylint: disable=broad-exception-caught  # the server is away
            return False
    return False
