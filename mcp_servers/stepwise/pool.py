"""Per-MCP-connection leased-session pool + concurrent batch fan-out.

The "current session" is keyed by the MCP connection (a handle of ``ctx.session``,
common.connections.Conn) so concurrent Streamable-HTTP clients are isolated and never share
Isabelle state — this is what keeps us from re-introducing the single-global-session limitation
of other Isabelle MCP servers. All Isabelle access goes through one shared ``PoolAsyncClient``
(httpx is safe for concurrent requests on distinct sessions/leases).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from client.async_client import PoolAsyncClient

from ..common import (
    KIND_BATCH,
    KIND_THEORY,
    GymPool,
    SessionRegistry,
    is_not_found,
    translate_http_error,
)
from ..common.connections import Connections, close_when_free
from ..common.memory_facts import prover_end_lines
from .config import TOOLS, Config


@dataclass
class Current:
    session_id: str
    lease_id: Optional[str]
    theory: str


class SessionPool(GymPool):
    def __init__(self) -> None:
        self._init_client(Config.GYM_URL, Config.HTTP_TIMEOUT, Config.SERVER_UDS)
        # Keyed by the connection's handle (common.connections.Conn), which holds the MCP
        # session object only weakly: no record here keeps a session object alive, and a
        # recycled id() can never bind a new connection to a stale Current. When a
        # connection's MCP session ends, its session is closed (end_connection); when its
        # session object is collected without that, the handle's records go
        # (released on its loop, else dropped and recorded as residue).
        self.connections = Connections(
            self.release_connection,
            self.forget_connection,
            idle_s=Config.IDLE_RELEASE_S,
            setting="ISABELLE_MCP_IDLE_RELEASE_S",
            hint="Call enter_theory(name, imports) to start a theory again.",
        )
        self._current: Dict[Any, Current] = {}
        self._default_key = self.connections.default  # stable key for keyless calls
        self._lock = asyncio.Lock()
        # What this process holds on the server (session + lease kept here,
        # never shown to the agent): the registration list.
        self.registry = SessionRegistry()

    def conn_key(self, ctx: Any) -> Any:
        """Per-connection key: the handle of the MCP session object (held weakly); the pool's
        default handle without one (e.g. no ctx at all)."""
        try:
            sess = ctx.session if ctx is not None else None
        except Exception:  # pylint: disable=broad-exception-caught  # outside a request
            sess = None
        return self.connections.key(sess)

    async def end_connection(self, key: Any) -> None:
        """``on_end``: the MCP session of ``key`` ended; release what it held, then its handle."""
        await self.release_connection(key)
        self.connections.forget_key(key)

    async def release_connection(self, key: Any) -> List[str]:
        """Close every session ``key`` holds (its MCP session ended, common.connections),
        as close_theory does, all at once: its theory, and each session a
        ``verify_batch`` item or an ``enter_theory`` held whose own close was not seen (a call
        the end cut, a refused close). A session still busy is closed once the
        server accepts. The pool keeps nothing of ``key``: its records go before the first
        await, so a second release that overlaps this one (the end and a collected session
        object) closes nothing twice. What it closed, in words."""
        async with self._lock:
            cur = self._current.pop(key, None)
            entries = self.registry.drop_owner(key)
        held = {e.session_id: (e.lease_id, e.label) for e in entries}
        if cur is not None:
            held[cur.session_id] = (cur.lease_id, None)
        await asyncio.gather(*(self._end_close(sid, lease) for sid, (lease, _) in held.items()))
        what = [f"theory {cur.theory} (its proof state is gone)"] if cur is not None else []
        return what + [
            f"{label or 'a session'} (left by a call that did not end)"
            for sid, (_, label) in held.items()
            if cur is None or sid != cur.session_id
        ]

    async def _end_close(self, session_id: str, lease_id: Optional[str]) -> None:
        """Close one session at a connection's end; busy (409): close it once the server
        accepts (``close_when_free``)."""
        c = await self.client()
        try:
            await c.close_session(session_id, lease_id=lease_id)
        except httpx.HTTPStatusError as e:
            if not is_not_found(e) and e.response is not None and e.response.status_code == 409:
                await close_when_free(c, session_id, lease_id)
        except Exception:  # pylint: disable=broad-exception-caught  # the server is away
            pass
        self.registry.unregister(session_id)

    async def _close_seen(self, session_id: str, lease_id: Optional[str]) -> bool:
        """Close a session a call held; True once the close is seen (accepted, or the session
        was gone). A cancellation passes through: the record stays for the end release."""
        try:
            await (await self.client()).close_session(session_id, lease_id=lease_id)
        except Exception as e:  # pylint: disable=broad-exception-caught
            return is_not_found(e)
        return True

    def forget_connection(self, key: Any) -> List[Dict[str, Any]]:
        """Drop every record of ``key`` without a server call (its session object was
        collected where no release could run); the sessions it held, as residue rows."""
        cur = self._current.pop(key, None)
        rows = (
            [{"session_id": cur.session_id, "kind": KIND_THEORY, "for": f"theory {cur.theory}"}]
            if cur is not None
            else []
        )
        seen = {r["session_id"] for r in rows}
        rows += [
            {"session_id": e.session_id, "kind": e.kind, "for": e.label}
            for e in self.registry.drop_owner(key)
            if e.session_id not in seen
        ]
        return rows

    async def _begin_theory(
        self,
        name: str,
        imports: List[str],
        field: str,
        owner: Any = None,
        kind: str = KIND_THEORY,
        label: Optional[str] = None,
    ):
        """Acquire a leased session and enter+begin the theory. The SERVER builds the
        correctly-quoted `theory ... begin` header from `imports` (see session.enter_thy),
        so the MCP layer never constructs Isar header text or worries about quoting.

        The session is recorded for ``owner`` (the caller's connection) as soon as it is
        acquired, so the connection's end release closes it even when this call is cut.
        If enter_theory fails, the just-acquired session is closed before
        re-raising — otherwise it would stay exclusively leased (invisible to acquire_session)
        until the server's abandoned-lease reaper fires (MAX_LEASE_AGE, 2h); the record goes
        only once that close is seen."""
        c = await self.client()
        # reuse_dirty=False: never accept a pooled session that has ANY command
        # history. A leaked dirty session would let an agent see a PREVIOUS
        # attempt's in-progress proof via source(); clean-only reuse closes
        # that class regardless of how the dirty session escaped its lease.
        sp = await c.acquire_session(list(imports), field, reuse_dirty=False)
        sid, lease = sp["session_id"], sp.get("lease_id")
        self.registry.register(
            sid, lease, kind, owner, label=label or f"theory {name}", imports=tuple(imports)
        )
        try:
            await c.enter_theory(sid, name, imports=list(imports), lease_id=lease)
        except BaseException:
            if await self._close_seen(sid, lease):  # a cut close keeps the record
                self.registry.unregister(sid)
            raise
        return sid, lease

    async def open_theory(self, ctx: Any, name: str, imports: List[str], field: str) -> Current:
        key = self.conn_key(ctx)
        async with self._lock:
            old = self._current.pop(key, None)
        if old is not None:
            await self._safe_close(old)
        sid, lease = await self._begin_theory(name, imports, field, owner=key)
        cur = Current(session_id=sid, lease_id=lease, theory=name)
        self.registry.register(
            sid, lease, KIND_THEORY, key, label=f"theory {name}", imports=tuple(imports)
        )
        async with self._lock:
            self._current[key] = cur
        return cur

    def lose_current(self, key: Any, session_id: Optional[str]) -> None:
        """The server says ``session_id`` is gone (a 404 that says so, or ``state: discarded``:
        its prover died, e.g. of memory): forget it, and drop the connection's
        theory only when that is its session, so the next call asks for enter_theory instead of
        answering ``session_gone`` once more. A late answer about an earlier theory's session
        never drops a theory entered after it; None (no session named) drops
        nothing."""
        if session_id is None:
            return
        cur = self._current.get(key)
        if cur is not None and cur.session_id == session_id:
            self._current.pop(key, None)
        self.registry.unregister(session_id)

    def require_current(self, ctx: Any) -> Current:
        cur = self._current.get(self.conn_key(ctx))
        if cur is None:
            raise RuntimeError("No active theory for this connection — call enter_theory first.")
        self.registry.touch(cur.session_id)
        return cur

    async def _safe_close(self, cur: Current) -> Optional[str]:
        """DELETE the gym session (destroys the backend). None when closed or already gone; the
        server's reason when it refused (busy: an operation still runs)."""
        try:
            c = await self.client()
            await c.close_session(cur.session_id, lease_id=cur.lease_id)
        except Exception as e:  # pylint: disable=broad-exception-caught
            resp = getattr(e, "response", None)
            if resp is not None and resp.status_code == 409:
                return str((resp.json() or {}).get("detail") or "the session is busy")
        self.registry.unregister(cur.session_id)
        return None

    async def close_for_reported(self, ctx: Any) -> str:
        """``closed``, ``no active session``, or why it was not closed (it stays current)."""
        async with self._lock:
            cur = self._current.pop(self.conn_key(ctx), None)
        if cur is None:
            return "no active session"
        refused = await self._safe_close(cur)
        if refused is None:
            return "closed"
        async with self._lock:
            self._current.setdefault(self.conn_key(ctx), cur)
        return f"not closed: {refused}; nothing was done, retry close_theory in a few seconds"

    async def verify_batch(
        self,
        items: List[Dict[str, Any]],
        max_parallel: int,
        timeout: float,
        owner: Any = None,
    ) -> List[Dict[str, Any]]:
        """Verify many independent chunks CONCURRENTLY across the server's session pool.

        Each item = {name, imports?, field?, chunk}. Bounded by a semaphore so we never
        oversubscribe the server pool / memory gate. This single tool is how a sequential
        MCP agent exploits the server's inter-session parallelism. ``owner`` is the
        connection key, so the registry attributes the transient sessions to it.
        """
        c = await self.client()
        cap = max(1, min(int(max_parallel), Config.MAX_PARALLEL))
        sem = asyncio.Semaphore(cap)

        async def run_one(item: Dict[str, Any]) -> Dict[str, Any]:
            name = item.get("name", "Chunk")
            imports = item.get("imports") or ["Main"]
            field = item.get("field") or Config.DEFAULT_FIELD
            chunk = item.get("chunk", "")
            async with sem:
                sid = lease = None
                try:
                    sid, lease = await self._begin_theory(
                        name, imports, field, owner=owner, kind=KIND_BATCH, label=f"batch {name}"
                    )
                    rep = await c.verify_chunk(sid, chunk, timeout=timeout, lease_id=lease)
                    cmds = rep.get("commands", []) or []
                    item = {
                        "name": name,
                        "success": rep.get("success"),
                        "timed_out": rep.get("timed_out"),
                        "stuck_line": rep.get("stuck_line"),
                        "execution_time": rep.get("execution_time"),
                        # a rolled-back chunk has every command ok and an error
                        "error": rep.get("error"),
                        "proof_open": rep.get("proof_open"),
                        "used_sorry": rep.get("used_sorry"),
                        "n_failed": sum(1 for x in cmds if x.get("status") == "failed"),
                        "n_running": sum(1 for x in cmds if x.get("status") == "running"),
                    }
                    # every other field the server sent passes (its commands are counted above)
                    item.update(
                        {
                            k: v
                            for k, v in rep.items()
                            if k not in item and k != "commands" and v is not None
                        }
                    )
                    words = prover_end_lines(rep)  # a dead prover's fields in words
                    return {**item, "advice": words} if words else item
                except httpx.HTTPStatusError as e:
                    # A memory 503 (the create is the gated call) becomes the
                    # structured item: error=memory_pressure + advice.
                    return {
                        "name": name,
                        **translate_http_error(
                            e,
                            self.registry,
                            owner,
                            tools=TOOLS,
                            idle_s=Config.ADVICE_IDLE_S,
                        ),
                    }
                except Exception as e:  # noqa: BLE001
                    return {"name": name, "error": f"{type(e).__name__}: {e}"}
                finally:
                    # the record goes once the close is seen: a close the end of the MCP session
                    # cut, or one the server refused, is offered again by the end release
                    if sid is not None and await self._close_seen(sid, lease):
                        self.registry.unregister(sid)

        return list(await asyncio.gather(*(run_one(it) for it in items)))
