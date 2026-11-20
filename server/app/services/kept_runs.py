"""The bound on runs kept by an incremental document load (SRV-23; decision B-23, C2 and C4).

A `PUT …/document` that syncs incrementally keeps a command that times out (Bug 15's named
exception: a replace has no single insert to discard). Such a run went on with no bound and
showed nowhere. Now the session records when it started (``background_since``, cleared by the
next settled report), the sweep resets the document of a session whose kept run is older
than ``Timeouts.KEEP_MAX_S`` and that has no call in flight, and the next load says why it
starts fresh. A reset is the stop primitive; it also applies to leased sessions (the session
itself stays), an exception to "leased sessions are never evicted" (owner, O14).
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from server.app.core.config import Timeouts
from server.app.core.logging import get_logger
from server.app.services import clean_start
from server.app.services.backend_waits import reset_wait_s

#: How long the sweep lets a kept run finish before it counts as still running (SRV-29).
SETTLED_CHECK_MS = 2000

logger = get_logger(__name__)


def note_load(session: Any, sync_used: bool, report: Dict[str, Any]) -> None:
    """After a document load: a timed-out SYNC keeps its run; anything settled clears it."""
    kept = sync_used and bool(report.get("timed_out"))
    if kept and session.background_since is None:
        session.background_since = time.time()
        logger.warning("kept run started session_id=%s (bound %.0f s)", session.session_id,
                       Timeouts.KEEP_MAX_S)
    elif not kept and session.background_since is not None:
        logger.info("kept run cleared by a settled load session_id=%s", session.session_id)
        session.background_since = None


def overdue(session: Any, now: Optional[float] = None) -> bool:
    """A kept run older than the bound, on a session with no call in flight."""
    since = getattr(session, "background_since", None)
    if since is None or session.in_use:
        return False
    return bool((now if now is not None else time.time()) - since >= Timeouts.KEEP_MAX_S)


def stop_kept_run(session: Any, why: Optional[str] = None) -> bool:
    """Reset the session's document (the stop primitive); the next load starts fresh. ``why``
    replaces the reset's reason (a memory error's suspension, round 2 decision 1).

    The caller holds the session's operation lock (``session_ops.run_op``, SRV-26), so no
    request runs beside the reset and the session shows busy meanwhile. False when there
    was nothing to stop: no kept run, or one that has since finished by itself (SRV-29: the
    marker is cleared only by a later load, and an unchanged file is never reloaded, so
    the sweep asks the node first and clears the marker instead of resetting).
    """
    since = session.background_since
    if since is None:
        return False
    settled = session._call_backend(  # pylint: disable=protected-access
        lambda: bool(session.backend.raw.node_settled(SETTLED_CHECK_MS)),
        timeout=SETTLED_CHECK_MS / 1000 + Timeouts.BACKEND_GRACE_S)
    if settled:
        session.background_since = None
        logger.info("kept run finished by itself session_id=%s; nothing reset", session.session_id)
        return False
    session._call_backend(lambda: session.backend.raw.reset(), timeout=reset_wait_s())  # pylint: disable=protected-access
    session._reset_bookkeeping()  # pylint: disable=protected-access
    clean_start.settled(session)  # a new lease's owed reset (A3)
    session.background_since = None
    session.fresh_reason = why or (  # the reason only: each answer words its own end (CR-2)
        f"the previous document's kept run outlived ISABELLE_KEEP_MAX_S "
        f"({Timeouts.KEEP_MAX_S:.0f} s), so the server reset the document")
    logger.warning("kept run stopped by a reset session_id=%s after %.0f s",
                   session.session_id, time.time() - since)
    return True
