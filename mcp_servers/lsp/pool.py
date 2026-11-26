"""File→session bindings (the copied-buffer sync model) + warm scratch pool.

Copied-buffer model: the MCP NEVER writes files. Each file a connection opens maps to a
leased session of its own (keyed by MCP connection and path, as stepwise keys its theory:
two agents of one HTTP process never share one, M3); EVERY file-scoped tool call re-reads
the file from disk and, if the text changed since the last sync, pushes it via
``load_document(text, report=true)`` (the lean-lsp-mcp reload_from_disk analog). A
server-side 404 (the session was lost: evicted, reaped, its prover died) is not repeated (owner
decision M3: whether to retry is the caller's choice): the call answers ``session_gone``, the
binding drops the lost session, and the caller's next call on the file opens it on a fresh
session (with the binding's task group and heap) and loads it. A failure whose answer says
``state: discarded`` (a prover that died, e.g. of memory: a 503, or a 200 when no out-of-store
line came, MCP4-1) is a lost session too (MCP3-2).

Bindings ACQUIRE (not create) their session, passing the file's own header
imports as the acquire `theories`: a session released by another binding with
the same dependency key (task_group + heap / same imports, default field) is
reused warm — every sync reloads via load_document, which resets the backend,
so dirty reuse is safe. Theories-keyed acquire is also what lets non-`Main`
parents resolve at all: sessions only see theories from their own
heap-ancestor chain plus what they were acquired with.

Scratch sessions (for multi_attempt / run_code) are leased sessions keyed by
context (task_group, heap_session, imports, field), kept warm and reused — each
use is a load_document reset, so candidates never pollute each other (scratch.py).
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..common import (  # noqa: F401  (is_not_found re-exported)
    KIND_BINDING,
    GymClientMixin,
    SessionRegistry,
    is_discarded,
    is_lost,
    is_not_found,
)
from ..common.connections import Connections, close_when_free
from ..common.memory_facts import PROVER_END_FIELDS
from .config import Config
from .headers import (  # noqa: F401  (re-exported: they lived here until the size gate)
    attempt_prefix,
    field_for,
    header_fields,
    header_imports,
    header_text,
)
from .scratch import ScratchPoolMixin


def canonical_path(file_path: str) -> str:
    return os.path.realpath(os.path.expanduser(file_path))


def _busy_refusal(exc: httpx.HTTPStatusError) -> Optional[Dict[str, Any]]:
    """A 409 the server gave a close or release: the session is still in use, so nothing was
    done; with the server's retry hint."""
    if exc.response is None or exc.response.status_code != 409:
        return None
    try:
        body = exc.response.json()
    except Exception:  # pylint: disable=broad-exception-caught
        body = {}
    return {"error": body.get("error", "session_busy"),
            "detail": body.get("detail", "the session is busy"), "state": "unchanged",
            "retry": "after_seconds", "retry_after_s": body.get("retry_after_s", 5),
            "advice": ["The session is still running an operation; nothing was closed: call "
                       "isabelle_close again in a few seconds."]}


LOAD_FIELDS = ("success", "error", "error_kind", "state", "retry", "note", "used_sorry", "oracles",
               "failed_proofs", "memory_state", "heap_mb", "probe_age_s", *PROVER_END_FIELDS)
FILL_TERMINAL = ("done", "cancelled", "error")  # a fill job in these states runs no more steps


def _left_unchanged(exc: BaseException) -> bool:
    """True for a failed load whose answer says the document is as it was (``state:
    unchanged``: an admission refusal, a fill job that owns the document, a busy session).
    Any other failure may have changed it: a memory error resets it (503 ``memory_pressure``,
    ``state: reset``), a step-like failure rolls back, and a timeout, a lost answer or a body
    without the contract's ``state`` leaves it unknown (re-audit MCP2-2)."""
    resp = getattr(exc, "response", None) if isinstance(exc, httpx.HTTPStatusError) else None
    try:
        body = resp.json() if resp is not None else None
    except Exception:  # pylint: disable=broad-exception-caught
        body = None
    return isinstance(body, dict) and body.get("state") == "unchanged"


def _job_over(body: Dict[str, Any]) -> bool:
    """A fill status body (``{}``: the server has no job) of a job that runs no more steps."""
    return body.get("status") in (None, *FILL_TERMINAL)


def fill_owns_document(body: Dict[str, Any], why: str) -> Dict[str, Any]:
    """The answer of a read the fill job refused (re-audit MCP-4): the session holds the job's
    text, not the file, so nothing was read; the caller contract's fields, with the job's pass.
    A job that is stopping (C2) is ending: no "stop it" advice."""
    poll = ("The job is ending (it is being stopped): poll isabelle_fill_status(file_path) until "
            "it is over" if body.get("stopping") else
            "Poll isabelle_fill_status(file_path) until the job ends (or stop it with "
            "isabelle_fill_cancel(file_path))")
    return {"error": "fill_in_flight", "detail": f"{why}; this call shows nothing of it",
            "state": "unchanged", "retry": "after_seconds", "retry_after_s": 5,
            "fill": {k: body.get(k) for k in ("status", "pass", "done", "n", "stopping")},
            "advice": [f"{poll}, then repeat this call; isabelle_diagnostic_messages(file_path) "
                       "still shows the file's own diagnostics."]}


SPLIT_PASS = ("the file's fill job runs its split pass (pass 2): the file's session holds the "
              "job's own text (its pass-1 patch with the split skeletons), not the file")
FINAL_PASS = ("the file's fill job runs its final check of patched_text (pass 2): the file's "
              "session holds patched_text, the job's own text, not the file")
NO_PASS = ("the file's fill job runs, and its status does not say which pass: the file's session "
           "may hold the job's own text (its split pass or its final check), not the file")


def _not_pass_one(body: Dict[str, Any]) -> str:
    """Why a read is refused while the job's status does not say pass 1: the final check once
    the status shows one (MCP4-5), else the split pass."""
    if body.get("pass") is None:
        return NO_PASS
    return FINAL_PASS if (body.get("final_check") or {}).get("status") else SPLIT_PASS


def fill_ended_during_read(body: Dict[str, Any]) -> Dict[str, Any]:
    """The answer of a read during which the file's fill job ended (M3): the session may then
    have held the job's own text, so nothing is shown, and the read is not repeated for the
    caller; the binding forgot the document, so the caller's next call loads the file first."""
    return {"error": "fill_ended_during_call",
            "detail": ("the file's fill job ended while this call read the file's session, which "
                       "may then have held the job's own text, not the file; this call shows "
                       "nothing of it"),
            "state": "unchanged", "retry": "safe",
            "fill": {k: body.get(k) for k in ("status", "pass", "done", "n")},
            "advice": ["The MCP does not repeat the read for you. Your next call on the file "
                       "loads the file first and reads it; isabelle_fill_status(file_path) "
                       "shows the job's results."]}


def _released_text(binding: "FileBinding") -> str:
    """A released file session in words (the idle-release notice, M8)."""
    out = f"file {binding.file_path}"
    if binding.fill_job:
        out += " (its fill job, if it still ran, ended with the release)"
    return out


@dataclass
class FileBinding:
    file_path: str  # canonical
    session_id: str
    lease_id: str
    task_group: str
    heap_session: Optional[str] = None
    conn: Any = None  # the MCP connection that holds it (LspPool.conn_key)
    cached_text: Optional[str] = None
    last_report: Optional[Dict[str, Any]] = None
    # the load's own verdict (success, error, error_kind, state, retry, note, flags): the report
    # alone said success after a strict reset (caller-reporting M6)
    last_load: Dict[str, Any] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # a fill job was started and not yet seen to end: it owns the session's document (M8)
    fill_job: bool = False
    # the server lost the session (a 404): the next call opens the file on a fresh one (M3)
    lost: bool = False

    def forget_document(self) -> None:
        """The fill job is over, and the session's document may not be the file's text (its
        split pass loads its own patch and never loads the file back): the next sync loads the
        file (verify finding M8)."""
        self.fill_job, self.cached_text = False, None


class LspPool(GymClientMixin, ScratchPoolMixin):
    def __init__(self) -> None:
        self._init_client(Config.GYM_URL, Config.HTTP_TIMEOUT, Config.SERVER_UDS)
        self._bindings: Dict[Tuple[Any, str], FileBinding] = {}  # (connection, canonical path)
        self._bindings_lock = asyncio.Lock()
        self._creating: Dict[Tuple[Any, str], asyncio.Future] = {}  # in-flight creations (single-flight)
        # The callers' connections, each a handle that holds its MCP session object only weakly
        # (M7): no record here keeps a session object alive; one collected without on_end is
        # released (or, without its loop, dropped and recorded as residue).
        self.connections = Connections(
            self.release_connection, self.forget_connection, idle_s=Config.IDLE_RELEASE_S,
            setting="ISABELLE_MCP_LSP_IDLE_RELEASE_S",
            hint=("A file call opens its file again on a new session; call isabelle_open first "
                  "to choose its task_group or heap_session again."),
            release_shared=self.end_scratch)  # the warm scratch pool, at a stdio end (MCP3-1)
        self._default_conn = self.connections.default  # a call without ctx (direct calls, tests)
        self._init_scratch()  # the warm scratch pool (scratch.py)
        # What this process holds on the server (bindings + scratch; session and
        # lease kept here, never shown to the agent) — plan §2.C.
        self.registry = SessionRegistry()

    # ---------------------------------------------------------- file bindings

    def conn_key(self, ctx: Any) -> Any:
        """The handle of the caller's MCP connection, as stepwise finds it: ``ctx.session`` (one
        per HTTP connection, the only one under stdio), else the pool's default (a call without
        ctx). The handle holds the session object weakly (M7) and is noted for release when its
        MCP session ends (MCP-1)."""
        try:
            sess = ctx.session if ctx is not None else None
        except Exception:  # pylint: disable=broad-exception-caught  # outside a request
            sess = None
        return self.connections.key(sess)

    async def end_connection(self, conn: Any) -> None:
        """``on_end``: the MCP session of ``conn`` ended; release what it held, then its handle."""
        await self.release_connection(conn)
        self.connections.forget_key(conn)

    async def release_connection(self, conn: Any) -> List[str]:
        """Release each file session ``conn`` held (its MCP session ended, common.connections,
        re-audit MCP-1), as isabelle_close does (warm, or torn down with
        ``..._CLOSE_DESTROYS``); the server ends a fill job with its lease. Every session is
        offered its release at once, and one still busy is then closed once the server accepts
        (a stdio client gives the process seconds: one slow release or busy file must not hold
        back the others, MCP2-4, MCP3-1). The pool keeps nothing of ``conn``. What it released,
        in words."""
        async with self._bindings_lock:
            keys = [k for k in self._bindings if k[0] is conn]
            held = [self._bindings.pop(k) for k in keys]
        await asyncio.gather(*(self._end_binding(b) for b in held))
        self.registry.drop_owner(conn)
        return [_released_text(b) for b in held if not b.lost]  # a lost one held nothing (M3)

    async def _end_binding(self, binding: FileBinding) -> None:
        """Release (or destroy) one ended connection's file session; busy: close it when free."""
        refused = await (self._safe_destroy(binding) if Config.CLOSE_DESTROYS
                         else self._safe_release(binding))
        if refused is not None:  # busy: an operation it started still runs server-side
            self.registry.unregister(binding.session_id)
            await close_when_free(await self.client(), binding.session_id, binding.lease_id)

    def forget_connection(self, conn: Any) -> List[Dict[str, Any]]:
        """Drop every record of ``conn`` without a server call (M7: its session object was
        collected where no release could run); the sessions it held, as residue rows."""
        keys = [k for k in self._bindings if k[0] is conn]
        held = [self._bindings.pop(k) for k in keys]
        for key in [k for k in self._creating if k[0] is conn]:
            self._creating.pop(key, None)
        rows = [{"session_id": b.session_id, "kind": KIND_BINDING, "for": b.file_path}
                for b in held if not b.lost]
        seen = {b.session_id for b in held}
        rows += [{"session_id": e.session_id, "kind": e.kind, "for": e.label}
                 for e in self.registry.drop_owner(conn) if e.session_id not in seen]
        return rows

    async def _create_binding(
        self, canon: str, task_group: Optional[str], heap_session: Optional[str],
        label: Optional[str], conn: Any,
    ) -> FileBinding:
        # Check the path BEFORE acquiring anything: a binding used to be created
        # (and a server session leased) for any path, and only the later sync()
        # noticed the file was missing — so every typo or not-yet-written file
        # pinned a leased session under a bogus path until close / the lease
        # reaper (docs/ISSUES.md Bug 19, audit MCP-2).
        if not os.path.isfile(canon):
            raise FileNotFoundError(f"file not found: {canon}")
        c = await self.client()
        group = task_group or Config.DEFAULT_TASK_GROUP
        # The session must be acquired WITH the file's own imports: gym REPL
        # sessions only see theories from their own heap-ancestor chain, and
        # only a theories-keyed acquire pulls extra parents (Complex_Main,
        # "HOL-Analysis.Derivative", …) into the session's dependency context.
        # Without this, every LSP tool call on a non-Main file ran against a
        # session that could not resolve the file's imports ("Undefined type
        # name" after a ~130 s doomed parent-resolution attempt).
        # An unreadable (but existing) file falls back to the empty-deps key.
        imports: Optional[List[str]] = None
        suggested: Optional[str] = None
        try:
            with open(canon, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            text = None
        if text is not None:
            imports, suggested = await header_fields(c, text)
            imports = imports or None
        # Acquire (not create): sessions released by other bindings with the
        # same dependency key (task_group + heap / imports, default field)
        # are reused WARM instead of building a fresh session per file — but
        # CLEAN ONLY (reuse_dirty=False, the rule the chunk-centric pool has
        # always used, DESIGN_CHOICES 1.5/2.2): a released binding's session
        # still holds the previous file's document, and the server treats any
        # session with command history (load_document records one) as dirty.
        # Inheriting it exposed another attempt's proof between acquire and
        # the first sync and cost a full backend reset on that sync anyway —
        # no cheaper than a fresh session (docs/ISSUES.md Bug 21, audit MCP-4).
        # The label is re-applied on every acquire server-side, so a reused
        # session shows THIS file in the admin console, not its previous holder.
        # The field: the server's suggestion for the dotted imports when
        # Config.FIELD_FROM_IMPORTS is on, else the LSP's default (field_for).
        resp = await c.acquire_session(
            theories=imports, field=field_for(suggested), reuse_dirty=False,
            task_group=group, heap_session=heap_session, label=label or canon,
        )
        binding = FileBinding(
            file_path=canon,
            session_id=resp["session_id"],
            lease_id=resp["lease_id"],
            task_group=group,
            heap_session=heap_session,
            conn=conn,
        )
        self.registry.register(
            binding.session_id,
            binding.lease_id,
            KIND_BINDING,
            conn,  # the owner: the connection (its list, advice and release_idle see it)
            label=f"file {os.path.basename(canon)}",
            task_group=group,
            heap_session=heap_session,
            imports=tuple(imports or ()),
        )
        async with self._bindings_lock:
            old = self._bindings.pop((conn, canon), None)
            self._bindings[(conn, canon)] = binding
        if old is not None and not old.lost:
            await self._safe_release(old)
        return binding

    def peek_binding(self, file_path: str, ctx: Any = None) -> Optional[FileBinding]:
        """The caller's binding for a file if it holds one — NEVER opens
        (fill_status / fill_cancel after an MCP restart or on a mistyped path
        must answer `no_fill_job`, not acquire a session; review aa96c6d S1)."""
        binding = self._bindings.get((self.conn_key(ctx), canonical_path(file_path)))
        if binding is not None:
            self.registry.touch(binding.session_id)
        return binding

    async def get_binding(
        self, file_path: str, task_group: Optional[str] = None,
        heap_session: Optional[str] = None, label: Optional[str] = None, ctx: Any = None,
    ) -> FileBinding:
        """The caller's binding for a file; AUTO-OPENS with defaults on first use.

        SINGLE-FLIGHT per path: the lookup happens under `_bindings_lock`, and
        when no binding exists the first caller creates it while concurrent
        callers await the same in-flight creation. Before this, the unlocked
        `dict.get` let two concurrent first calls on one file (typical: a
        harness firing `isabelle_goal` and `isabelle_diagnostic_messages`
        together right after writing the file) each acquire a session; the
        second registration popped the first binding and released its session
        while the first caller was still using it (docs/ISSUES.md Bug 20,
        audit MCP-3)."""
        canon = canonical_path(file_path)
        key = (self.conn_key(ctx), canon)  # another connection's binding is never this one (M3)
        async with self._bindings_lock:
            binding = self._bindings.get(key)
            if binding is not None and not binding.lost:
                self.registry.touch(binding.session_id)
                return binding
            if binding is not None:  # its session was lost (M3): a fresh one, same settings
                task_group = task_group or binding.task_group
                heap_session = binding.heap_session if heap_session is None else heap_session
            fut = self._creating.get(key)
            creator = fut is None
            if creator:
                fut = asyncio.get_running_loop().create_future()
                self._creating[key] = fut
        if not creator:
            return await asyncio.shield(fut)  # the creator's result (or error)
        try:
            binding = await self._create_binding(canon, task_group, heap_session, label, key[0])
        except BaseException as e:
            if isinstance(e, Exception):
                fut.set_exception(e)
            else:
                fut.cancel()  # cancellation: waiters see CancelledError and may retry
            raise
        else:
            fut.set_result(binding)
            return binding
        finally:
            async with self._bindings_lock:
                if self._creating.get(key) is fut:
                    del self._creating[key]

    async def sync(self, binding: FileBinding) -> bool:
        """Re-read the file from disk; if changed vs the cache, push it via
        load_document(report=true). Returns True if a reload happened. An unchanged file
        is loaded again once a fill job started on the binding is over (M8).

        A 404 (the server lost the session) is not repeated (M3): the binding drops the
        session and the 404 goes to the caller; its next call opens the file on a fresh
        session. A load that failed with any answer but ``state: unchanged`` (a memory error
        resets the document, MCP2-2; a timeout leaves it unknown) makes the binding forget its
        text, so the next sync loads the file again. Raises FileNotFoundError for a missing
        file.
        """
        canon = binding.file_path
        if not os.path.isfile(canon):
            raise FileNotFoundError(f"file not found: {canon}")
        with open(canon, encoding="utf-8") as f:
            text = f.read()
        async with binding.lock:
            if text == binding.cached_text and not await self._fill_over(binding):
                return False
            c = await self.client()
            try:
                result = await c.load_document(
                    binding.session_id, text, report=True,
                    timeout=Config.LOAD_TIMEOUT, lease_id=binding.lease_id,
                )
            except BaseException as e:
                if is_lost(e):  # gone, or discarded with its prover (MCP3-2)
                    self.lose(binding)
                elif not _left_unchanged(e):
                    binding.cached_text = None  # the next sync loads the file again (MCP2-2)
                raise
            binding.last_report = result.get("report") or {}
            binding.last_load = {k: result.get(k) for k in LOAD_FIELDS if k in result}
            # cache the text only while the document holds it: a strict refusal or a reset-path
            # timeout left it empty, so the next sync must load again (M7)
            binding.cached_text = text if result.get("state") in (None, "kept") else None
            if is_discarded(result):  # a 200 whose prover was found dead (MCP4-1)
                self.lose(binding)
            return True

    async def _fill_over(self, binding: FileBinding) -> bool:
        """True once the fill job the binding follows is over (the server says so, or has no
        job): the binding then forgets the document, so sync loads the file (M8, also when
        nobody polled the job). False while the job runs, when it owns the document (a load
        would replace that under it), and when the binding follows no job."""
        if not binding.fill_job:
            return False
        if not _job_over(await self._job_status(binding)):
            return False
        binding.forget_document()
        return True

    async def _job_status(self, binding: FileBinding) -> Dict[str, Any]:
        """The status of the binding's fill job; ``{}`` when the server has none (404/410: no
        job, or no session, which the next load reports as ``session_gone``)."""
        try:
            return await (await self.client()).fill_status(
                binding.session_id, lease_id=binding.lease_id)
        except httpx.HTTPStatusError as e:
            if e.response is None or e.response.status_code not in (404, 410):
                raise
            return {}

    async def read(self, binding: FileBinding, fn) -> Any:
        """``call`` for a tool that reads the session's document (re-audit MCP-4). While the
        binding follows a fill job, that document is the file's text only in the job's first
        pass: the split pass (status ``pass`` 2) loads its own text. A read is shown only when
        the job's status says pass 1 both before and after it (the pass only grows, so the read
        ran in pass 1); in pass 2 the answer is ``fill_in_flight`` and nothing is shown. A job
        that was over before the read: the binding forgets its text and loads the file first.
        A job that ended during the read may have left its own text: nothing is shown, the
        binding forgets the document, and the read is not repeated (M3:
        ``fill_ended_during_call``; the caller's next call loads the file and reads it)."""
        following = binding.fill_job
        if following:
            before = await self._job_status(binding)
            if _job_over(before):  # the job is over: read the file, not its last text
                binding.forget_document()
                await self.sync(binding)
                following = False
            elif before.get("pass") != 1:
                return fill_owns_document(before, _not_pass_one(before))
        out = await self.call(binding, fn)
        # lost (MCP4-1): no job runs on; else no job before, none started meanwhile
        if binding.lost or not (following or binding.fill_job):
            return out
        after = await self._job_status(binding)
        if not _job_over(after):
            return out if after.get("pass") == 1 else fill_owns_document(after, _not_pass_one(after))
        binding.forget_document()  # it ended during the read: the next call loads the file
        return fill_ended_during_read(after)

    async def call(self, binding: FileBinding, fn, *args, **kwargs):
        """Run a client call against a binding's session. A 404 (the server lost the session)
        is not repeated (M3): the binding drops the session and the 404 goes to the caller; an
        answer that says ``state: discarded`` drops it too (MCP4-1)."""
        c = await self.client()
        self.registry.touch(binding.session_id)
        try:
            out = await fn(c, binding.session_id, *args, **kwargs)
        except httpx.HTTPStatusError as e:
            if is_lost(e):  # gone, or discarded with its prover (MCP3-2)
                self.lose(binding)
            raise
        if is_discarded(out):  # a 200 that says its prover was found dead (MCP4-1)
            self.lose(binding)
        return out

    def lose(self, binding: FileBinding) -> None:
        """The server lost the binding's session (a 404, or ``state: discarded`` in an error or
        a 200 answer: its prover died, MCP3-2, MCP4-1). The binding keeps its settings; the
        caller's next call on the file opens it on a fresh session (M3)."""
        self.registry.unregister(binding.session_id)
        binding.lost, binding.cached_text = True, None

    async def close_binding(self, file_path: str, destroy: bool = False, ctx: Any = None) -> bool:
        return bool((await self.close_binding_reported(file_path, destroy, ctx))["closed"])

    async def close_binding_reported(self, file_path: str, destroy: bool = False,
                                     ctx: Any = None) -> Dict[str, Any]:
        """Close or release the caller's session for the file and say what happened: a session
        still busy is not closed and stays bound (it would stay leased until the reaper;
        caller-reporting M16)."""
        key = (self.conn_key(ctx), canonical_path(file_path))
        async with self._bindings_lock:
            binding = self._bindings.pop(key, None)
        if binding is None:
            return {"closed": False, "note": "the file was not open; nothing was done"}
        refused = await (self._safe_destroy(binding) if destroy else self._safe_release(binding))
        if refused is not None:
            async with self._bindings_lock:
                self._bindings.setdefault(key, binding)
            return {"closed": False, **refused}
        return {"closed": True}

    async def release_idle_bindings(self, max_idle_s: float, ctx: Any = None) -> List[str]:
        """Release (warm, not destroy) every file the caller has open whose session has not
        been used for ``max_idle_s`` seconds: an unleased session is one the
        server may reclaim under pressure (owner decision D3 — the MCP lets
        go, the server never takes). Opt-in: the next sync costs a reload. Another
        connection's files are never touched (M3: that ended its session and fill job)."""
        conn = self.conn_key(ctx)
        idle = {e.session_id for e in self.registry.idle(
            conn, min_idle_s=max_idle_s, now=time.time(), kinds=(KIND_BINDING,))}
        paths = [p for (c, p), b in list(self._bindings.items()) if c is conn and b.session_id in idle]
        released = []
        for path in paths:
            if await self.close_binding(path, destroy=False, ctx=ctx):
                released.append(path)
        return released

    async def _safe_release(self, binding: FileBinding) -> Optional[Dict[str, Any]]:
        """None when released (or already gone); the server's refusal when it is busy."""
        if binding.lost:  # the server lost it already
            return None
        try:
            c = await self.client()
            await c.release_session(binding.session_id, lease_id=binding.lease_id)
        except httpx.HTTPStatusError as e:
            refused = _busy_refusal(e)
            if refused is not None:
                return refused
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        self.registry.unregister(binding.session_id)
        return None

    async def _safe_destroy(self, binding: FileBinding) -> Optional[Dict[str, Any]]:
        """Sanctioned immediate teardown: DELETE the binding's own session
        (authorized by the binding's own lease). The rebind-on-404 path
        recovers transparently if the file is opened again afterwards."""
        if binding.lost:  # the server lost it already
            return None
        try:
            c = await self.client()
            await c.close_session(binding.session_id, lease_id=binding.lease_id)
        except httpx.HTTPStatusError as e:
            refused = _busy_refusal(e)
            if refused is not None:
                return refused
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        self.registry.unregister(binding.session_id)
        return None
