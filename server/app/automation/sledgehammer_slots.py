"""Sledgehammer slots: one bound for every solver run on the server (``docs/MEMORY.md``, "Solvers").

One counter for every sledgehammer run on the server: the interactive ``/sledgehammer`` and
``/sledgehammer_at`` calls and the steps of ``fill_sorries`` jobs. Its capacity is the fixed
``ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER``; it does not move with the memory tier. The one memory
rule for solvers is here: no new solver starts while a fresh reading says critical (with memory
management on). ``acquire(parkable=False)`` (the synchronous endpoints) raises ``MemoryPressure``
then (nothing ran), wherever it would wait: it reads on arrival, before it joins the queue, again
at the head with a free slot, and once more when its wait ends with no slot (at critical the
memory answer, not "slots busy"). ``acquire(parkable=True)`` (a fill step) waits and reads again
every ``PARK_POLL_S`` (it is *parked*). A running step is never interrupted. Waiters are served
in FIFO order; ``queue_position`` is a waiter's rank. The parked reason is a fact about the queue:
``critical`` while a step is parked because its reading said so. With memory management off no
reading runs: a wait for a slot is a queue, never a park.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from typing import Any, Dict, List, Optional, Protocol, Set, Tuple, runtime_checkable

from server.app.core.config import Memory, Server
from server.app.core.logging import get_logger
from server.app.errors import MemoryPressure

logger = get_logger(__name__)

PARKED_CRITICAL = "critical"  # the one reason a step parks: a fresh reading says critical


class SlotWaitExpired(Exception):
    """The wait for a slot (queued or parked) reached the caller's deadline; ``parked_reason`` is
    ``critical`` when it was parked at that moment, else None (queued)."""

    def __init__(self, parked_reason: Optional[str]) -> None:
        super().__init__(parked_reason or "queued")
        self.parked_reason = parked_reason


class _Facts(Protocol):  # pylint: disable=too-few-public-methods
    """The memory facts of a refusal's body (``memory.memory_policy.MemoryPolicy``)."""

    def memory_facts(self, snapshot: Any = None, include_sessions: bool = True,
                     field: Optional[str] = None) -> Dict[str, Any]: ...


@runtime_checkable
class SlotHost(Protocol):
    """What the slots read of the pool (``SessionManager``), at call time: the monitor (a fresh
    reading and its tier), the memory-management flag, and the memory policy's facts. Structural
    only: the memory package sits above this one."""

    @property
    def memory(self) -> Any: ...

    @property
    def memory_management_enabled(self) -> bool: ...

    @property
    def memory_policy(self) -> _Facts: ...


class SledgehammerSlots:
    """See the module docstring. ``manager`` is the pool (``SlotHost``)."""

    def __init__(self, manager: SlotHost, max_slots: Optional[int] = None) -> None:
        self._manager = manager
        self.max_slots = max(1, int(max_slots or Server.MAX_CONCURRENT_SLEDGEHAMMER))
        self.running = 0
        self._waiters: List[int] = []  # FIFO of waiter tokens
        self._tokens = itertools.count(1)
        self._cond: Optional[asyncio.Condition] = None  # bound lazily to the running loop
        self._parked: Set[int] = set()  # the waiters parked because their reading said critical

    # ------------------------------------------------------------- the memory rule
    def _managed(self) -> bool:
        return bool(self._manager.memory_management_enabled)

    def _critical_reading(self) -> Tuple[bool, Any]:
        """A fresh reading: (it says critical, the snapshot). An unreadable reading admits
        (``(False, None)``). Blocks on file reads: call it in a worker thread."""
        try:
            monitor = self._manager.memory
            snap = monitor.read()
            return str(monitor.state_for(snap)) == "critical", snap
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("sledgehammer slots: the memory reading failed")
            return False, None

    async def _read_critical(self) -> Tuple[bool, Any]:
        """``_critical_reading`` in a worker thread; no thread at all with memory management
        off."""
        if not self._managed():
            return False, None
        return await asyncio.to_thread(self._critical_reading)

    def parked_reason(self) -> Optional[str]:
        """``critical`` while a waiter is parked because its reading said so (memory management
        on), else None."""
        return PARKED_CRITICAL if self._parked and self._managed() else None

    def queue_position(self, token: int) -> int:
        """0-based rank of a waiter (0 = next to run); -1 when not waiting."""
        try:
            return self._waiters.index(token)
        except ValueError:
            return -1

    def waiters(self) -> int:
        """How many callers are waiting for a slot."""
        return len(self._waiters)

    # ------------------------------------------------------------- acquire
    def _condition(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    async def acquire(
        self, parkable: bool, on_wait: Any = None, deadline: Optional[float] = None
    ) -> int:
        """Take a slot. A fresh reading that says critical: ``parkable=False`` raises
        ``MemoryPressure`` (the interactive endpoints; nothing ran), ``parkable=True`` waits,
        reading again every ``PARK_POLL_S``. ``on_wait(position, reason)`` is called on every
        re-check so a job can publish its queue position / parked state. ``deadline``
        (``time.time()``-based): a wait, queued or parked, that reaches it raises
        ``SlotWaitExpired``, so a job's ``max_total_s`` bounds its wall time including parking.
        Returns the waiter token (for diagnostics)."""
        if not parkable:  # refused at once wherever it would wait: it would not run at critical
            critical, snap = await self._read_critical()  # before the queue's lock (release())
            if critical:
                raise self._refusal(snap)
        cond = self._condition()
        token = next(self._tokens)
        async with cond:
            self._waiters.append(token)
            try:
                while True:
                    first = self._waiters[0] == token
                    if first and self.running < self.max_slots:
                        critical, snap = await self._read_critical()
                        if not critical:
                            self._waiters.remove(token)
                            self._parked.discard(token)
                            self.running += 1
                            return token
                        if not parkable:
                            self._waiters.remove(token)
                            cond.notify_all()
                            raise self._refusal(snap)
                        self._parked.add(token)
                    if deadline is not None and time.time() >= deadline:
                        critical, snap = (False, None) if parkable else await self._read_critical()
                        self._waiters.remove(token)
                        cond.notify_all()
                        if critical:  # the wait ended at critical: the memory answer
                            raise self._refusal(snap)
                        raise SlotWaitExpired(self._reason(token))
                    if on_wait is not None:
                        try:
                            on_wait(self.queue_position(token), self._reason(token))
                        except Exception:  # pylint: disable=broad-exception-caught
                            pass
                    wait_s = float(Memory.FILL_PARK_POLL_S)
                    if deadline is not None:
                        wait_s = max(0.05, min(wait_s, deadline - time.time()))
                    try:
                        await asyncio.wait_for(cond.wait(), timeout=wait_s)
                    except asyncio.TimeoutError:
                        pass  # read again
            except BaseException:
                if token in self._waiters:
                    self._waiters.remove(token)
                self._parked.discard(token)
                cond.notify_all()
                raise

    def _reason(self, token: int) -> Optional[str]:
        """The parked reason of one waiter: ``critical`` while its own reading parked it."""
        return PARKED_CRITICAL if token in self._parked else None

    async def release(self) -> None:
        """Give a slot back and wake the waiters."""
        cond = self._condition()
        async with cond:
            self.running = max(0, self.running - 1)
            cond.notify_all()

    def _refusal(self, snap: Any = None) -> MemoryPressure:
        """The 503 with the facts of the reading that refused (``snap``)."""
        facts: Dict[str, Any] = {}
        try:
            facts = self._manager.memory_policy.memory_facts(snap)
        except Exception:  # pylint: disable=broad-exception-caught
            facts = {"state": "critical"}
        return MemoryPressure(
            "cannot start sledgehammer: memory is critical; nothing ran. Whether a retry helps is "
            "unknown: the caller decides from these facts (releasing idle sessions frees memory; "
            "fill_sorries waits for memory)",
            facts=facts,
        )

    def snapshot(self) -> Dict[str, Any]:
        """Facts for /memory and the job status."""
        return {
            "sledgehammer_slots": self.max_slots,
            "sledgehammer_running": self.running,
            "sledgehammer_waiting": len(self._waiters),
            "sledgehammer_parked_reason": self.parked_reason(),
            "sampled_at": time.time(),
        }
