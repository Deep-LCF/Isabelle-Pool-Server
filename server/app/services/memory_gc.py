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

Leased sessions are included (owner), but not a session that owes a new lease's reset
(``clean_start.owed``): the GC's operation would run that reset first, and the GC edits no
document (second fix round F3, NET3-1). The GC runs as the session's operation (``start_op``, a
short lock wait: a busy session is skipped this sweep), so it never overlaps a step, and a call
that arrives meanwhile waits for it on the session's lock. A release or a close waits for it too
(``held_off``, bounded by the GC's own bound ``gc_bound_s``; second fix round F1, NET3-2), and no
GC starts while one waits. The GC settles by the next memory probe: Isabelle2026 runs a protocol
command in the prover's protocol loop, one command at a time (``isabelle_process.ML`` 144-165;
``protocol.ML`` 166-168: ``ML_Heap.full_gc`` = ``PolyML.fullGC``), so the probe's overlay is read
after the GC has ended. The heap before and after (Poly/ML's ``size_heap`` from the memory probe;
in Isabelle2026 a full GC shrinks it) gives ``freed_mb``; each session keeps ``last_gc_at`` and
``gc_freed_mb``, and the action goes to the safety net's facts (``safety_net.record("gc", …)``).
Universal: only IPS's own sessions, PIDE and Poly/ML.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, AsyncIterator, Dict, List, Optional

from server.app.core.config import Repl, Timeouts
from server.app.core.logging import get_logger
from server.app.errors import SessionBusyError
from server.app.services import safety_net

logger = get_logger(__name__)

IDLE_S = 60.0  # a session with no operation this long gets its GC at the ok tier
LOCK_WAIT_S = 1.0  # the sweep never waits long for a session: a busy one waits for the next sweep
CALL_S = 10.0  # the protocol command's send (it returns at once; the GC runs in the prover)


def gc_bound_s() -> float:
    """The GC's own bound: the command and two memory probes, each with its Python grace."""
    return CALL_S + 2 * (Repl.MEM_TIMEOUT_S + Timeouts.BACKEND_GRACE_S)


def _heap_mb(session: Any) -> Optional[float]:
    v = getattr(session, "heap_mb", None)
    return float(v) if isinstance(v, (int, float)) else None


def _owes_reset(session: Any) -> bool:
    """A new lease's reset is owed: the GC's operation would run it first (``clean_start``)."""
    from server.app.services import clean_start  # noqa: PLC0415  (cycle)
    return hasattr(session, "__dict__") and clean_start.owed(session)


def candidates(sessions: List[Any], tier: str, now: Optional[float] = None) -> List[Any]:
    """The sessions due a GC now, in order (largest heap first at warning and above)."""
    now = time.time() if now is None else now
    pressed = tier in ("warning", "critical")
    due = []
    for s in sessions:
        if getattr(s, "in_use", False) or str(getattr(s, "status", "active")).lower().endswith("closed"):
            continue
        if _owes_reset(s):
            continue  # its holder's first call resets it; the GC edits no document (NET3-1)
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
    """In the session's operation: probe the heap, send the GC, probe again. The second probe's
    overlay is read after the GC (the protocol loop's order), so it is the settle (NET3-2)."""
    t0 = time.time()
    probe = getattr(session, "maybe_probe_mem", None)
    if callable(probe):
        probe(min_interval=0.0)
    before = _heap_mb(session)
    session._call_backend(lambda: session.backend.raw.full_gc(), timeout=CALL_S)  # pylint: disable=protected-access
    if callable(probe):
        probe(min_interval=0.0)
    after = _heap_mb(session)
    freed = round(before - after, 1) if before is not None and after is not None else None
    return {"heap_before_mb": before, "heap_after_mb": after, "freed_mb": freed,
            "took_s": round(time.time() - t0, 2)}


def _own(session: Any) -> Dict[str, Any]:
    return vars(session) if hasattr(session, "__dict__") else {}


@contextlib.asynccontextmanager
async def held_off(session: Any) -> AsyncIterator[None]:
    """A release or a close of ``session``: wait for the server's own GC on it, at most the GC's
    own bound, instead of answering 409 (NET3-2); no GC starts on it meanwhile."""
    from server.app.services import session_ops  # noqa: PLC0415  (cycle)
    own = _own(session)
    own["gc_held_off"] = int(own.get("gc_held_off", 0)) + 1
    try:
        if own.get("gc_running"):
            await session_ops.wait_free(session, gc_bound_s())
        yield
    finally:
        own["gc_held_off"] = int(own.get("gc_held_off", 1)) - 1
        if own["gc_held_off"] <= 0:
            own.pop("gc_held_off", None)


async def gc_session(session: Any) -> Optional[Dict[str, Any]]:
    """One session's GC as its operation; None when the session was busy or a release or close
    waits for it (skipped)."""
    from server.app.services import session_ops  # noqa: PLC0415  (cycle)
    session_ops.no_request()  # the server's own operation, under no request's lease
    own = _own(session)

    def mark() -> None:  # under the session's lock, before the thread starts
        if own.get("gc_held_off"):
            raise SessionBusyError("a release or close of this session waits")
        if _owes_reset(session):  # acquired since the candidates were read (second fix round F3)
            raise SessionBusyError("a new lease's reset is owed; the GC edits no document")
        own["gc_running"] = True

    try:
        fut = await session_ops.start_op(session, lambda: _gc_and_measure(session), LOCK_WAIT_S,
                                         check=mark)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        own.pop("gc_running", None)
        logger.info("idle GC skipped session_id=%s: %s", getattr(session, "session_id", "?"), exc)
        return None
    fut.add_done_callback(lambda _f: own.pop("gc_running", None))  # after the lock's release
    try:
        facts = await asyncio.shield(fut)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.info("idle GC failed session_id=%s: %s", getattr(session, "session_id", "?"), exc)
        return None
    vars(session)["last_gc_at"] = time.time()
    vars(session)["gc_freed_mb"] = facts["freed_mb"]
    safety_net.record("gc", session_id=str(getattr(session, "session_id", "")), **facts)
    logger.info("idle GC session_id=%s freed_mb=%s took_s=%s", getattr(session, "session_id", "?"),
                facts["freed_mb"], facts["took_s"])
    return facts


PASS_SHARE = 0.5  # the GC pass may use this share of the sweep interval (NET3-3)


def pass_budget_s(interval_s: float) -> float:
    """The GC pass's time bound in one sweep: no GC starts after it, so the sweep keeps its
    interval (10 s at warning). The sessions left are first in the next sweep's order."""
    return PASS_SHARE * float(interval_s)


async def sweep(manager: Any, budget_s: Optional[float] = None) -> int:
    """The sweep's L1 pass, before the relief's evictions (third fix round B2) and only with a live
    gateway; returns how many sessions had a GC. No GC starts once ``budget_s`` is spent; one GC
    already running goes on to its own bound (``gc_bound_s``), and the relief waits for the pass at
    most ``budget_s`` (fourth fix round B3, MEM5-2), skipping that GC's session, which is in use."""
    from server.app.services.memory_suspension import sessions_of  # noqa: PLC0415
    tier = str(getattr(getattr(manager, "memory", None), "last_state", "ok") or "ok")
    t0, done = time.time(), 0
    for session in candidates(sessions_of(manager), tier):
        if budget_s is not None and time.time() - t0 >= budget_s:
            break
        if await gc_session(session) is not None:
            done += 1
    return done


async def stop_passes(manager: Any) -> None:
    """At shutdown: cancel and await the sweep's GC passes, so no GC starts on a session being
    closed (fifth fix round B2, MEM6-2); a GC already in its thread ends on its own."""
    passes = list(getattr(manager, "_gc_passes", None) or [])
    for task in passes:
        task.cancel()
    for task in passes:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("error awaiting a cancelled GC pass")
    manager._gc_passes = []  # pylint: disable=protected-access
