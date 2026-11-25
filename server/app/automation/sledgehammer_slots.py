"""Sledgehammer slots: one bound for every solver run on the server (``docs/MEMORY.md``, "Solvers").

One counter for every sledgehammer run on the server: the interactive ``/sledgehammer`` and
``/sledgehammer_at`` calls and the steps of ``fill_sorries`` jobs. Its capacity is the fixed
``ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER``; it does not move with the memory tier. The one memory
rule for solvers is here: no new solver starts while a fresh reading says critical (with memory
management on). ``acquire(parkable=False)`` (the synchronous endpoints) raises ``MemoryPressure``
then (nothing ran); ``acquire(parkable=True)`` (a fill step) waits and reads again every
``PARK_POLL_S`` (it is *parked*). A running step is never interrupted. Waiters are served in FIFO
order; ``queue_position`` is a waiter's rank. With memory management off a wait for a slot is a
queue, never a park.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from typing import Any, Dict, List, Optional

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


class SledgehammerSlots:
    """See the module docstring. ``manager`` provides ``memory`` (the monitor, read fresh here),
    ``memory_management_enabled`` and ``memory_facts`` (for the refusal body)."""

    def __init__(self, manager: Any, max_slots: Optional[int] = None) -> None:
        self._manager = manager
        self.max_slots = max(1, int(max_slots or Server.MAX_CONCURRENT_SLEDGEHAMMER))
        self.running = 0
        self._waiters: List[int] = []  # FIFO of waiter tokens
        self._tokens = itertools.count(1)
        self._cond: Optional[asyncio.Condition] = None  # bound lazily to the running loop
        self._critical = False  # the last reading's verdict (the facts and parked_reason)

    # ------------------------------------------------------------- the memory rule
    def _critical_now(self) -> bool:
        """A fresh reading says critical (memory management on). Blocks on file reads: call it in
        a worker thread."""
        if not getattr(self._manager, "memory_management_enabled", True):
            return False
        monitor = getattr(self._manager, "memory", None)
        try:
            snap = monitor.read()
            critical = str(monitor.state_for(snap)) == "critical"
        except Exception:  # pylint: disable=broad-exception-caught  # an unreadable reading admits
            logger.exception("sledgehammer slots: the memory reading failed")
            critical = False
        self._critical = critical
        return critical

    def parked_reason(self) -> Optional[str]:
        """``critical`` while the last reading said so (memory management on), else None."""
        if not getattr(self._manager, "memory_management_enabled", True):
            return None
        return PARKED_CRITICAL if self._critical else None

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
        cond = self._condition()
        token = next(self._tokens)
        async with cond:
            self._waiters.append(token)
            try:
                while True:
                    first = self._waiters[0] == token
                    if first and self.running < self.max_slots:
                        if not await asyncio.to_thread(self._critical_now):
                            self._waiters.remove(token)
                            self.running += 1
                            return token
                        if not parkable:
                            self._waiters.remove(token)
                            cond.notify_all()
                            raise self._refusal()
                    if deadline is not None and time.time() >= deadline:
                        self._waiters.remove(token)
                        cond.notify_all()
                        raise SlotWaitExpired(self.parked_reason() if first else None)
                    if on_wait is not None:
                        try:
                            on_wait(self.queue_position(token),
                                    self.parked_reason() if first else None)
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
                cond.notify_all()
                raise

    async def release(self) -> None:
        """Give a slot back and wake the waiters."""
        cond = self._condition()
        async with cond:
            self.running = max(0, self.running - 1)
            cond.notify_all()

    def _refusal(self) -> MemoryPressure:
        facts: Dict[str, Any] = {}
        try:
            facts = self._manager.memory_facts()  # a fresh reading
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
