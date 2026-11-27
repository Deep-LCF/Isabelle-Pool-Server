"""The hosts the memory components read, as typed interfaces (``SessionManager`` implements
each one; a test fake implements the one its component reads, in full).

A component keeps a reference to its host and reads the host's members at call time, never a
cached copy, so a host attribute replaced after construction reaches every reader."""

from __future__ import annotations

from typing import Any, List, Protocol, runtime_checkable

from server.app.automation.sledgehammer_slots import SledgehammerSlots


@runtime_checkable
class AtpHost(Protocol):
    """What the ATP attribution (``atp_attribution.AtpAttribution``) reads of the pool: its
    gateway (the solvers are the gateway JVM's descendants), the sledgehammer slots (how many
    steps share a sample) and the known provers' pids (left out of the walk)."""

    @property
    def gateway(self) -> Any: ...

    @property
    def slots(self) -> SledgehammerSlots: ...

    def prover_pids(self) -> List[int]: ...
