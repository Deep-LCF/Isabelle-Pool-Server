"""One operation per session at a time (SRV-26; owner 2026-11-15: L1-L4 (a)).

A session runs every backend call on one worker thread, so single JVM calls never overlap,
but an operation made of several calls (``load_document``'s reset, ``enter_thy`` and step;
``execute_command``'s step and subgoal read; the checkpoints) did: a second request on the
same session landed between its calls, and both wrote the bookkeeping unguarded. Every
caller that reaches a session's backend now goes through this module:

- the routes (``run_op``), each with its own wait budget (``op_wait_s`` and the table below);
- the fill job, per step (``start_op``, whose future the job may shield and wait on);
- the sweep, which skips a busy session and waits at most a second otherwise.

The lock is an ``asyncio.Lock`` per session, so a waiting request costs no thread. It is held
until the operation's THREAD ends (a done-callback releases it), not until its awaiting
coroutine stops: a cancelled fill step or an expired Python wait never frees the session while
its call still runs. While held, the session counts as ``in_use``, so the idle reaper, LRU
eviction and ``close`` see every operation, reads included (REPL-17's read-route path).
A wait that expires answers 409 ``session_busy``: nothing ran, a retry is safe.
"""

from __future__ import annotations

import asyncio
import functools
import contextvars
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from server.app.core.config import Repl, Timeouts
from server.app.errors import Refused, Retry, SessionBusyError, State
from server.app.services import memory_suspension
from server.app.smallstep import clean_start
from server.app.services import oom_ranking
from server.app.gateway.backend_waits import probe_wait_s, report_call_wait_s
from server.app.gateway.threaded_backend import T

BUSY_TEXT = ("another operation is running on this session; nothing was run, retry when it "
             "has finished")
BUSY_FILL_TEXT = ("a fill_sorries job is running on this session; nothing was run: retry when "
                  "it has finished, or cancel it (DELETE …/fill_sorries)")  # IR-31 (U11's plan)


def busy_text(session: Any) -> str:
    """The 409 text: it names a fill job when one runs on the session (round 3 review IR-31)."""
    return BUSY_FILL_TEXT if getattr(session, "fill_job_active", False) else BUSY_TEXT


def _fill_job_ended(session: Any, task: Any) -> None:
    if getattr(session, "fill_job_task", None) is task:  # not a newer job's flag (IR-56)
        session.fill_job_active = False


def fill_owns_document(session: Any) -> bool:
    """A fill job runs on the session, or its POST loads the text (``fill_loading``): a call that
    changes the document is refused meanwhile (``deps.editing_session``, verify J10; and again
    under the session's lock, ``check_request``, re-audit ISO-1)."""
    own = vars(session) if hasattr(session, "__dict__") else {}
    return bool(own.get("fill_loading") or own.get("fill_job_active"))


FILL_OWNS_TEXT = ("a fill_sorries job is running on this session and works on its document; "
                  "nothing was run: poll GET …/fill_sorries until it ends, or cancel it "
                  "(DELETE …/fill_sorries)")


def fill_in_flight() -> Refused:
    """409 ``fill_in_flight``: the call would change the document a fill job works on."""
    return Refused(409, "fill_in_flight", FILL_OWNS_TEXT, State.UNCHANGED, Retry.AFTER_SECONDS,
                   retry_after_s=5)


def mark_fill_job(session: Any, task: "asyncio.Task[Any]") -> None:
    """The session carries a fill job until ``task`` ends (``busy_text``)."""
    session.fill_job_active, session.fill_job_task = True, task
    task.add_done_callback(functools.partial(_fill_job_ended, session))


def op_lock(session: Any) -> asyncio.Lock:
    """The session's operation lock, made on first use (``vars``: test fakes of every kind,
    and no ``__getattr__``). Only the event loop thread calls this, so creation cannot race."""
    lock = vars(session).get("_op_lock")
    if not isinstance(lock, asyncio.Lock):
        lock = vars(session)["_op_lock"] = asyncio.Lock()
    return lock


def op_wait_s(timeout: Optional[float] = None) -> float:
    """The lock wait of an operation with a request budget: the call's own Python wait
    (budget + two probes + grace, ``backend_waits``)."""
    return report_call_wait_s(Timeouts.COMMAND_DEFAULT if timeout is None else timeout)


def read_wait_s() -> float:
    """The lock wait of a read query: one probe's wait."""
    return probe_wait_s()


def global_facts_wait_s() -> float:
    """The lock wait of ``global_facts``: its own budget (minutes) plus the grace."""
    return float(Repl.GLOBAL_FACTS_TIMEOUT_MIN) * 60.0 + Timeouts.BACKEND_GRACE_S


@dataclass(frozen=True)
class RequestClaim:
    """The lease a request was resolved under (``deps.leased_session``). Its operations check it
    again once they hold the session's lock (re-audit ISO-2): the dependency's check runs before
    the lock wait, and a release and another client's acquire can land in between."""

    lease_id: str
    recheck: Callable[[], Any]  # the dependency's own lease check: raises its answer
    edits: bool = False  # the request changes the document (``deps.editing_session``)
    adds: bool = False  # it adds text: refused on a suspended session (``memory_suspension``)


_REQUEST: "contextvars.ContextVar[Optional[RequestClaim]]" = contextvars.ContextVar(
    "ips_request_claim", default=None)


def claim_request(lease_id: str, recheck: Callable[[], Any]) -> None:
    """Record the request's lease in its own context (an async dependency or the handler's task:
    FastAPI runs a sync dependency in a copy of the context, which the handler never sees)."""
    _REQUEST.set(RequestClaim(lease_id, recheck))


def claim_edits() -> None:
    """The request changes the session's document: its operations are refused while a fill job
    owns the document, checked once they hold the lock (re-audit ISO-1)."""
    claim = _REQUEST.get()
    if claim is not None:
        _REQUEST.set(RequestClaim(claim.lease_id, claim.recheck, edits=True, adds=claim.adds))


def claim_adds() -> None:
    """The request adds text to the document (a step, a chunk, a load, a theory entry, a fill
    POST, a diagnostic): on a session a memory error suspended, its operation reads the memory
    tier once it holds the lock (``memory_suspension.admit``; owner, round 2 decision 1). Apart
    from ``edits``: a fill POST adds its text but owns the document it loads."""
    claim = _REQUEST.get()
    if claim is not None:
        _REQUEST.set(RequestClaim(claim.lease_id, claim.recheck, edits=claim.edits, adds=True))


def current_claim() -> Optional[RequestClaim]:
    return _REQUEST.get()


def no_request() -> None:
    """A task that outlives its request (the fill job) runs as no request: its operations are the
    job's, on its own sessions and helpers, and its end is tied to the lease (release cancels it)."""
    _REQUEST.set(None)


def check_request(session: Any) -> None:
    """With the session's lock held and the operation counted as ``in_use`` (so no release can
    pass meanwhile): when the session is no longer under the request's lease (released, perhaps
    acquired by another client), raise what the lease check answers now; when the request
    changes the document and a fill job owns it (a job, or a fill POST's load, that came after
    the request's own dependency check), 409 ``fill_in_flight``. Nothing runs. The flags are
    written on the event loop only, so this check and the operation's start are one step."""
    claim = _REQUEST.get()
    if claim is None:
        return
    if getattr(session, "lease_id", claim.lease_id) != claim.lease_id:
        claim.recheck()  # the manager's answer: 404 session_gone, or the lease error
    if claim.edits and fill_owns_document(session):
        raise fill_in_flight()


def _claim(session: Any, acquire: bool) -> None:
    fn = getattr(session, "_acquire_request" if acquire else "_release_request", None)
    if fn is not None:
        fn()
    oom_ranking.rank_session(session)  # leased with an operation 300, idle 500 (L10, F3)


async def start_op(session: Any, fn: Callable[[], T], wait_s: float,
                   take_slot: Optional[Callable[[], Awaitable[Any]]] = None, *,
                   resets: bool = False,
                   check: Optional[Callable[[], None]] = None) -> "asyncio.Future[T]":
    """Take the lock (at most ``wait_s``), then ``take_slot`` if given, claim ``in_use``, start
    ``fn`` in a thread and return its future. The lock and the claim are released when that
    future is done.

    ``take_slot`` (FILL-4, owner O4): a sledgehammer slot is taken only once the session is
    ours, so a call waiting for its session holds no global slot, and a fill step and an
    interactive sledgehammer on one session can no longer take the two in opposite orders
    and stall each other. If it raises (a refusal, an expired park), the lock is released
    and nothing runs; the caller releases a slot it took after the operation. The session
    counts as ``in_use`` from the lock on, a parked slot wait included (round 3 review
    IR-31: it read as idle while a fill step parked for up to its ``max_total_s``). While it
    waits for the slot, it is also ``waiting_for_slot``: nothing runs on its backend then, so
    the sweep still judges its prover (``mid_operation``; IR-43).

    A session that went to a new lease owes a reset of its document: ``fn`` runs after it, in
    the same operation, unless ``fn`` is a whole-document load (``resets``; ``clean_start``, A3).

    A request's operation checks its lease again here, with the lock held (``check_request``,
    re-audit ISO-2): the old holder's late request never runs on the next holder's session.
    A request that adds text to a session a memory error suspended runs only when memory is no
    longer critical (``memory_suspension.admit``, round 2 decision 1).
    ``check`` is the caller's own condition, also run once the lock is held: when it raises,
    nothing runs (a fill job's probe or reload after ``max_total_s``, re-audit FILL-4)."""
    lock = op_lock(session)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=max(0.001, wait_s))
    except asyncio.TimeoutError:
        raise SessionBusyError(busy_text(session)) from None
    _claim(session, True)
    try:
        check_request(session)  # in_use from here: a release (on the loop) now refuses
        claim = _REQUEST.get()
        if claim is not None and claim.adds:  # a memory error's suspension (round 2 decision 1)
            await memory_suspension.admit(session)
        if check is not None:
            check()
        if take_slot is not None:
            session.waiting_for_slot = True
            try:
                await take_slot()
            finally:
                session.waiting_for_slot = False
        ctx = contextvars.copy_context()  # the request's logging context, as to_thread does
        fut: "asyncio.Future[T]" = asyncio.get_running_loop().run_in_executor(
            None, ctx.run, clean_start.first(session, fn, resets))
    except BaseException:
        _claim(session, False)
        lock.release()
        raise

    def _done(_f: Any) -> None:
        _claim(session, False)
        lock.release()

    fut.add_done_callback(_done)
    return fut


async def run_op(session: Any, fn: Callable[[], T], wait_s: float,
                 take_slot: Optional[Callable[[], Awaitable[Any]]] = None, *,
                 resets: bool = False, check: Optional[Callable[[], None]] = None) -> T:
    """``start_op`` and wait for the result. Shielded: a cancelled request leaves the thread
    (and so the lock) to finish, like ``asyncio.to_thread``'s thread."""
    fut = await start_op(session, fn, wait_s, take_slot, resets=resets, check=check)
    return await asyncio.shield(fut)


async def wait_free(session: Any, wait_s: float) -> bool:
    """Wait at most ``wait_s`` until no operation holds the session (its thread has ended);
    True when it is free. Takes nothing: a cancelled fill job's caller waits here before it
    releases or closes the session (audit F11)."""
    lock = op_lock(session)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=max(0.001, wait_s))
    except asyncio.TimeoutError:
        return False
    lock.release()
    return True


def mid_operation(session: Any) -> bool:
    """An operation may be using the session's backend now (a reset replaces its prover; the
    sweep leaves its dead-prover check to the request, SRV-34). A step parked for a slot runs
    nothing, so it is not: a prover that dies meanwhile is the sweep's (round 3 review IR-43)."""
    return bool(getattr(session, "in_use", False)) and not getattr(session, "waiting_for_slot", False)


def busy(session: Any) -> bool:
    """An operation holds the session now (the sweep skips it)."""
    return op_lock(session).locked()
