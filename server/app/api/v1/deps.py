"""Shared FastAPI dependencies and request-level guards for the v1 API.

Every session-scoped endpoint used to repeat the same four lines: read the
``X-Lease-Id`` header, require it, resolve the session with ``require_lease``,
and open a ``logging_context(session_id=...)``. ``LeasedSession`` does that
once, as a dependency, so a handler declares ``session: LeasedSession`` and
gets the resolved, lease-checked session with the log context already set.

Admin gating and path-segment validation live here too so the three
destructive heap endpoints and the admin listing share one implementation.
"""
import asyncio
import functools
import time
from contextlib import asynccontextmanager
from typing import Annotated, AsyncIterator, Awaitable, Callable, List, Optional

from fastapi import Depends, Header, concurrency

from server.app.errors import SessionPoisoned
from server.app.services.backend_waits import POISONED_TEXT

from server.app.core import metrics
from server.app.core.config import Server
from server.app.core.input_guards import validate_safe_name
from server.app.core.logging import get_logger, set_logging_context
from server.app.dependencies import get_heap_pool, get_session_manager
from server.app.errors import Refused, Retry, SessionLeaseError, SlotsBusyError, State
from server.app.services.heap_pool import HeapPool
from server.app.services.session import _Isabelle_Session
from server.app.services.session_manager import SessionManager
from server.app.services.session_ops import (
    claim_adds, claim_edits, claim_request, fill_in_flight, fill_owns_document)
from server.app.services.sledgehammer_slots import SlotWaitExpired

logger = get_logger(__name__)

# Header parameters, declared once. The alias is what appears in OpenAPI.
LeaseHeader = Annotated[Optional[str], Header(alias="X-Lease-Id")]
AdminTokenHeader = Annotated[Optional[str], Header(alias="X-Admin-Token")]

SessionManagerDep = Annotated[SessionManager, Depends(get_session_manager)]
HeapPoolDep = Annotated[HeapPool, Depends(get_heap_pool)]


def require_lease_id(x_lease_id: Optional[str]) -> str:
    if not x_lease_id:
        raise SessionLeaseError("Missing X-Lease-Id header: send the lease id the session was "
                                "created or acquired with", retry=Retry.CHANGE_INPUT)  # CR-5
    return x_lease_id


def require_admin_token(x_admin_token: Optional[str]) -> None:
    """403 unless ISABELLE_ADMIN_TOKEN is configured AND matches the header.
    Mismatches are logged (brute-force visibility)."""
    if not Server.ADMIN_TOKEN:
        logger.warning("admin token not configured")
        raise Refused(403, "admin_token_required", "this server has no admin token configured "
                      "(ISABELLE_ADMIN_TOKEN), so no admin call can succeed; nothing was done",
                      State.UNCHANGED, Retry.NEVER)
    if x_admin_token != Server.ADMIN_TOKEN:
        logger.warning("admin token mismatch")
        raise Refused(403, "admin_token_required", "the X-Admin-Token header is missing or "
                      "wrong; nothing was done", State.UNCHANGED, Retry.CHANGE_INPUT)


def safe_segment(value: str, what: str) -> str:
    """Path-parameter form of input_guards.validate_safe_name → 422."""
    try:
        return validate_safe_name(value, what)
    except ValueError as e:
        raise Refused(422, "invalid_name", f"{e}; nothing was done", State.UNCHANGED,
                      Retry.CHANGE_INPUT) from None


def leased_session(
    session_id: str,
    x_lease_id: Optional[str] = Header(None, alias="X-Lease-Id"),
    session_manager: SessionManager = Depends(get_session_manager),
) -> _Isabelle_Session:
    """Resolve ``{session_id}`` under its lease and tag the log context.

    The context is set (not reset) on purpose: the request-logging middleware
    runs the handler in its own task, so the tag dies with the request. The
    lease check runs after tagging so a lease error is logged with the id.
    """
    set_logging_context(session_id=session_id)
    lease_id = require_lease_id(x_lease_id)
    session = session_manager.get_session(session_id, lease_id=lease_id, require_lease=True)
    # A real session sets `poisoned` in __init__; read the instance dict, so stand-ins whose
    # every attribute access is an error (the security tests) are left alone.
    if getattr(session, "__dict__", {}).get("poisoned", False):  # state unknown: discard, 404
        raise SessionPoisoned(POISONED_TEXT)  # main.py's handler discards it (SRV-28)
    if isinstance(getattr(session, "__dict__", None), dict):
        # any call under a lease counts as use: `acquire` with reuse_dirty=false then skips the
        # session, which enter_theory and verify_chunk used to leave looking clean (audit F13);
        # and the reaper's "no use for ISABELLE_MAX_LEASE_AGE" reads its activity time, which
        # every call under the lease moves here, reads too (owner D5, seventh round, END8-3)
        session.__dict__["used"] = True
        session.__dict__["last_activity"] = time.time()
    _claim(session_id, lease_id, session_manager)  # a direct caller's task (tests)
    return session


def _claim(session_id: str, lease_id: str, session_manager: SessionManager) -> None:
    """The request's operations check this lease again once they hold the session's lock: the old
    holder's late request runs nothing on the next holder's session (re-audit ISO-2)."""
    claim_request(lease_id, functools.partial(session_manager.get_session, session_id,
                                              lease_id=lease_id, require_lease=True))


async def leased_in_request(
    session_id: str,
    x_lease_id: Optional[str] = Header(None, alias="X-Lease-Id"),
    session_manager: SessionManager = Depends(get_session_manager),
) -> _Isabelle_Session:
    """``leased_session`` in the thread pool (it takes the manager's lock), then its claim and log
    tag in the request's own context: FastAPI runs a sync dependency in a copy of the context,
    which the handler never sees, so both are set again here, where the handler sees them."""
    session: _Isabelle_Session = await concurrency.run_in_threadpool(  # FastAPI's own pool
        leased_session, session_id, x_lease_id, session_manager)
    set_logging_context(session_id=session_id)
    _claim(session_id, require_lease_id(x_lease_id), session_manager)
    return session


LeasedSession = Annotated[_Isabelle_Session, Depends(leased_in_request)]


def editing_session(session: _Isabelle_Session = Depends(leased_in_request)) -> _Isabelle_Session:
    """A call that changes the session's document: refused (409 ``fill_in_flight``, nothing ran)
    while a fill job runs on the session or its POST loads the text, since the job's steps use
    the command indices of the document it loaded (verify J10, results round B6). The claim says
    so, and its operations check it again once they hold the session's lock (re-audit ISO-1): a
    fill POST that arrives after this check and before the lock is seen there."""
    if fill_owns_document(session):
        raise fill_in_flight()
    claim_edits()  # a direct caller's task (tests)
    return session


async def editing_in_request(session: _Isabelle_Session = Depends(leased_in_request)
                             ) -> _Isabelle_Session:
    """``editing_session`` in the request's own context, where the handler sees its claim."""
    editing_session(session)  # flags only: no I/O, so on the event loop
    claim_edits()
    return session


EditingSession = Annotated[_Isabelle_Session, Depends(editing_in_request)]


async def adding_in_request(session: _Isabelle_Session = Depends(editing_in_request)
                            ) -> _Isabelle_Session:
    """A call that adds text to the document (step, chunk, load, theory entry, diagnostic): on a
    session a memory error suspended, its operation runs only when memory is no longer critical,
    read once it holds the lock (``memory_suspension.admit``; owner, round 2 decision 1)."""
    claim_adds()
    return session


AddingSession = Annotated[_Isabelle_Session, Depends(adding_in_request)]


@asynccontextmanager
async def sledgehammer_slot(session_manager: SessionManager, wait_s: Optional[float] = None
                            ) -> AsyncIterator[Callable[[], Awaitable[None]]]:
    """Bound concurrent sledgehammers so a burst cannot OOM-kill the gateway (ISSUES Bug 6).

    Yields ``take``: the caller passes it to ``run_op(take_slot=take)``, so the slot is taken
    only after the session's operation lock (FILL-4, owner O4: a call that waits for its
    session holds no global slot, and the fill job and this route take the two in one order).
    The slot is released on exit if it was taken; the in-flight gauge covers the wait.
    ``wait_s`` bounds the wait for a slot, which now holds the session's lock (round 3 review
    IR-31): when every slot stays busy that long, 409 and nothing ran. The deadline is set on
    entry, so the lock wait and the slot wait share one budget (IR-55)."""
    # Batch 3: at the critical tier heavy work is refused (503 with the facts);
    # light calls still proceed. Never at warning (plan-review answer 4).
    refuse = getattr(session_manager, "refuse_heavy_if_critical", None)
    if refuse is not None:
        await asyncio.to_thread(refuse, "sledgehammer")
    slots = getattr(session_manager, "slots", None)
    sem = getattr(session_manager, "sledgehammer_sem", None)
    taken: List[str] = []
    deadline = None if wait_s is None else time.time() + wait_s  # with the lock wait (IR-55)

    async def take() -> None:
        if slots is not None:
            # fill_sorries §1.4: the tier-aware counter shared with fill steps;
            # parkable=False keeps the synchronous call refused at capacity 0.
            try:
                await slots.acquire(parkable=False, deadline=deadline)
            except SlotWaitExpired:
                raise SlotsBusyError(
                    f"every sledgehammer slot stayed in use until this request's wait "
                    f"({wait_s:.0f} s) ran out; nothing was run, retry later") from None
            taken.append("slots")
        elif sem is not None:
            await sem.acquire()
            taken.append("sem")

    metrics.sledgehammer_inflight.inc()
    try:
        yield take
    finally:
        if slots is not None and "slots" in taken:
            await slots.release()
        if sem is not None and "sem" in taken:
            sem.release()
        metrics.sledgehammer_inflight.dec()
