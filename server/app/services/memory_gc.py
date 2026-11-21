"""L1 of the memory safety net: a full garbage collection in sessions with no operation (round 2
fixes F1; ``EVAL_D8b.md`` §3, L1; owner, 2026-11-21: "Garbage collection can do").

A prover keeps the heap its last work grew until a GC (the reviewer's M2: a HOL fill job peaked
at a 1.48 GB heap and kept it). The sweep (``SessionManagerHelpers.cleanup_once``) asks each
session's prover for a full GC by Isabelle's PIDE protocol command ``ML_Heap.full_gc``, the one
jEdit's memory monitor sends (``src/Pure/PIDE/protocol.ML``; the backend's ``full_gc``). It edits
no document, in either mode. Which sessions:

- at the ``ok`` tier, a session with no operation for ``IDLE_S`` (60 s), once per idle period
  (no GC since its last activity);
- at ``warning`` and above, every session with no operation, once per idle period, the largest
  heap first.

Leased sessions are included (owner). The GC runs as the session's operation (``run_op``, a short
lock wait: a busy session is skipped this sweep), so it never overlaps a step, and a call that
arrives meanwhile waits for it (about 1 s per GB of heap). The heap before and after (Poly/ML's
``size_heap`` from the memory probe) gives ``freed_mb``; each session keeps ``last_gc_at`` and
``gc_freed_mb``, and the action goes to the safety net's facts (``safety_net.record("gc", …)``).
Universal: only IPS's own sessions, PIDE and Poly/ML.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from server.app.core.logging import get_logger
from server.app.services import safety_net

logger = get_logger(__name__)

IDLE_S = 60.0  # a session with no operation this long gets its GC at the ok tier
LOCK_WAIT_S = 1.0  # the sweep never waits long for a session: a busy one waits for the next sweep
SETTLE_S_PER_GB = 1.0  # the GC's time, measured about 1 s per GB of heap (EVAL_D8b §2)
SETTLE_MIN_S, SETTLE_MAX_S = 1.0, 10.0


def _heap_mb(session: Any) -> Optional[float]:
    v = getattr(session, "heap_mb", None)
    return float(v) if isinstance(v, (int, float)) else None


def candidates(sessions: List[Any], tier: str, now: Optional[float] = None) -> List[Any]:
    """The sessions due a GC now, in order (largest heap first at warning and above)."""
    now = time.time() if now is None else now
    pressed = tier in ("warning", "critical")
    due = []
    for s in sessions:
        if getattr(s, "in_use", False) or str(getattr(s, "status", "active")).lower().endswith("closed"):
            continue
        last_gc = vars(s).get("last_gc_at") if hasattr(s, "__dict__") else None
        activity = float(getattr(s, "last_activity", 0.0) or 0.0)
        if last_gc is not None and last_gc >= activity:
            continue  # this idle period had its GC
        if pressed or now - activity >= IDLE_S:
            due.append(s)
    if pressed:
        due.sort(key=lambda s: _heap_mb(s) or 0.0, reverse=True)
    return due


def _gc_and_measure(session: Any) -> Dict[str, Any]:
    """In the session's operation: probe the heap, send the GC, wait for it, probe again."""
    t0 = time.time()
    probe = getattr(session, "maybe_probe_mem", None)
    if callable(probe):
        probe(min_interval=0.0)
    before = _heap_mb(session)
    session._call_backend(lambda: session.backend.raw.full_gc(), timeout=10.0)  # pylint: disable=protected-access
    settle = min(SETTLE_MAX_S, max(SETTLE_MIN_S, SETTLE_S_PER_GB * (before or 0.0) / 1024.0))
    time.sleep(settle)
    if callable(probe):
        probe(min_interval=0.0)
    after = _heap_mb(session)
    freed = round(before - after, 1) if before is not None and after is not None else None
    return {"heap_before_mb": before, "heap_after_mb": after, "freed_mb": freed,
            "took_s": round(time.time() - t0, 2)}


async def gc_session(session: Any) -> Optional[Dict[str, Any]]:
    """One session's GC as its operation; None when the session was busy (skipped)."""
    from server.app.services import session_ops  # noqa: PLC0415  (cycle)
    session_ops.no_request()  # the server's own operation, under no request's lease
    try:
        facts = await session_ops.run_op(session, lambda: _gc_and_measure(session), LOCK_WAIT_S)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.info("idle GC skipped session_id=%s: %s", getattr(session, "session_id", "?"), exc)
        return None
    vars(session)["last_gc_at"] = time.time()
    vars(session)["gc_freed_mb"] = facts["freed_mb"]
    safety_net.record("gc", session_id=str(getattr(session, "session_id", "")), **facts)
    logger.info("idle GC session_id=%s freed_mb=%s took_s=%s", getattr(session, "session_id", "?"),
                facts["freed_mb"], facts["took_s"])
    return facts


async def sweep(manager: Any) -> int:
    """The sweep's L1 pass; returns how many sessions had a GC."""
    from server.app.services.memory_suspension import sessions_of  # noqa: PLC0415
    tier = str(getattr(getattr(manager, "memory", None), "last_state", "ok") or "ok")
    done = 0
    for session in candidates(sessions_of(manager), tier):
        if await gc_session(session) is not None:
            done += 1
    return done
