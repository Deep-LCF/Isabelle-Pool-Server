"""The reaper's re-check (fifth fix round C1, FILLEND6-2, owner Q8-1 (a)).

The sweep judges a session idle, then cancels its fill job and closes it later, in a worker thread.
Meanwhile its holder may release it and another client acquire it. So, under the pool's lock, before
the cancel and again in the close, the reaper acts only if the session still holds the lease it
judged idle, or is still unleased and idle; otherwise it skips the session this sweep. The close's
record is then bound to the judged lease only."""
from __future__ import annotations

from typing import Any, Optional


def judged(session: Any, lease: Optional[str], bound: float) -> bool:
    """True while ``session`` is as the reaper judged it: holding ``lease``, or unleased (``lease``
    None) and idle for over ``bound`` seconds. A leased session is judged by its lease alone."""
    if lease is not None:
        return bool(session.leased) and session.lease_id == lease
    return not session.leased and session.is_idle(bound)


def still_judged(manager: Any, sid: Any, lease: Optional[str], bound: float) -> bool:
    """The re-check before the cancel, under the pool's lock."""
    with manager._lock:  # pylint: disable=protected-access
        session = manager._lru.get(sid)  # pylint: disable=protected-access
        return session is not None and judged(session, lease, bound)
