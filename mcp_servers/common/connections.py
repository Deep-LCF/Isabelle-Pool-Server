"""Release what an MCP connection holds once its MCP session ends.

Both MCP servers key what they hold on the prover server (the LSP's file bindings, stepwise's
current theory) by the caller's MCP session, ``ctx.session``. Unreleased when the MCP session
ends, those sessions would stay leased until the server's reaper (``ISABELLE_MAX_LEASE_AGE``,
7200 s after the last use), and the pool would keep the dead session's objects for the life of
the process.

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
session open; the idle release below lets its sessions go.

stdio: a stdio client gives the process seconds. mcp's own client sends
SIGTERM 2 s after it closes stdin and SIGKILL 2 s after that; memscale's sends SIGTERM alone.
``run_stdio`` serves stdio with a SIGTERM handler: it releases what no end released yet, gives
the end releases already running the rest of ``TERM_BUDGET_S``, names in the log each session
still busy (it stays leased until the server's lease reaper), then ends the process as the
SIGTERM would have. ``close_when_free`` offers a busy session's close every ``CLOSE_SOON_S``
for its first ``CLOSE_SOON_FOR_S``, so a session whose operation ends within the grace is
closed in it. One whose operation outlasts the grace cannot be: the server refuses to close a
busy session, and the process ends first. Under stdio the end of the run is the end of the
process, so the end release (at stdin EOF) and the SIGTERM also release what the process holds
for every connection (``Connections.release_shared``: the LSP's warm scratch sessions; never at
a streamable-HTTP connection's end, where other connections still use them), and everything is
released at once, so one slow release holds back no other.

Streamable HTTP: ``run_http`` serves the app with a
shutdown hook. At the app's shutdown (uvicorn's SIGTERM or Ctrl-C) the session manager ends every
connection's run, each run's end releases what its connection held, and then
``Connections.end_shared`` releases what the process holds for all of them (the LSP's warm
scratch pool), bounded by ``END_BUDGET_S``. One connection's end still leaves the shared pool to
the others.

Weak references, the second safety: no structure of either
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

Idle release: a connection with no tool call for ``idle_s``
seconds (``ISABELLE_MCP_IDLE_RELEASE_S`` / ``ISABELLE_MCP_LSP_IDLE_RELEASE_S``; default 0, off,
until a soft release with resume replaces it) is released through the
same path as ``on_end``, by a timer task of the MCP process itself (``Connections._tick``, started
by the first call; no FastMCP attribute). The tool guard counts the calls in flight (``begin`` /
``end``), so a connection is idle only while none runs. Its handle stays: the next call it makes
gets the notice (``end`` returns it) that its sessions were released and that the call started
fresh.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import functools
import logging
import os
import signal
import time
import weakref
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

import anyio
import httpx

from .client import is_not_found

log = logging.getLogger(__name__)

END_BUDGET_S = 60.0  # wall bound of the release when one MCP session ends
RETRY_EVERY_S = 5.0  # how often a session still busy is offered its close again
# ... but more often at first: a stdio client gives the process only seconds after it closes
# stdin (mcp's own client: SIGTERM 2 s later, SIGKILL 2 s after that)
CLOSE_SOON_S = 0.5
CLOSE_SOON_FOR_S = 5.0
# what a SIGTERM under stdio leaves the release before the process ends (below the 2 s after
# which mcp's own stdio client sends SIGKILL)
TERM_BUDGET_S = 1.5

_RUN: ContextVar[Optional[Set[Any]]] = ContextVar("ips_mcp_session_run", default=None)
# set while ``run_stdio`` serves: the end of the run is the end of the process, which then also
# releases what it holds for every connection (``Connections.end_shared``)
_PROCESS_END: ContextVar[Optional[Callable[[], Awaitable[Any]]]] = ContextVar(
    "ips_mcp_process_end", default=None
)
# the end releases running now (``_end``): a SIGTERM waits for them within its budget
_ENDING: Set["asyncio.Future[None]"] = set()
# the sessions whose close ``close_when_free`` is offering again (session id -> loop time)
BUSY_CLOSING: Dict[str, float] = {}


def _running_loop() -> Optional[asyncio.AbstractEventLoop]:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class Conn:  # pylint: disable=too-few-public-methods
    """The pool's handle of one caller's MCP connection: every record the pool keeps of the
    connection (bindings or current theory, registry entries, the memory-failure streak) is
    keyed by it. It refers to the MCP session object only weakly."""

    __slots__ = (
        "label",
        "loop",
        "ended",
        "finalizer",
        "session_ref",
        "last_call",
        "active",
        "idle_done",
        "notice",
        "__weakref__",
    )

    def __init__(self, label: str, now: float) -> None:
        self.label = label
        self.loop: Optional[asyncio.AbstractEventLoop] = None  # where its calls run
        self.ended = False  # its records were released or dropped for good
        self.finalizer: Optional[weakref.finalize] = None
        self.session_ref: Any = None  # weakref.ref of the session object, or its id()
        self.last_call = now  # the clock when its last tool call ended (or it was created)
        self.active = 0  # its tool calls in flight
        self.idle_done = False  # this idle period was swept already
        self.notice: Optional[str] = None  # told by its next call: an idle release

    def __repr__(self) -> str:
        return f"<MCP connection {self.label}>"


Release = Callable[[Any], Awaitable[Any]]
Forget = Callable[[Any], List[Dict[str, Any]]]


class Connections:
    """The callers' MCP session objects, each mapped to its ``Conn`` (weakly).

    ``release(conn)`` is the pool's release of what a connection holds (the ``on_end`` path,
    with server calls); ``forget(conn)`` drops the pool's records of it without a server call
    and returns the sessions it held, as residue rows. ``release_shared()`` releases what the
    process holds for every connection (the LSP's warm scratch pool): only when the process
    ends (under stdio; at a streamable-HTTP app's shutdown)."""

    def __init__(
        self,
        release: Release,
        forget: Forget,
        *,
        idle_s: float = 0.0,
        setting: str = "",
        hint: str = "",
        release_shared: Optional[Callable[[], Awaitable[Any]]] = None,
    ) -> None:
        self._release = release
        self._forget = forget
        self._release_shared = release_shared
        self._shared_ended = False
        self.idle_s = idle_s  # 0 disables the idle release
        self.setting = setting  # the env var that sets idle_s (named in the notice)
        self.hint = hint  # how the caller starts again (the notice's last words)
        self.clock: Callable[[], float] = time.monotonic  # tests give a fake one
        self.every_s: Optional[float] = None  # the timer's period; None: from idle_s
        self._timer: Optional["asyncio.Task[Any]"] = None
        self._by_session: "weakref.WeakKeyDictionary[Any, Conn]" = weakref.WeakKeyDictionary()
        # a session object that cannot be weakly referenced (no real MCP session does) is held
        # until its MCP session ends
        self._by_id: Dict[int, Tuple[Any, Conn]] = {}
        self._orphans: "collections.deque[Conn]" = collections.deque()
        self._tasks: Set["asyncio.Task[Any]"] = set()
        self._n = 0
        self.default = Conn("default", self.clock())  # a call without a session (tests)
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
        conn = Conn(f"#{self._n}", self.clock())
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

    async def end_all(self) -> None:
        """Release what every live connection holds, as ``on_end`` does, and what the process
        holds for all of them (a SIGTERM under stdio, ``run_stdio``): all at once."""
        await asyncio.gather(*(self._end_one(conn) for conn in self.all()), self.end_shared())

    async def _end_one(self, conn: Conn) -> None:
        try:
            await self._release(conn)
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception("releasing the sessions of MCP connection %s failed", conn.label)
        self.forget_key(conn)

    async def end_shared(self) -> None:
        """The process ends (under stdio: stdin EOF or SIGTERM; under streamable HTTP: the
        app's shutdown): release what it holds for every connection
        (``release_shared``), once."""
        if self._release_shared is None or self._shared_ended:
            return
        self._shared_ended = True
        try:
            await self._release_shared()
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception("releasing what the MCP process holds for every connection failed")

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

    # ------------------------------------------- a session object collected, no on_end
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
        own loop while it runs, else drop their records and record the residue. Starts the idle
        timer on a running loop."""
        loop = _running_loop()
        if loop is not None:
            self._ensure_timer(loop)
        while self._orphans:
            conn = self._orphans.popleft()
            if conn.ended:
                continue
            if loop is not None and loop is conn.loop:
                task = loop.create_task(self._release_orphan(conn))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            else:
                self._drop(
                    conn, "its MCP session object was collected while no event loop of its own ran"
                )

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

    # -------------------------------------------------------------------- the idle release
    def begin(self, conn: Conn) -> None:
        """A tool call of ``conn`` starts (the guard): it is not idle while one runs."""
        conn.active += 1
        conn.last_call = self.clock()
        conn.idle_done = False

    def end(self, conn: Conn, deliver: bool = True) -> Optional[str]:
        """A tool call of ``conn`` ended; the notice its answer must carry (an idle release
        since its previous call), once. A cancelled call delivers nothing: the next one does."""
        conn.active = max(0, conn.active - 1)
        conn.last_call = self.clock()
        if not deliver:
            return None
        notice, conn.notice = conn.notice, None
        return notice

    def idle(self, now: Optional[float] = None) -> List[Conn]:
        """The connections with no call in flight and none for ``idle_s`` (none when 0)."""
        if self.idle_s <= 0:
            return []
        now = self.clock() if now is None else now
        return [
            c
            for c in self.all()
            if c.active == 0 and not c.idle_done and now - c.last_call >= self.idle_s
        ]

    async def release_idle(self, now: Optional[float] = None) -> List[Conn]:
        """Release what each idle connection holds (the ``on_end`` path, its handle kept) and
        leave the notice for its next call; the connections that held something."""
        released: List[Conn] = []
        for conn in self.idle(now):
            if conn.active or conn.idle_done or conn.ended:  # a call came meanwhile
                continue
            conn.idle_done = True
            idle_for = (self.clock() if now is None else now) - conn.last_call
            try:
                what = await self._release(conn)
            except Exception:  # pylint: disable=broad-exception-caught
                log.exception("the idle release of MCP connection %s failed", conn.label)
                continue
            if what:
                conn.notice = self.notice(idle_for, list(what))
                released.append(conn)
                log.info(
                    "MCP connection %s made no call for %d s: released %s",
                    conn.label,
                    round(idle_for),
                    what,
                )
        return released

    def notice(self, idle_for: float, what: List[str]) -> str:
        """What the caller is told on its next call after an idle release."""
        setting = f" ({self.setting} = {self.idle_s:g} s)" if self.setting else ""
        return (
            f"This connection made no call for {round(idle_for)} s{setting}, so the MCP "
            f"released what it held on the prover server: {'; '.join(what)}. This call "
            f"started fresh." + (f" {self.hint}" if self.hint else "")
        )

    def period(self) -> float:
        """How often the timer looks for idle connections."""
        if self.every_s:
            return self.every_s
        return max(1.0, min(60.0, self.idle_s / 10.0))

    def _ensure_timer(self, loop: asyncio.AbstractEventLoop) -> None:
        if self.idle_s <= 0:
            return
        timer = self._timer
        if timer is not None and not timer.done() and timer.get_loop() is loop:
            return
        self._timer = loop.create_task(self._tick())

    async def _tick(self) -> None:
        """The idle release's own timer (one task per process and loop)."""
        while True:
            await asyncio.sleep(self.period())
            try:
                await self.release_idle()
            except Exception:  # pylint: disable=broad-exception-caught
                log.exception("the idle release sweep failed")

    def _drop(self, conn: Conn, why: str) -> None:
        rows = self._forget(conn)
        for row in rows:
            row.setdefault("why", why)
        if rows:
            log.warning(
                "MCP connection %s ended without on_end (%s): %d session(s) left to "
                "the server's lease reaper: %s",
                conn.label,
                why,
                len(rows),
                [r.get("session_id") for r in rows],
            )
        self.residue.extend(rows)
        self.forget_key(conn)


def note_connection(key: Any) -> None:
    """Record ``key`` (the handle of the caller's MCP connection, ``Conn``) as one the current
    run must release at its end; outside a run (a direct call) this does nothing."""
    keys = _RUN.get()
    if keys is not None:
        keys.add(key)


def release_on_end(
    server: Any, on_end: Callable[[Any], Awaitable[Any]], budget_s: Optional[float] = None
) -> None:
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
            await _end(
                keys, on_end, END_BUDGET_S if budget_s is None else budget_s, _PROCESS_END.get()
            )

    wrapped.releases_on_end = True  # type: ignore[attr-defined]
    server.run = wrapped


async def _end(
    keys: Set[Any],
    on_end: Callable[[Any], Awaitable[Any]],
    budget_s: float,
    process_end: Optional[Callable[[], Awaitable[Any]]] = None,
) -> None:
    """Release each key of the ended run and, when the run was the process's own (stdio),
    what the process holds for every connection: all at once."""
    if not keys and process_end is None:
        return

    async def one(key: Any) -> None:
        try:
            await on_end(key)
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception("releasing the sessions of an ended MCP session failed")

    done: "asyncio.Future[None]" = asyncio.get_running_loop().create_future()
    _ENDING.add(done)  # a SIGTERM that comes meanwhile waits for this release (run_stdio)
    try:
        # the run may end by cancellation (shutdown, the memory transport): the release still
        # runs
        with anyio.CancelScope(shield=True):
            with anyio.move_on_after(budget_s):
                await asyncio.gather(
                    *(one(key) for key in list(keys)),
                    *([process_end()] if process_end is not None else []),
                )
    finally:
        _ENDING.discard(done)
        done.set_result(None)
    keys.clear()


LEFT_TO_REAPER = (
    "stays leased until the server's lease reaper (ISABELLE_MAX_LEASE_AGE after its last use)"
)


async def close_when_free(
    client: Any, session_id: str, lease_id: Optional[str], budget_s: float = END_BUDGET_S
) -> bool:
    """Close a session the server refused to release because an operation still runs on it
    (409): offer the close again, every ``CLOSE_SOON_S`` for the first ``CLOSE_SOON_FOR_S``
    (a stdio client ends the process seconds after it closes stdin), then every
    ``RETRY_EVERY_S``, until it is accepted, the session is gone, or ``budget_s`` ends (then
    the server's lease reaper takes it, and the log says so). True once closed or gone."""
    loop = asyncio.get_running_loop()
    start = loop.time()
    end = start + budget_s
    BUSY_CLOSING[session_id] = start
    try:
        while True:
            now = loop.time()
            if now >= end:
                log.warning(
                    "session %s is still busy after %g s: it %s",
                    session_id,
                    budget_s,
                    LEFT_TO_REAPER,
                )
                return False
            every = CLOSE_SOON_S if now - start < CLOSE_SOON_FOR_S else RETRY_EVERY_S
            await asyncio.sleep(min(every, RETRY_EVERY_S, end - now))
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
    except asyncio.CancelledError:
        log.warning(
            "the close of busy session %s was cut (the MCP process ends): it %s",
            session_id,
            LEFT_TO_REAPER,
        )
        raise
    finally:
        BUSY_CLOSING.pop(session_id, None)


# ----------------------------------------- streamable HTTP: the app's end releases the shared
def http_app(mcp: Any, connections: Connections) -> Any:
    """``mcp``'s streamable-HTTP Starlette app, whose lifespan releases what the process holds
    for every connection (``end_shared``) once the session manager has ended every run (each
    run's own end released its connection first)."""
    app = mcp.streamable_http_app()
    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(app_: Any) -> Any:
        try:
            async with inner(app_):
                yield
        finally:
            with anyio.CancelScope(shield=True):
                with anyio.move_on_after(END_BUDGET_S):
                    await connections.end_shared()

    app.router.lifespan_context = lifespan
    return app


def run_http(mcp: Any, connections: Connections) -> None:
    """Serve ``mcp`` over streamable HTTP, as ``mcp.run(transport="streamable-http")`` does
    (uvicorn, the same settings), with ``http_app``'s shutdown hook."""
    anyio.run(_serve_http, mcp, connections)


async def _serve_http(mcp: Any, connections: Connections) -> None:
    import uvicorn  # pylint: disable=import-outside-toplevel

    config = uvicorn.Config(
        http_app(mcp, connections),
        host=mcp.settings.host,
        port=mcp.settings.port,
        log_level=mcp.settings.log_level.lower(),
    )
    await uvicorn.Server(config).serve()


# ------------------------------------------------------- stdio: a SIGTERM releases first
def run_stdio(mcp: Any, connections: Connections) -> None:
    """Serve ``mcp`` over stdio, as ``mcp.run(transport="stdio")`` does, and release what the
    process holds when a SIGTERM comes. A stdio client ends the process with
    a closed stdin (the end hook releases), a SIGTERM, or both: mcp's own client sends SIGTERM
    2 s after it closes stdin, and SIGKILL 2 s after that; memscale's sends SIGTERM alone. Both
    ends also release what the process holds for every connection (``end_shared``)."""
    anyio.run(_serve_stdio, mcp, connections)


async def _serve_stdio(mcp: Any, connections: Connections) -> None:
    loop = asyncio.get_running_loop()
    installed = on_sigterm(loop, connections.end_all, _exit_by_sigterm(loop))
    _PROCESS_END.set(connections.end_shared)  # the run's end is the process's
    try:
        await mcp.run_stdio_async()
    finally:
        if installed:
            try:
                loop.remove_signal_handler(signal.SIGTERM)
            except Exception:  # pylint: disable=broad-exception-caught
                pass


def on_sigterm(
    loop: asyncio.AbstractEventLoop,
    release_all: Callable[[], Awaitable[Any]],
    exit_now: Callable[[], None],
) -> bool:
    """Install the SIGTERM handler: release (``terminate``), then ``exit_now``. False where the
    platform offers none (Windows): a SIGTERM then ends the process at once, as before."""
    started: List["asyncio.Task[Any]"] = []

    def handler() -> None:
        if not started:  # a second SIGTERM: the first one's release still runs
            started.append(loop.create_task(terminate(release_all, exit_now)))

    try:
        loop.add_signal_handler(signal.SIGTERM, handler)
    except (NotImplementedError, RuntimeError, ValueError, AttributeError) as exc:
        log.info("no SIGTERM handler here (%s): a SIGTERM ends the MCP at once", exc)
        return False
    return True


async def terminate(
    release_all: Callable[[], Awaitable[Any]],
    exit_now: Callable[[], None],
    budget_s: Optional[float] = None,
) -> None:
    """A SIGTERM came: release what no end has released yet, and give the end releases already
    running (a closed stdin) the rest of the budget (``TERM_BUDGET_S``); then name each session
    still busy, which stays leased until the server's lease reaper, and end the process."""
    with anyio.move_on_after(TERM_BUDGET_S if budget_s is None else budget_s):
        try:
            await release_all()
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception("the release at SIGTERM failed")
        pending = [f for f in _ENDING if not f.done()]
        if pending:
            await asyncio.wait(pending)
    for session_id in sorted(BUSY_CLOSING):  # an end release's close, not yet accepted
        log.warning(
            "the MCP ends on SIGTERM while session %s is still busy: it %s",
            session_id,
            LEFT_TO_REAPER,
        )
    exit_now()


def _exit_by_sigterm(loop: asyncio.AbstractEventLoop) -> Callable[[], None]:
    """End the process as the SIGTERM would have without the handler."""

    def exit_now() -> None:
        try:
            loop.remove_signal_handler(signal.SIGTERM)
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)

    return exit_now
