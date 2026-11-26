"""Admission and relief (the memory round, design (B); owner, 2026-11-25, sub-decision ③ "a"; the
rules and their reasons: ``docs/MEMORY.md``, "Admission" and "Relief").

- **The pool**, by count, before any prover starts: the sessions in the pool, the create in flight
  and this one must fit ``pool_size``. Idle sessions with no lease are closed for it, the largest
  first; with too few of them the create answers 503 ``pool_full`` and closes nothing.
- **Memory**: a create (or a build, ``MemoryPolicyMixin.require_memory_for_build``) starts only if
  a fresh reading admits it (``MemoryMonitor.can_admit``: under the threshold, above the floor,
  and the host above its floor). No size is estimated and none is reserved.
- **One create at a time** (``create_turn``): the turn is held from the admission until the new
  session's prover runs, so each create's reading includes the previous create's prover.
- **Relief** (``relieve``): one procedure for a create the reading refuses and for the sweep at
  critical. Idle sessions with no lease are closed one at a time, the largest first (RSS, read
  fresh; the heap where no RSS can be read), with a fresh reading after each (also after a
  candidate that was skipped: closed by another path, leased or busy), until the reading admits.
  A close that failed to stop its prover stops the relief (``relief_stopped``). When the host
  itself is under its floor and the idle sessions' memory cannot lift it, nothing is closed: IPS
  never closes its sessions for memory other processes hold.
- **One admission or relief at a time** (``manager.relief_lock``, held by the worker thread that
  runs it, so a cancelled create's thread keeps it until its closes end): each reads after the
  other's closes. The sweep does not wait for it: while another admission or relief runs, the
  sweep skips its relief (``relieve_unless_running``). A create cancelled while its thread waits
  for the lock does nothing once it holds it. Lock order: ``relief_lock``, then the pool's lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import threading
from typing import Any, AsyncIterator, List, Optional, Tuple

from server.app.core import metrics
from server.app.core.logging import get_logger, logging_context
from server.app.errors import PoolExhausted
from server.app.memory import safety_net
from server.app.memory.memory_monitor import MemorySnapshot

logger = get_logger(__name__)

REFUSED_POOL = "pool_full"
REFUSED_HOST_FLOOR = "host_floor"
REFUSED_MEMORY = "memory"

RELIEF_WHY = "the server closed it under memory pressure: it was idle and unleased"
POOL_WHY = "the server closed it to make room in the pool for a new session: it was idle and unleased"


def size_bytes(session: Any) -> int:
    """What closing ``session`` frees, as measured: its prover tree's RSS, else its ML heap from
    Isabelle's statistics stream (a host with no ``/proc``), else 0."""
    for attr in ("rss_bytes", "heap_bytes"):
        value = getattr(session, attr, None)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    return 0


def _idle_in_order(manager: Any) -> List[Tuple[Any, int]]:
    """The idle sessions with no lease and their size, the largest first. Caller holds the pool's
    lock."""
    idle = [(sid, size_bytes(s)) for sid, s in manager._lru.items()  # pylint: disable=protected-access
            if not s.in_use and not s.leased]
    return sorted(idle, key=lambda p: p[1], reverse=True)


def _floor_holds(manager: Any, snap: Optional[MemorySnapshot], idle: List[Tuple[Any, int]]) -> bool:
    """The host itself is under the available floor (other processes' memory) and the idle
    sessions' memory cannot lift it: no IPS session is closed for it."""
    floor = int(getattr(getattr(manager, "memory", None), "min_available_bytes", 0))
    host = None if snap is None else snap.host_available_bytes
    return host is not None and host < floor and host + sum(m for _sid, m in idle) < floor


def _excess(manager: Any, adding: int = 1) -> int:
    """How many sessions the pool is over ``pool_size`` with ``adding`` more. Caller holds the
    lock."""
    total = len(manager._lru) + int(getattr(manager, "creates_in_flight", 0)) + adding  # pylint: disable=protected-access
    return total - int(manager.pool_size)


def refusal_reason(manager: Any, snap: Optional[MemorySnapshot]) -> Optional[str]:
    """Why a create would be refused now, read from the facts alone (no close): ``pool_full`` when
    the pool is full even with every idle session closed, ``host_floor`` when the host is under
    its floor for memory others hold, ``memory`` when the reading refuses (a create would then run
    the relief first); None when it would be admitted. Memory management off: the pool only."""
    with manager._lock:  # pylint: disable=protected-access
        idle = _idle_in_order(manager)
        excess = _excess(manager)
    if excess > len(idle):
        return REFUSED_POOL
    if not manager.memory_management_enabled or snap is None:
        return None
    if _floor_holds(manager, snap, idle):
        return REFUSED_HOST_FLOOR
    return None if manager.memory.can_admit(snap) else REFUSED_MEMORY


def close_one(manager: Any, sid: Any, why: str, kind: str) -> Tuple[bool, Optional[str]]:
    """Close the session ``sid`` if it is still idle with no lease (one taken meanwhile is left):
    ``(closed, failure)``. A close returns after its prover's exit; ``failure`` says that its
    prover could not be stopped. Synchronous: call it in a worker thread."""
    with manager._lock:  # pylint: disable=protected-access
        sess = manager._lru.get(sid)  # pylint: disable=protected-access
        if sess is None or sess.in_use or sess.leased:
            return False, None
        manager.pop_ended_locked(sid, why)
    try:
        with logging_context(session_id=sid, field=getattr(sess, "field", None)):
            logger.warning("closing idle session (%s)", kind)
            sess.close()
            metrics.sessions_evicted.labels(kind).inc()
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("failed to close idle session sid=%s (%s)", sid, kind)
    failed = getattr(sess, "close_failure", None)
    if failed:
        safety_net.record("relief_stopped", session_id=str(sid), reason=str(failed)[:300])
        return True, str(failed)
    return True, None


def relieve(manager: Any, where: str, purpose: str) -> Tuple[MemorySnapshot, bool]:
    """The relief: on a fresh reading that refuses, close idle sessions with no lease one at a
    time, the largest first, with a fresh reading after each, until the reading admits; a close
    that failed to stop its prover stops it; nothing is closed for memory others hold. Returns the
    last reading and whether it admits. ``purpose`` (``create`` or ``sweep``) is recorded with
    each close. Synchronous: call it in a worker thread. Leased sessions are never touched. Holds
    ``manager.relief_lock`` (one admission or relief at a time)."""
    with manager.relief_lock:
        return _relieve(manager, where, purpose)


def relieve_unless_running(manager: Any, where: str, purpose: str) -> Optional[MemorySnapshot]:
    """The sweep's relief: skipped (None) while another relief or admission runs, which reads
    after each of its closes and stops at the same reading; else ``relieve``'s last reading.
    Synchronous."""
    if not manager.relief_lock.acquire(blocking=False):
        logger.info("relief skipped where=%s: another relief or admission runs", where)
        return None
    try:
        return _relieve(manager, where, purpose)[0]
    finally:
        manager.relief_lock.release()


def _relieve(manager: Any, where: str, purpose: str) -> Tuple[MemorySnapshot, bool]:
    """``relieve``'s body; the caller holds ``manager.relief_lock``."""
    snap = manager.memory.read()
    if manager.memory.can_admit(snap):
        return snap, True
    sample = getattr(manager, "sample_sessions_rss", None)
    sampled = sample() if callable(sample) else None  # the sizes as measured now
    if isinstance(sampled, dict) and sampled.get("dead"):  # a dead prover was discarded: read again
        snap = manager.memory.read()
        if manager.memory.can_admit(snap):
            return snap, True
    with manager._lock:  # pylint: disable=protected-access
        idle = _idle_in_order(manager)
    if _floor_holds(manager, snap, idle):
        logger.warning("relief: the host is under its floor for memory others hold; nothing "
                       "closed where=%s", where)
        return snap, False
    for sid, size in idle:
        before = snap
        closed, failed = close_one(manager, sid, RELIEF_WHY, "memory")
        if not closed:  # leased, busy or closed by another path meanwhile: read again
            snap = manager.memory.read()
            if manager.memory.can_admit(snap):
                break
            continue
        snap = manager.memory.read()
        safety_net.record("relief", session_id=str(sid), purpose=purpose,
                          size_mb=round(size / (1024.0 * 1024.0), 1),
                          pressure_pct_before=round(before.pressure_pct, 1),
                          pressure_pct_after=round(snap.pressure_pct, 1))
        logger.warning("relief closed an idle session pressure=%.1f%% -> %.1f%% where=%s",
                       before.pressure_pct, snap.pressure_pct, where)
        if failed is not None or manager.memory.can_admit(snap):
            break
    return snap, manager.memory.can_admit(snap)


def _make_room(manager: Any, where: str) -> None:
    """The pool, by count: close idle sessions with no lease, the largest first, until this create
    fits ``pool_size``; 503 ``pool_full`` when too few are idle. Synchronous."""
    with manager._lock:  # pylint: disable=protected-access
        idle = _idle_in_order(manager)
        excess = _excess(manager)
    if excess > len(idle):
        metrics.pool_exhausted.labels("all_busy").inc()
        raise PoolExhausted(
            f"Session pool is full ({manager.pool_size} sessions) and all sessions are actively "
            f"processing requests or leased; nothing was created. Whether a retry helps is "
            f"unknown: the caller decides (or raises ISABELLE_POOL_SIZE).")
    for sid, _size in idle:
        with manager._lock:  # pylint: disable=protected-access
            if _excess(manager) <= 0:
                return
        closed, failed = close_one(manager, sid, POOL_WHY, "pool")
        if failed is not None:
            break
    with manager._lock:  # pylint: disable=protected-access
        still = _excess(manager)
    if still > 0:
        metrics.pool_exhausted.labels("all_busy").inc()
        raise PoolExhausted(
            f"Session pool is full ({manager.pool_size} sessions): the idle sessions could not "
            f"all be closed; nothing was created. Whether a retry helps is unknown: the caller "
            f"decides.")
    logger.debug("pool room made where=%s", where)


def _admit(manager: Any, where: str, gone: Optional[threading.Event] = None) -> None:
    """A create's admission, before any prover starts (synchronous; the caller holds the create
    turn): the pool by count, then the memory on a fresh reading with the relief when it refuses.
    Holds ``manager.relief_lock`` for its whole run, so a cancelled create's thread keeps it until
    it ends; ``gone`` set (the create was cancelled before the lock was free): nothing is done."""
    with manager.relief_lock:
        if gone is not None and gone.is_set():
            logger.info("admission skipped where=%s: its create was cancelled", where)
            return
        _admit_locked(manager, where)


def _admit_locked(manager: Any, where: str) -> None:
    with manager._lock:  # pylint: disable=protected-access
        idle, excess = _idle_in_order(manager), _excess(manager)
    if excess > len(idle):  # refused at once, nothing closed
        _make_room(manager, where)
    if manager.memory_management_enabled:
        snap, admitted = relieve(manager, where, "create")
        if not admitted:
            raise manager.create_refused(where, snap)
    _make_room(manager, where)


@dataclasses.dataclass
class _Turn:
    loop: asyncio.AbstractEventLoop
    lock: asyncio.Lock


@contextlib.asynccontextmanager
async def create_turn(manager: Any) -> AsyncIterator[None]:
    """One create at a time, server-wide: held from the admission until the new session's prover
    runs (one lock per event loop: the tests run several)."""
    loop = asyncio.get_running_loop()
    turn = getattr(manager, "_create_turn", None)
    if turn is None or turn.loop is not loop:
        turn = _Turn(loop, asyncio.Lock())
        manager._create_turn = turn  # pylint: disable=protected-access
    async with turn.lock:
        yield


async def admit_create(manager: Any, where: str) -> None:
    """A create's admission (see the module); the caller holds ``create_turn``. Raises 503
    ``pool_full`` or ``memory_pressure`` (``retry: unknown``, the facts); returns when admitted,
    and the caller reserves the pool place with no await in between."""
    gone = threading.Event()
    try:
        await asyncio.to_thread(_admit, manager, where, gone)
    except BaseException:
        gone.set()  # a cancelled create: its thread, once it holds the lock, does nothing
        raise
