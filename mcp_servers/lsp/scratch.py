"""The LSP MCP's warm scratch pool (for isabelle_multi_attempt / isabelle_run_code), a mixin of
``LspPool`` (moved out of pool.py at the source-size gate, isolation round 2).

Scratch sessions are leased sessions keyed by context (task_group, heap_session, imports,
field), kept warm and reused: each use is a load_document reset, so candidates never pollute
each other. Every connection of the process shares them (registry ``SHARED_KINDS``). A warm
session the server lost (a 404) is dropped, and the call answers ``session_gone``
(``scratch_gone``): the MCP never repeats a caller's call (owner decision M3); the caller's
next call takes a fresh session.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from ..common import KIND_SCRATCH, SessionRegistry, ToolNames, is_not_found
from ..common.memory_advice import contract_answer, parse_http_error
from .config import Config

SCRATCH_GONE = ("The warm scratch session this call took was gone (see detail): nothing ran on "
                "it, and the MCP dropped it, so your next call takes a fresh one. The MCP does "
                "not repeat the call for you: whether to call again is yours to decide.")


def scratch_gone(exc: BaseException, tools: ToolNames) -> Dict[str, Any]:
    """The answer of a scratch call whose warm session the server lost (a 404, M3): the
    server's contract fields when it sent them, with the scratch advice."""
    info = parse_http_error(exc)
    if isinstance(info["body"].get("retry"), str):
        out = contract_answer(info, tools)
    else:
        out = {"detail": info["detail"]}
    out["error"] = out.get("error") or "session_gone"
    out["advice"] = [SCRATCH_GONE]
    return out


class ScratchPoolMixin:
    """The scratch pool; ``LspPool`` provides ``client()`` and ``registry``."""

    registry: SessionRegistry
    client: Callable[[], Awaitable[Any]]

    def _init_scratch(self) -> None:
        # scratch pool: context key -> (queue of idle sessions, created count)
        self._scratch: Dict[Tuple, asyncio.Queue] = {}
        self._scratch_counts: Dict[Tuple, int] = {}
        self._scratch_lock = asyncio.Lock()
        self._retire_tasks: set = set()  # deferred closes of busy dropped sessions

    def scratch_key(
        self, task_group: Optional[str], heap_session: Optional[str],
        imports: List[str], field: Optional[str],
    ) -> Tuple:
        return (
            task_group or Config.DEFAULT_TASK_GROUP,
            heap_session or "",
            tuple(sorted(imports)),
            field or Config.DEFAULT_FIELD,
        )

    async def acquire_scratch(self, key: Tuple) -> Tuple[str, str]:
        """Get a warm scratch session for the context (create if under the cap,
        else wait — at most Config.SCRATCH_WAIT_TIMEOUT — for one to be returned).

        Prefer the `scratch_session` bracket: a slot taken here and never
        returned (a cancelled caller, an exception path without `finally`)
        used to leave the NEXT caller waiting forever once the cap was reached
        (docs/ISSUES.md Bug 17, audit MCP-1). The bounded wait turns that into a
        clear error naming the cap and the wait."""
        async with self._scratch_lock:
            queue = self._scratch.setdefault(key, asyncio.Queue())
        while True:
            try:
                sid, lease, released_at = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if time.time() - released_at > Config.SCRATCH_IDLE_S:
                # Warm but idle too long: let go (it is leased, so only the MCP
                # can free it — review f1fb31a / plan G4).
                await self.drop_scratch(key, sid, lease)
                continue
            self.registry.touch(sid)
            return sid, lease
        async with self._scratch_lock:
            count = self._scratch_counts.get(key, 0)
            if count < Config.SCRATCH_POOL_SIZE:
                self._scratch_counts[key] = count + 1
                create = True
            else:
                create = False
        if not create:
            try:
                sid, lease, _ = await asyncio.wait_for(
                    queue.get(), Config.SCRATCH_WAIT_TIMEOUT
                )
                self.registry.touch(sid)
                return sid, lease
            except asyncio.TimeoutError:
                raise RuntimeError(
                    f"scratch pool exhausted: all {Config.SCRATCH_POOL_SIZE} scratch "
                    f"session(s) for this context stayed busy for "
                    f"{Config.SCRATCH_WAIT_TIMEOUT:.0f}s (ISABELLE_MCP_LSP_SCRATCH_POOL_SIZE / "
                    f"ISABELLE_MCP_LSP_SCRATCH_WAIT_TIMEOUT)"
                ) from None
        task_group, heap_session, imports, field = key
        try:
            c = await self.client()
            resp = await c.create_session(
                theories=list(imports) or None,
                field=field,
                task_group=task_group,
                heap_session=heap_session or None,
                label=f"scratch:{task_group}:{heap_session or 'plain'}",
            )
            self.registry.register(
                resp["session_id"],
                resp["lease_id"],
                KIND_SCRATCH,
                f"scratch:{task_group}:{heap_session or 'plain'}",
                label=f"scratch {task_group}/{heap_session or 'plain'}",
                task_group=task_group,
                heap_session=heap_session or None,
                imports=imports,
            )
            return resp["session_id"], resp["lease_id"]
        except BaseException:
            async with self._scratch_lock:
                self._scratch_counts[key] -= 1
            raise

    @contextlib.asynccontextmanager
    async def scratch_session(self, key: Tuple):
        """Acquire a scratch session and ALWAYS give the slot back, whatever
        happens in the body:
          - normal exit, or an ordinary exception → release (warm, reusable);
          - a 404 from the server (session evicted) → drop (count decremented,
            closed best-effort) so the next acquire creates a fresh one;
          - cancellation / any other BaseException → drop as well: a load may
            still be in flight on that session, so handing it to the next caller
            would answer them with "busy"; a fresh session is the safe choice.
        Before this bracket the tools released only on the success path and in
        an `except Exception`, which a CancelledError (BaseException) skips — one
        client disconnect mid-attempt lost the slot for the rest of the run
        (Bug 17 / audit MCP-1)."""
        session_id, lease_id = await self.acquire_scratch(key)
        outcome = "release"
        try:
            yield session_id, lease_id
        except Exception as e:
            outcome = "drop" if is_not_found(e) else "release"
            raise
        except BaseException:
            outcome = "drop"
            raise
        finally:
            if outcome == "drop":
                await self.drop_scratch(key, session_id, lease_id)
            else:
                await self.release_scratch(key, session_id, lease_id)

    async def with_scratch(self, key: Tuple, fn):
        """Run ``await fn(session_id, lease_id)`` on a scratch session of the context, once.
        When the server answers 404 (the warm session was evicted, its prover died, or a
        timed-out chunk took it down), the bracket drops it and the error goes to the caller
        (the tools answer ``scratch_gone``): the call is not repeated (owner decision M3,
        2026-11-20; it used to run once more on a fresh session, which a heavy or a
        memory-starved call must not do unasked). The caller's next call takes a fresh one."""
        async with self.scratch_session(key) as (session_id, lease_id):
            return await fn(session_id, lease_id)

    async def release_scratch(self, key: Tuple, session_id: str, lease_id: str) -> None:
        queue = self._scratch.get(key)
        self.registry.touch(session_id)
        if queue is not None:
            queue.put_nowait((session_id, lease_id, time.time()))

    async def retire_idle_scratch(self, max_idle_s: float = 0.0) -> int:
        """Close every warm scratch session idle for at least ``max_idle_s``
        seconds (0 = all idle ones). Returns how many were closed. Used by
        isabelle_release_idle and by the memory reminder hook."""
        now = time.time()
        dropped = 0
        for key, queue in list(self._scratch.items()):
            keep = []
            while True:
                try:
                    item = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                sid, lease, released_at = item
                if now - released_at >= max_idle_s:
                    await self.drop_scratch(key, sid, lease)
                    dropped += 1
                else:
                    keep.append(item)
            for item in keep:
                queue.put_nowait(item)
        return dropped

    async def drop_scratch(self, key: Tuple, session_id: str, lease_id: str) -> None:
        """Discard a scratch session (404, or an aborted use) and close it
        best-effort. A session whose load is still running server-side cannot be
        closed OR released (busy → 409); then a background task retries the
        close for a while (`_retire_later`), so the session does not sit leased
        and idle — blocking a pool slot — until the abandoned-lease reaper."""
        async with self._scratch_lock:
            self._scratch_counts[key] = max(0, self._scratch_counts.get(key, 1) - 1)
        self.registry.unregister(session_id)
        try:
            c = await self.client()
            await c.close_session(session_id, lease_id=lease_id)
        except Exception:
            task = asyncio.create_task(self._retire_later(session_id, lease_id))
            self._retire_tasks.add(task)
            task.add_done_callback(self._retire_tasks.discard)

    async def _retire_later(self, session_id: str, lease_id: str,
                            every_s: float = 5.0) -> None:
        """Retry closing a busy scratch session until it succeeds, it vanishes,
        or the attempt budget (+ grace) is exhausted."""
        deadline = asyncio.get_running_loop().time() + Config.ATTEMPT_TIMEOUT + 60.0
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(every_s)
            try:
                c = await self.client()
                await c.close_session(session_id, lease_id=lease_id)
                return
            except Exception as e:  # noqa: BLE001
                if is_not_found(e):
                    return  # already gone (evicted / closed elsewhere)
