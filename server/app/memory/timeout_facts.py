"""The memory facts a timed-out answer carries (``docs/MEMORY.md``, "A timed-out answer").

Neither the server nor Isabelle records why a run was slow. An answer whose ``retry`` is
``larger_timeout`` keeps its words ("timed out", ``retry: larger_timeout``) and adds the facts the
server has, so the caller decides whether a larger timeout or less memory pressure comes first:

- ``memory_state``: the memory tier on a fresh reading taken when the call ended (``ok``,
  ``warning``, ``critical``; ``unknown`` when it cannot be read);
- ``heap_mb`` and ``probe_age_s``: the session's prover's latest ML heap from Isabelle's
  statistics stream and that reading's age (None where none was read, and for a big-step build,
  which has no session).

No word of the caller contract changes.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from server.app.core.logging import get_logger
from server.app.errors import Retry
from server.app.memory.memory_error import probe_facts
from server.app.memory.memory_host import MonitorHost

logger = get_logger(__name__)

FIELDS = ("memory_state", "heap_mb", "probe_age_s")


def tier_now(manager: MonitorHost) -> str:
    """The tier on a fresh reading, or ``unknown``. Blocks on file reads: a worker thread."""
    try:
        monitor = manager.memory
        return str(monitor.state_for(monitor.read()))
    except Exception:  # pylint: disable=broad-exception-caught
        logger.debug("memory reading for a timed-out answer failed", exc_info=True)
        return "unknown"


async def timeout_facts(manager: MonitorHost, session: Any, retry: Optional[str]) -> Dict[str, Any]:
    """The memory fields of an answer: filled when ``retry`` is ``larger_timeout``, else all
    None (the fields are on the answer's model either way)."""
    if retry != Retry.LARGER_TIMEOUT.value:
        return dict.fromkeys(FIELDS)
    tier = await asyncio.to_thread(tier_now, manager)
    probe = probe_facts(session) if session is not None else {}
    return {
        "memory_state": tier,
        "heap_mb": probe.get("heap_mb"),
        "probe_age_s": probe.get("probe_age_s"),
    }
