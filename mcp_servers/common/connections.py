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
``conn_key`` notes the caller's handle there (``note_connection``). When the run ends, the wrapper
calls ``on_end(key)`` for each key, shielded from the run's cancellation and bounded by
``END_BUDGET_S``.

Chosen over a sweep of keys whose session left the streamable-HTTP session manager: the release
happens when the session ends, on every transport, and needs neither the manager's private
table nor the garbage collector's timing. Ownership: the run's note set lives only while the run
does, and ``on_end`` removes every record the pool kept of the key (bindings, registry entries,
the memory-failure streak), so no structure of the pool holds a session that has ended.

A client that leaves without ending its MCP session (no DELETE) keeps its streamable-HTTP
session open, so its sessions stay until the server's reaper, as before.

Weak references, the second safety (owner decision M7, 2026-11-20): no structure of either
pool keeps a caller's MCP session object alive. The pools key every record by a ``Conn``
handle (``Connections.key``), which holds the session object only weakly; a
``weakref.finalize`` on the session object notices when it is collected without ``on_end``
having run. Its records then go: on the connection's own event loop, while it runs, through
the same release as ``on_end``; else (no loop, or another one, whose client the release must
not use) they are dropped without a server call and each held session is recorded as a
residue (``Connections.residue``, a log warning), which the server's lease reaper takes. The
finalizer itself only queues the handle (it runs inside the garbage collector, where no dict
of the pool may change); the drop runs at the next safe point: a loop callback, or the next
``key`` call.
"""

from __future__ import annotations

import asyncio
import collections
import functools
import logging
import weakref
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

import anyio
import httpx

from .client import is_not_found

log = logging.getLogger(__name__)

END_BUDGET_S = 60.0  # wall bound of the release when one MCP session ends
RETRY_EVERY_S = 5.0  # how often a session still busy is offered its close again

_RUN: ContextVar[Optional[Set[Any]]] = ContextVar("ips_mcp_session_run", default=None)


def _running_loop() -> Optional[asyncio.AbstractEventLoop]:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class Conn:  # pylint: disable=too-few-public-methods
    """The pool's handle of one caller's MCP connection: every record the pool keeps of the
    connection (bindings or current theory, registry entries, the memory-failure streak) is
    keyed by it. It refers to the MCP session object only weakly (M7)."""

    __slots__ = ("label", "loop", "ended", "finalizer", "session_ref", "__weakref__")

    def __init__(self, label: str) -> None:
        self.label = label
        self.loop: Optional[asyncio.AbstractEventLoop] = None  # where its calls run
        self.ended = False  # its records were released or dropped for good
        self.finalizer: Optional[weakref.finalize] = None
        self.session_ref: Any = None  # weakref.ref of the session object, or its id()

    def __repr__(self) -> str:
        return f"<MCP connection {self.label}>"


Release = Callable[[Any], Awaitable[Any]]
Forget = Callable[[Any], List[Dict[str, Any]]]


class Connections:
    """The callers' MCP session objects, each mapped to its ``Conn`` (weakly: M7).

    ``release(conn)`` is the pool's release of what a connection holds (the ``on_end`` path,
    with server calls); ``forget(conn)`` drops the pool's records of it without a server call
    and returns the sessions it held, as residue rows."""

    def __init__(self, release: Release, forget: Forget) -> None:
        self._release = release
        self._forget = forget
        self._by_session: "weakref.WeakKeyDictionary[Any, Conn]" = weakref.WeakKeyDictionary()
        # a session object that cannot be weakly referenced (no real MCP session does) is held
        # until its MCP session ends
        self._by_id: Dict[int, Tuple[Any, Conn]] = {}
        self._orphans: "collections.deque[Conn]" = collections.deque()
        self._tasks: Set["asyncio.Task[Any]"] = set()
        self._n = 0
        self.default = Conn("default")  # a call without a session (direct calls, tests)
        self.residue: List[Dict[str, Any]] = []  # sessions left to the server's lease reaper

    def key(self, session: Any) -> Conn:
        """The handle of ``session`` (created on first use; ``None``: the default); noted for
        release when the current MCP session's run ends (``note_connection``)."""
        self.safe_point()
        if session is None:
            conn = self.default
        else:
            conn = self._lookup(session)
        loop = _running_loop()
        if loop is not None:
            conn.loop = loop
        if conn is not self.default:
            note_connection(conn)
        return conn

    def _lookup(self, session: Any) -> Conn:
        try:
            conn = self._by_session.get(session)
            weak = True
        except TypeError:  # not weakly referenceable
            held = self._by_id.get(id(session))
            conn = held[1] if held is not None and held[0] is session else None
            weak = False
        if conn is not None:
            return conn
        self._n += 1
        conn = Conn(f"#{self._n}")
        if weak:
            self._by_session[session] = conn
            conn.session_ref = weakref.ref(session)
            conn.finalizer = weakref.finalize(session, self._collected, conn)
        else:
            self._by_id[id(session)] = (session, conn)
            conn.session_ref = id(session)
        return conn

    def all(self) -> List[Conn]:
        """Every live handle (the default one included)."""
        conns = list(self._by_session.values()) + [c for _, c in list(self._by_id.values())]
        return [c for c in conns + [self.default] if not c.ended]

    def forget_key(self, conn: Conn) -> None:
        """The connection's MCP session ended and the pool released what it held: the handle
        goes too (a later call of the same object, which cannot happen, would get a new one)."""
        if conn is self.default:
            return
        conn.ended = True
        if conn.finalizer is not None:
            conn.finalizer.detach()
        if isinstance(conn.session_ref, int):
            self._by_id.pop(conn.session_ref, None)
        elif conn.session_ref is not None:
            session = conn.session_ref()
            if session is not None:
                self._by_session.pop(session, None)

    # ------------------------------------------------------------ M7: collected, no on_end
    def _collected(self, conn: Conn) -> None:
        """``weakref.finalize`` callback: the session object of ``conn`` was collected. Runs
        inside the garbage collector, maybe on another thread: it only queues the handle."""
        if conn.ended:
            return
        self._orphans.append(conn)
        loop = conn.loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self.safe_point)
            except RuntimeError:  # the loop closed meanwhile: the next key() drops it
                pass

    def safe_point(self) -> None:
        """Handle the connections whose session object was collected: release them on their
        own loop while it runs, else drop their records and record the residue."""
        loop = _running_loop()
        while self._orphans:
            conn = self._orphans.popleft()
            if conn.ended:
                continue
            if loop is not None and loop is conn.loop:
                task = loop.create_task(self._release_orphan(conn))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            else:
                self._drop(conn, "its MCP session object was collected while no event loop "
                                 "of its own ran")

    async def _release_orphan(self, conn: Conn) -> None:
        done = False
        try:
            with anyio.move_on_after(END_BUDGET_S):
                await self._release(conn)
                done = True
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception("releasing the sessions of a collected MCP session failed")
        if done:
            self.forget_key(conn)
        elif not conn.ended:
            self._drop(conn, "its release failed or ran out of time")

    def _drop(self, conn: Conn, why: str) -> None:
        rows = self._forget(conn)
        for row in rows:
            row.setdefault("why", why)
        if rows:
            log.warning("MCP connection %s ended without on_end (%s): %d session(s) left to "
                        "the server's lease reaper: %s", conn.label, why, len(rows),
                        [r.get("session_id") for r in rows])
        self.residue.extend(rows)
        self.forget_key(conn)


def note_connection(key: Any) -> None:
    """Record ``key`` (the handle of the caller's MCP connection, ``Conn``) as one the current
    run must release at its end; outside a run (a direct call) this does nothing."""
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
