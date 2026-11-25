"""The admission plan: one function for the memory facts' dry run and a real create (the replacement
round, M3; owner, 2026-11-24: "ok plan function looks good"; ``docs/MEMORY.md`` §2).

``plan(manager, field, snapshot)`` answers, for one new session of ``field`` on one reading:
whether it is admitted, which idle sessions with no lease it closes first (in order), and the
headroom left after them. The facts report it for each field; a create runs it on a fresh reading,
closes the planned sessions one at a time (each close returns after its prover's exit), reads once
and decides with the same function. Two differences are inherent and stated in the docs: the plan
counts a session's last RSS reading where the close frees what the kernel measures, and other
calls run between a plan and its create.

The rules, in order:
- **The pool:** this create, the creates in flight and the sessions in the pool must fit
  ``pool_size`` once the planned sessions are closed: checked before any prover starts.
- **The host floor:** when the host itself is under the available floor (other users' memory),
  idle sessions are closed only if their counted memory would lift it; otherwise the plan refuses
  at once and closes nothing (owner: never close IPS's sessions for memory others hold).
- **The budget rule** (``admits_session``: the threshold and the floor with the reserved work and
  the field's estimate): idle sessions are counted as closed, the largest RSS first, while the
  rule refuses. A plan that is refused even with every idle session closed closes nothing, unless
  an idle session with no RSS reading is among them: what it frees is **unknown**, not 0, so the
  plan says ``unknown`` and a create closes its sessions one at a time, a reading and a decision
  after each, stopping when admitted (owner D1, seventh round, MEM8-2; decision 3 (b)).

The sweep's relief (L2) does not use the plan's refusal: at critical it closes idle sessions with
no lease one at a time, in the plan's order, with a reading after each, while the tier is
critical (``relief_order``; owner D1, MEM8-1). The host floor's rule holds for both.
"""

from __future__ import annotations

import dataclasses
import asyncio
from typing import Any, List, Optional, Tuple

from server.app.core import metrics
from server.app.core.logging import get_logger, logging_context
from server.app.errors import PoolExhausted
from server.app.services import safety_net
from server.app.services.memory_monitor import MemorySnapshot

logger = get_logger(__name__)

REFUSED_POOL = "pool_full"
REFUSED_HOST_FLOOR = "host_floor"
REFUSED_MEMORY = "memory"


@dataclasses.dataclass(frozen=True)
class Plan:
    """One plan: ``admit``; ``closes``, the idle sessions with no lease to close first, in order
    (empty when refused, but for ``unknown``); ``headroom_bytes`` after them (None with no known
    limit); ``reason``: None when admitted, else ``pool_full``, ``host_floor`` or ``memory``;
    ``unknown``: refused on the counted memory, but ``closes`` holds idle sessions with no RSS
    reading, so a create may close them and decide on one fresh reading (owner D1)."""
    admit: bool
    closes: Tuple[Any, ...]
    headroom_bytes: Optional[int]
    reason: Optional[str]
    unknown: bool = False


def _idle_in_order(manager: Any) -> List[Tuple[Any, Optional[int]]]:
    """The idle sessions with no lease, with their counted memory (last RSS reading; None, unknown,
    when never read: no theory begun, so no prover pid): the largest first; unsized ones after,
    oldest first. Caller holds the pool's lock."""
    idle = [(sid, s) for sid, s in manager._lru.items()  # pylint: disable=protected-access
            if not s.in_use and not s.leased]
    sized = sorted(((sid, int(s.rss_bytes)) for sid, s in idle if getattr(s, "rss_bytes", None)),
                   key=lambda p: p[1], reverse=True)
    unsized: List[Tuple[Any, Optional[int]]] = [(sid, None) for sid, s in idle if not getattr(s, "rss_bytes", None)]
    return list(sized) + unsized


def _floor_holds(manager: Any, snap: Optional[MemorySnapshot], idle: List[Tuple[Any, Optional[int]]]) -> bool:
    """The host floor's rule (owner, M3): the host itself is under the available floor (other
    users' memory) and the idle sessions' counted memory cannot lift it, so no IPS session is
    closed for it. An unsized session counts nothing here: its memory is not known."""
    floor = int(getattr(getattr(manager, "memory", None), "min_available_bytes", 0))
    host = None if snap is None else snap.host_available_bytes
    return host is not None and host < floor and host + sum(m or 0 for _sid, m in idle) < floor


def relief_order(manager: Any, snap: Optional[MemorySnapshot]) -> List[Any]:
    """The sweep's relief at critical (L2; owner D1): the idle sessions with no lease in the
    plan's order, to close one at a time with a reading after each while the tier is critical;
    none when the host floor's rule holds."""
    with manager._lock:  # pylint: disable=protected-access
        idle = _idle_in_order(manager)
    return [] if _floor_holds(manager, snap, idle) else [sid for sid, _m in idle]


def _lifted(snap: MemorySnapshot, freed: int) -> MemorySnapshot:
    """The reading with ``freed`` bytes of IPS's own memory counted as freed: less used, and as
    much more available on the host."""
    host = snap.host_available_bytes
    return dataclasses.replace(snap, used_bytes=max(0, snap.used_bytes - freed),
                               host_available_bytes=None if host is None else host + freed)


def plan(manager: Any, field: Optional[str], snapshot: Optional[MemorySnapshot],
         extra_bytes: Optional[int] = None, adding: int = 1, may_close: bool = True) -> Plan:
    """The plan for ``adding`` new sessions of ``field`` on ``snapshot`` (see the module).
    ``extra_bytes``: the reserved work plus the field's estimate, computed once here unless the
    caller has it. ``adding=0`` and ``extra_bytes=0``: the sweep's relief (the plain rule).
    ``may_close=False``: the decision after a create's closes (no second round). ``snapshot``
    None (memory management off): the pool rule alone."""
    monitor = getattr(manager, "memory", None)
    on = bool(manager.memory_management_enabled)
    if extra_bytes is not None:
        extra = extra_bytes
    else:  # the budget is computed once, and only where it is enforced
        extra = manager.session_budget_bytes(field) if on else 0
    with manager._lock:  # pylint: disable=protected-access
        idle = _idle_in_order(manager) if may_close else []
        after = len(manager._lru) + int(getattr(manager, "creates_in_flight", 0)) + adding  # pylint: disable=protected-access
    excess = after - int(manager.pool_size)

    def room(snap: Optional[MemorySnapshot]) -> Optional[int]:
        of = getattr(monitor, "headroom_bytes", None)
        return of(snap, extra) if callable(of) and snap is not None else None

    def fits(snap: Optional[MemorySnapshot]) -> bool:
        return (not on) or snap is None or manager.admits_session(snap, field, extra)

    floor = int(getattr(monitor, "min_available_bytes", 0))
    if on and _floor_holds(manager, snapshot, idle):
        return Plan(False, (), room(snapshot), REFUSED_HOST_FLOOR)
    closes: List[Any] = []
    unsized = False
    counted = snapshot
    rest = list(idle)
    while rest and (not fits(counted) or len(closes) < excess):
        sid, mem = rest.pop(0)
        closes.append(sid)
        unsized = unsized or mem is None
        counted = None if counted is None else _lifted(counted, mem or 0)
    if len(closes) < excess:
        return Plan(False, (), room(snapshot), REFUSED_POOL)
    if not fits(counted):
        low = None if counted is None else counted.host_available_bytes
        reason = REFUSED_HOST_FLOOR if low is not None and low < floor else REFUSED_MEMORY
        if unsized and reason == REFUSED_MEMORY:  # what the unsized ones free is unknown (D1)
            return Plan(False, tuple(closes), room(counted), reason, unknown=True)
        return Plan(False, (), room(counted), reason)
    return Plan(True, tuple(closes), room(counted), None)


def close_planned(manager: Any, closes: Tuple[Any, ...], why: str, kind: str = "memory") -> Optional[str]:
    """Close the planned sessions one at a time, each still idle with no lease (one taken
    meanwhile is skipped). A close returns after its prover's exit (``docs/MEMORY.md`` §2.4). A
    close that failed to stop its prover stops here: its failure is returned and recorded
    (``relief_stopped``; M2). Synchronous: call it in a worker thread."""
    for sid in closes:
        with manager._lock:  # pylint: disable=protected-access
            sess = manager._lru.get(sid)  # pylint: disable=protected-access
            if sess is None or sess.in_use or sess.leased:
                continue
            manager.pop_ended_locked(sid, why)
        try:
            with logging_context(session_id=sid, field=getattr(sess, "field", None)):
                logger.warning("closing idle session for the admission plan (%s)", kind)
                sess.close()
                metrics.sessions_evicted.labels(kind).inc()
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("failed to close session sid=%s for the admission plan", sid)
        failed = getattr(sess, "close_failure", None)
        if failed:
            safety_net.record("relief_stopped", session_id=str(sid), reason=str(failed)[:300])
            return str(failed)
    return None


def refusal(manager: Any, where: str, refused: Plan, snap: Optional[MemorySnapshot]) -> Exception:
    """The error of a refused plan: 503 ``pool_full`` or 503 ``memory_pressure`` with the facts."""
    if refused.reason == REFUSED_POOL:
        metrics.pool_exhausted.labels("all_busy").inc()
        return PoolExhausted(
            f"Session pool is full ({manager.pool_size} sessions) and all sessions are actively "
            f"processing requests or leased; nothing was created. Whether a retry helps is "
            f"unknown: the caller decides (or raises ISABELLE_POOL_SIZE).")
    refused_memory: Exception = manager.create_refused(where, snap)
    return refused_memory


async def admit_create(manager: Any, where: str, field: str) -> None:
    """A create's admission, before any prover starts: plan on a fresh reading; refused, raise at
    once (nothing closed), unless the plan's closes hold sessions of unknown size (``unknown``,
    owner D1). Admitted with closes: close the planned sessions, read once, and decide with the
    same function, closing nothing more (no second round, no retry: the caller decides). An
    ``unknown`` plan: close its sessions one at a time, in the plan's order, with a reading and a
    decision after each, and stop as soon as the create is admitted, as the relief does (owner,
    2026-11-25, decision 3 (b)); a close that failed to stop its prover stops it (M2). Returns
    when admitted; the caller reserves with no await in between."""
    on = manager.memory_management_enabled
    snap = await asyncio.to_thread(manager.memory.read) if on else None
    first = plan(manager, field, snap)
    if not first.admit and not first.unknown:
        raise refusal(manager, where, first, snap)
    if not first.closes:
        return
    why = "the server closed it to make room for a new session: it was idle and unleased"
    if first.unknown:
        decided = first
        for sid in first.closes:
            failed = await asyncio.to_thread(close_planned, manager, (sid,), why)
            snap = await asyncio.to_thread(manager.memory.read) if on else None
            decided = plan(manager, field, snap, may_close=False)
            if decided.admit:
                return
            if failed is not None:
                break
        raise refusal(manager, where, decided, snap)
    await asyncio.to_thread(close_planned, manager, first.closes, why)
    snap = await asyncio.to_thread(manager.memory.read) if on else None
    decided = plan(manager, field, snap, may_close=False)
    if not decided.admit:
        raise refusal(manager, where, decided, snap)
