"""Fakes of the hosts the server's components read (the host Protocols of ``server/app`` and
``mcp_servers``): each implements its Protocols in full, so a component under test meets the
members the pool or the LSP pool gives it, never a stand-in that lacks one.

- ``FakePool``: the pool (``SessionManager``) as every pool component reads it: ``ReaperHost``,
  ``AtpHost``, ``MonitorHost``, ``RankHost``, ``HookHost``, ``MemoryHost``, ``SlotHost`` and
  ``FillHost``. Its components are the real ones over it (``SledgehammerSlots``,
  ``AtpAttribution``, ``MemoryPolicy``), as in the pool; a test replaces any member with a keyword
  argument. By default the pool holds nothing: no gateway, no session, no creation in flight,
  memory management on, an ``ok`` reading.
- ``FakeBackendFactory``: the gateway's life as the reaper reads it (``BackendFactory``).
- ``FakeMonitor``: the memory monitor with a fixed reading (the real tier rules over it).
- ``FakeScratchHost``: what the LSP's scratch pool reads of the LSP pool (``ScratchHost``).

``tests/repo/test_host_protocols.py`` checks each fake against its Protocols: every member, and
every method's parameters, so a member a Protocol gains fails it until the fake has it."""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from server.app.automation.sledgehammer_slots import SledgehammerSlots
from server.app.errors import SessionNotFound
from server.app.memory.atp_attribution import AtpAttribution
from server.app.memory.memory_monitor import MemoryMonitor, MemorySnapshot
from server.app.memory.memory_policy import MemoryPolicy

GIB = 1024 ** 3


class FakeMonitor(MemoryMonitor):
    """The memory monitor with a fixed reading: ``used`` of ``limit`` bytes (the tier follows
    the real thresholds) and the cgroup's OOM-kill count ``oom_kills`` (None: not readable)."""

    def __init__(self, used: int = 1 * GIB, limit: int = 14 * GIB,
                 oom_kills: Optional[int] = 0) -> None:
        super().__init__()
        self.used, self.limit, self.kills = used, limit, oom_kills

    def read(self) -> MemorySnapshot:
        snap = MemorySnapshot(used_bytes=self.used, limit_bytes=self.limit, source="fake")
        self.last_snapshot, self.last_state = snap, self.state_for(snap)
        return snap

    def oom_kills(self) -> Optional[int]:
        return self.kills


class FakeBackendFactory:
    """The gateway's life as the reaper reads it: each create returns ``backend`` (a fresh
    ``object()`` by default) and is recorded in ``created`` as ``(field, tag)``."""

    def __init__(self, backend: Any = None) -> None:
        self.backend = backend
        self.created: List[Tuple[str, str]] = []

    def create_raw_backend(self, loaded_theories: Any, session_dirs: Any, field: str,
                           tag: str) -> Any:
        self.created.append((field, tag))
        return self.backend if self.backend is not None else object()


class FakePool:  # pylint: disable=too-many-instance-attributes
    """The pool as its components read it (see the module docstring). ``sessions`` holds the
    pool's sessions by id, in the pool's order; ``free`` the sessions ``acquire_session`` hands
    out, in turn. Every keyword argument replaces the member of that name."""

    def __init__(self, **members: Any) -> None:
        self._lock = threading.RLock()
        self.sessions: "OrderedDict[Any, Any]" = OrderedDict()
        self.free: List[Any] = []
        self.ended: Dict[Any, str] = {}
        self.released: List[Tuple[Any, str]] = []
        self.tags: Set[str] = set()
        self.gateway: Any = None
        self.gateway_life: Any = FakeBackendFactory()
        self.memory: Any = FakeMonitor()
        self.memory_management_enabled: bool = True
        self.pool_size: int = 3
        self.creates_in_flight: int = 0
        self.build_verifier: Any = None
        self.heap_pool: Any = None
        self.slots: Any = SledgehammerSlots(self, members.pop("max_slots", 2))
        self.atp: Any = AtpAttribution(self)
        self.memory_policy: Any = MemoryPolicy(self)
        for name, value in members.items():
            if not hasattr(self, name):
                raise TypeError(f"FakePool has no member {name!r}")
            setattr(self, name, value)

    # ReaperHost
    def end_backend_create(self, tag: str) -> None:
        with self._lock:
            self.tags.discard(tag)

    def creating(self, tag: str) -> bool:
        with self._lock:
            return tag in self.tags

    def live_tags(self) -> List[str]:
        with self._lock:
            return [str(sid) for sid in self.sessions] + list(self.tags)

    # AtpHost
    def prover_pids(self) -> List[int]:
        with self._lock:
            return [pid for s in self.sessions.values() if (pid := s.prover.ml_pid)]

    # RankHost, MemoryHost
    def pool_snapshot(self) -> List[Tuple[Any, Any]]:
        with self._lock:
            return list(self.sessions.items())

    def idle_and_excess(self, size: Callable[[Any], int],
                        adding: int = 1) -> Tuple[List[Tuple[Any, int]], int]:
        with self._lock:
            idle = [(sid, size(s)) for sid, s in self.sessions.items()
                    if not s.in_use and not s.leased]
            return idle, self.pool_excess(adding)

    def pool_excess(self, adding: int = 1) -> int:
        with self._lock:
            return len(self.sessions) + int(self.creates_in_flight) + adding - int(self.pool_size)

    def take_if_idle(self, sid: Any, why: str) -> Any:
        with self._lock:
            sess = self.sessions.get(sid)
            if sess is None or sess.in_use or sess.leased:
                return None
            self.ended[sid] = why
            return self.sessions.pop(sid)

    # HookHost, MemoryHost
    def discard_dead(self, session_id: Any, reason: str = "prover_died",
                     idle_only: bool = False) -> bool:
        with self._lock:
            sess = self.sessions.get(session_id)
            if sess is None or (idle_only and sess.in_use):
                return False
            self.ended[session_id] = reason
            del self.sessions[session_id]
            return True

    def missing(self, sid: Any, lease_id: Optional[str] = None,
                ran: bool = False) -> SessionNotFound:
        why = self.ended.get(sid)
        return SessionNotFound(f"no session {sid}" + (f": {why}" if why else ""))

    # FillHost
    async def acquire_session(self, theories: Optional[List[str]] = None,
                              field: Optional[str] = None, reuse_dirty: bool = True,
                              task_group: Optional[str] = None,
                              session_dirs: Optional[List[str]] = None,
                              dependency_extra: Optional[str] = None) -> Tuple[Any, bool, str]:
        if not self.free:
            raise RuntimeError("the fake pool has no session to hand out")
        sess = self.free.pop(0)
        lease = f"lease-{len(self.released) + len(self.sessions) + 1}"
        with self._lock:
            self.sessions[sess.session_id] = sess
        return sess, True, lease

    def release_session(self, session_id: Any, lease_id: str) -> bool:
        self.released.append((session_id, lease_id))
        return session_id in self.sessions


class FakeScratchHost:
    """What the LSP's scratch pool reads of the LSP pool: its registry and its gym client."""

    def __init__(self, registry: Any = None, client: Any = None) -> None:
        if registry is None:
            from mcp_servers.common.registry import SessionRegistry  # noqa: PLC0415

            registry = SessionRegistry()
        self.registry = registry
        self._client = client

    async def client(self) -> Any:
        return self._client
