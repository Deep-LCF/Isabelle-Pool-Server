"""Per-MCP-connection leased-session pool + concurrent batch fan-out.

The "current session" is keyed by the MCP connection (``id(ctx.session)``) so concurrent
Streamable-HTTP clients are isolated and never share Isabelle state — this is what keeps us
from re-introducing the single-global-session limitation of other Isabelle MCP servers.
All Isabelle access goes through one shared ``PoolAsyncClient`` (httpx is safe for
concurrent requests on distinct sessions/leases).
"""
from __future__ import annotations

import asyncio
import weakref
from dataclasses import dataclass
from typing import Any, List, MutableMapping, Optional

import httpx

from client.async_client import PoolAsyncClient

from ..common import (
    KIND_BATCH,
    KIND_THEORY,
    GymClientMixin,
    SessionRegistry,
    translate_http_error,
)
from ..common.connections import close_when_free, note_connection
from .config import TOOLS, Config


@dataclass
class Current:
    session_id: str
    lease_id: Optional[str]
    theory: str


class _StdioKey:
    """Weak-referenceable sentinel key for transports without a per-connection
    session object (e.g. stdio). Held strongly by the pool, so its entry lives
    for the pool's lifetime."""


class SessionPool(GymClientMixin):
    def __init__(self) -> None:
        self._init_client(Config.GYM_URL, Config.HTTP_TIMEOUT, Config.SERVER_UDS)
        # Keyed by the MCP session OBJECT (weakly): a dropped connection's
        # entry vanishes with its session, and a recycled id() can never bind
        # a new connection to a stale Current (the old id-string keys leaked
        # and were recyclable). When a connection's MCP session ends, its
        # session is closed (release_connection, re-audit MCP-1); one left
        # behind otherwise is reclaimed by the server's abandoned-lease reaper.
        self._current: "MutableMapping[Any, Current]" = weakref.WeakKeyDictionary()
        self._default_key = _StdioKey()  # stable sentinel for keyless transports
        self._lock = asyncio.Lock()
        # What this process holds on the server (session + lease kept here,
        # never shown to the agent) — the registration list of plan §2.C.
        self.registry = SessionRegistry()

    def conn_key(self, ctx: Any) -> Any:
        """Per-connection key: the MCP session object itself (weak-keyed);
        falls back to a pool-owned sentinel (e.g. stdio, or no ctx at all)."""
        if ctx is None:
            return self._default_key
        try:
            sess = ctx.session
            if sess is not None:
                weakref.ref(sess)  # verify weak-referenceable
                note_connection(sess)  # released when its MCP session ends (MCP-1)
                return sess
        except Exception:
            pass
        return self._default_key

    async def release_connection(self, key: Any) -> None:
        """The MCP session of ``key`` ended (common.connections, re-audit MCP-1): close its
        theory session, as close_theory does; a session still busy is closed once the server
        accepts. The registry (whose entry held the session strongly, so the weak key never
        let go) keeps nothing of ``key``."""
        async with self._lock:
            cur = self._current.pop(key, None)
        if cur is not None and await self._safe_close(cur) is not None:
            self.registry.unregister(cur.session_id)  # busy: an operation still runs on it
            await close_when_free(await self.client(), cur.session_id, cur.lease_id)
        self.registry.drop_owner(key)

    async def _begin_theory(self, name: str, imports: List[str], field: str):
        """Acquire a leased session and enter+begin the theory. The SERVER builds the
        correctly-quoted `theory ... begin` header from `imports` (see session.enter_thy),
        so the MCP layer never constructs Isar header text or worries about quoting.

        If enter_theory fails, the just-acquired session is closed before re-raising —
        otherwise it would stay exclusively leased (invisible to acquire_session) until
        the server's abandoned-lease reaper fires (MAX_LEASE_AGE, 2h)."""
        c = await self.client()
        # reuse_dirty=False: never accept a pooled session that has ANY command
        # history. A leaked dirty session once let an agent see a PREVIOUS
        # attempt's in-progress proof via source() (stepwise/run1 rep0,
        # 2026-07-10) — clean-only reuse closes that class regardless of how
        # the dirty session escaped its lease.
        sp = await c.acquire_session(list(imports), field, reuse_dirty=False)
        sid, lease = sp["session_id"], sp.get("lease_id")
        try:
            await c.enter_theory(sid, name, imports=list(imports), lease_id=lease)
        except BaseException:
            try:
                await c.close_session(sid, lease_id=lease)
            except Exception:
                pass
            raise
        return sid, lease

    async def open_theory(self, ctx: Any, name: str, imports: List[str], field: str) -> Current:
        key = self.conn_key(ctx)
        async with self._lock:
            old = self._current.pop(key, None)
        if old is not None:
            await self._safe_close(old)
        sid, lease = await self._begin_theory(name, imports, field)
        cur = Current(session_id=sid, lease_id=lease, theory=name)
        self.registry.register(
            sid, lease, KIND_THEORY, key, label=f"theory {name}", imports=tuple(imports)
        )
        async with self._lock:
            self._current[key] = cur
        return cur

    def require_current(self, ctx: Any) -> Current:
        cur = self._current.get(self.conn_key(ctx))
        if cur is None:
            raise RuntimeError("No active theory for this connection — call enter_theory first.")
        self.registry.touch(cur.session_id)
        return cur

    async def _safe_close(self, cur: Current) -> Optional[str]:
        """DELETE the gym session (destroys the backend). None when closed or already gone; the
        server's reason when it refused (busy: an operation still runs; caller-reporting M16)."""
        try:
            c = await self.client()
            await c.close_session(cur.session_id, lease_id=cur.lease_id)
        except Exception as e:  # pylint: disable=broad-exception-caught
            resp = getattr(e, "response", None)
            if resp is not None and resp.status_code == 409:
                return str((resp.json() or {}).get("detail") or "the session is busy")
        self.registry.unregister(cur.session_id)
        return None

    async def close_for(self, ctx: Any) -> bool:
        return (await self.close_for_reported(ctx)) == "closed"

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
                    sid, lease = await self._begin_theory(name, imports, field)
                    self.registry.register(
                        sid,
                        lease,
                        KIND_BATCH,
                        owner,
                        label=f"batch {name}",
                        imports=tuple(imports),
                    )
                    rep = await c.verify_chunk(sid, chunk, timeout=timeout, lease_id=lease)
                    cmds = rep.get("commands", []) or []
                    return {
                        "name": name,
                        "success": rep.get("success"),
                        "timed_out": rep.get("timed_out"),
                        "stuck_line": rep.get("stuck_line"),
                        "execution_time": rep.get("execution_time"),
                        # D1: a rolled-back chunk has every command ok and an error
                        "error": rep.get("error"),
                        "proof_open": rep.get("proof_open"),
                        "used_sorry": rep.get("used_sorry"),
                        "n_failed": sum(1 for x in cmds if x.get("status") == "failed"),
                        "n_running": sum(1 for x in cmds if x.get("status") == "running"),
                    }
                except httpx.HTTPStatusError as e:
                    # A memory 503 (the create is the gated call) becomes the
                    # structured item: error=memory_pressure + advice (review d2bc679 B1).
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
                    if sid is not None:
                        self.registry.unregister(sid)
                        try:
                            await c.close_session(sid, lease_id=lease)
                        except Exception:
                            pass

        return list(await asyncio.gather(*(run_one(it) for it in items)))
