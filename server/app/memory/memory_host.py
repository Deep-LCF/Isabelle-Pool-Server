"""The hosts the memory components read, as typed interfaces (``SessionManager`` implements
each one; a test fake implements the one its component reads, in full).

A component keeps a reference to its host and reads the host's members at call time, never a
cached copy, so a host attribute replaced after construction reaches every reader. The pool's
own operations (``pool_snapshot``, ``idle_and_excess``, ``pool_excess``, ``take_if_idle``) each
hold the pool's lock as one section; nothing here reads the pool's registry directly."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, List, Optional, Protocol, Tuple, runtime_checkable

if TYPE_CHECKING:
    from server.app.automation.sledgehammer_slots import SledgehammerSlots
    from server.app.errors import SessionNotFound
    from server.app.memory.atp_attribution import AtpAttribution
    from server.app.memory.memory_monitor import MemoryMonitor
    from server.app.memory.memory_policy import MemoryPolicy


@runtime_checkable
class AtpHost(Protocol):
    """What the ATP attribution (``atp_attribution.AtpAttribution``) reads of the pool: its
    gateway (the solvers are the gateway JVM's descendants), the sledgehammer slots (how many
    steps share a sample) and the known provers' pids (left out of the walk)."""

    @property
    def gateway(self) -> Any: ...

    @property
    def slots(self) -> "SledgehammerSlots": ...

    def prover_pids(self) -> List[int]: ...


@runtime_checkable
class MonitorHost(Protocol):
    """The pool's memory monitor (``memory_monitor.MemoryMonitor``): what a fresh reading, the
    tier and the cgroup's OOM-kill count are read from."""

    @property
    def memory(self) -> "MemoryMonitor": ...


@runtime_checkable
class RankHost(Protocol):
    """What the sweep's OOM ranking (``oom_ranking.rank_pool``) reads of the pool: its gateway
    (the gateway's other provers and solvers) and its sessions."""

    @property
    def gateway(self) -> Any: ...

    def pool_snapshot(self) -> List[Tuple[Any, Any]]:
        """``(session id, session)`` of every session in the pool, read under its lock."""


@runtime_checkable
class HookHost(MonitorHost, Protocol):
    """What the request-path memory hooks (``memory_hooks``, ``memory_error``, ``timeout_facts``,
    ``prover_records``) read of the pool: the monitor, the memory facts, the gateway, the ATP
    attribution, and the pool's own ends of a session (``discard_dead``, ``missing``)."""

    @property
    def memory_policy(self) -> "MemoryPolicy": ...

    @property
    def gateway(self) -> Any: ...

    @property
    def atp(self) -> "AtpAttribution": ...

    def discard_dead(self, session_id: Any, reason: str = ..., idle_only: bool = ...) -> bool: ...

    def missing(self, sid: Any, lease_id: Optional[str] = None,
                ran: bool = False) -> "SessionNotFound": ...


@runtime_checkable
class MemoryHost(MonitorHost, RankHost, Protocol):
    """What the memory policy (``memory_policy.MemoryPolicy``) and the admission and relief
    (``memory_plan``) read of the pool: its configuration (the monitor, the flag, the pool's
    size), the creations in flight, the build counters, and the pool's own operations."""

    @property
    def memory_management_enabled(self) -> bool: ...

    @property
    def pool_size(self) -> int: ...

    @property
    def creates_in_flight(self) -> int: ...

    @property
    def build_verifier(self) -> Any: ...

    @property
    def heap_pool(self) -> Any: ...

    @property
    def memory_policy(self) -> "MemoryPolicy": ...

    def idle_and_excess(self, size: Callable[[Any], int],
                        adding: int = 1) -> Tuple[List[Tuple[Any, int]], int]:
        """Under one hold of the pool's lock: every idle session with no lease, as ``(id,
        size(session))`` in the pool's order, and how many sessions the pool is over its size
        with ``adding`` more."""

    def pool_excess(self, adding: int = 1) -> int:
        """How many sessions the pool is over its size with ``adding`` more (under its lock)."""

    def take_if_idle(self, sid: Any, why: str) -> Any:
        """Under the pool's lock: take ``sid`` out of the pool, its end recorded with ``why``,
        when it is still idle with no lease; else None (it is left as it is)."""

    def discard_dead(self, session_id: Any, reason: str = ..., idle_only: bool = ...) -> bool: ...
