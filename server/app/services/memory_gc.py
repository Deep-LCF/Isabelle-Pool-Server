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
import functools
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


def settle_bound_s() -> float:
    """How long a GC's operation waits for the prover's GC to end (two memory probes' worth)."""
    return 2 * (Repl.MEM_TIMEOUT_S + Timeouts.BACKEND_GRACE_S)


def gc_bound_s() -> float:
    """The GC's own bound: the command and the settle wait."""
    return CALL_S + settle_bound_s()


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


SETTLE_POLL_S = 0.1  # between two probes that answered at once with an error


def _settle(session: Any) -> bool:
    """Wait for the prover's GC to end: probe the heap until a fresh sample answers (the probe's
    overlay runs after the GC in the prover's protocol loop; a probe that hits its budget answers
    an error, ``mem_probe_error``), at most ``settle_bound_s``. A probe that answers without a
    heap and without an error has nothing to host it (no theory begun): the GC's end cannot be
    seen there, and the wait ends. Settled, the session's RSS is read again (M4)."""
    probe = getattr(session, "maybe_probe_mem", None)
    if not callable(probe):
        return True
    deadline = time.time() + settle_bound_s()
    while True:
        session.mem_probe_error = None
        if probe(min_interval=0.0) or getattr(session, "mem_probe_error", None) is None:
            _own(session).pop("gc_unsettled", None)
            _refresh_rss(session)
            return True
        if time.time() >= deadline:
            _own(session)["gc_unsettled"] = True  # its prover may still collect: no next GC yet
            return False
        time.sleep(SETTLE_POLL_S)


def _refresh_rss(session: Any) -> None:
    """The session's RSS after its GC (the plan counts it; M3, M4): one read of its prover's tree."""
    from server.app.services.memory_monitor import rss_tree  # noqa: PLC0415  (cycle)
    pid = getattr(session, "ml_pid", None)
    if isinstance(pid, int) and callable(getattr(session, "set_rss", None)):
        rss = rss_tree({pid}).get(pid)
        if rss:
            session.set_rss(rss)


def _gc_and_measure(session: Any) -> Dict[str, Any]:
    """In the session's operation: probe the heap, send the GC, and wait for the prover's GC to
    end (``_settle``): the operation ends with the GC, so GCs never overlap (M4; MEM7-2)."""
    t0 = time.time()
    probe = getattr(session, "maybe_probe_mem", None)
    if callable(probe):
        probe(min_interval=0.0)
    before = _heap_mb(session)
    session._call_backend(lambda: session.backend.raw.full_gc(), timeout=CALL_S)  # pylint: disable=protected-access
    settled = _settle(session)
    after = _heap_mb(session) if settled else None
    freed = round(before - after, 1) if before is not None and after is not None else None
    return {"heap_before_mb": before, "heap_after_mb": after, "freed_mb": freed,
            "settled": settled, "took_s": round(time.time() - t0, 2)}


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


async def _settled_before(sessions: List[Any]) -> bool:
    """A GC of an earlier pass that had not ended by its bound is waited for first, as that
    session's operation: no other GC starts while a prover may still collect (M4)."""
    from server.app.services import session_ops  # noqa: PLC0415  (cycle)
    for session in [s for s in sessions if _own(s).get("gc_unsettled")]:
        session_ops.no_request()
        try:
            fut = await session_ops.start_op(session, functools.partial(_settle, session), LOCK_WAIT_S)
            if not await asyncio.shield(fut):
                return False
        except Exception:  # pylint: disable=broad-exception-caught  # busy, closed: next sweep
            return False
    return True


async def sweep(manager: Any, budget_s: Optional[float] = None) -> int:
    """The sweep's L1 pass, before the relief's evictions (third fix round B2) and only with a live
    gateway; returns how many sessions had a GC. One GC at a time: each ends when its prover's GC
    ends (``_settle``), and a GC left unsettled by an earlier pass is waited for first (M4). No GC
    starts once ``budget_s`` is spent; the relief waits for the pass at most ``budget_s`` (owner
    Q3 (a)), skipping the session of a GC still running, which is in use."""
    from server.app.services.memory_suspension import sessions_of  # noqa: PLC0415
    tier = str(getattr(getattr(manager, "memory", None), "last_state", "ok") or "ok")
    t0, done = time.time(), 0
    sessions = sessions_of(manager)
    if not await _settled_before(sessions):
        return 0
    for session in candidates(sessions, tier):
        if budget_s is not None and time.time() - t0 >= budget_s:
            break
        if await gc_session(session) is not None:
            done += 1
    return done


async def stop_pass(manager: Any) -> None:
    """At shutdown: cancel and await the sweep's GC pass, so no GC starts on a session being
    closed (MEM6-2); a GC already in its thread ends on its own."""
    task = getattr(manager, "_gc_pass", None)
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("error awaiting a cancelled GC pass")
    manager._gc_pass = None  # pylint: disable=protected-access


# --- the JVM step (L1; the replacement round, M5) ------------------------------------------------

JVM_CALL_S = 30.0  # bounds one call into the gateway JVM (a full GC of its heap takes seconds)
_jvm_failed_logged = False


def _mb(value: Any) -> Optional[float]:
    return round(float(value) / (1024.0 * 1024.0), 1) if isinstance(value, (int, float)) else None


def jvm_facts(manager: Any) -> Optional[Dict[str, Any]]:
    """The gateway JVM's share as the memory facts show it: the last reading the sweep took (a
    facts call never waits on the JVM), with its time and the last release's effect."""
    seen = getattr(manager, "_jvm_seen", None)
    return dict(seen) if isinstance(seen, dict) else None


def _note(manager: Any, raw: Dict[str, Any], released: Optional[Dict[str, Any]] = None) -> None:
    seen: Dict[str, Any] = {
        "heap_used_mb": _mb(raw.get("heap_used_bytes")),
        "heap_committed_mb": _mb(raw.get("heap_committed_bytes")),
        "heap_max_mb": _mb(raw.get("heap_max_bytes")),
        "nonheap_committed_mb": _mb(raw.get("nonheap_committed_bytes")),
        "read_at": time.time()}
    old = getattr(manager, "_jvm_seen", None) or {}
    seen["last_release"] = released if released is not None else old.get("last_release")
    manager._jvm_seen = seen  # pylint: disable=protected-access


async def _jvm_call(manager: Any, name: str) -> Optional[Dict[str, Any]]:
    """One bounded call into the gateway JVM; a failure is logged once and never raised."""
    global _jvm_failed_logged  # pylint: disable=global-statement
    gateway = getattr(manager, "gateway", None)
    call = getattr(gateway, name, None)
    if not callable(call):
        return None
    try:
        return dict(await asyncio.wait_for(asyncio.to_thread(call), timeout=JVM_CALL_S))
    except Exception as exc:  # pylint: disable=broad-exception-caught  # never fails the server
        if not _jvm_failed_logged:
            _jvm_failed_logged = True
            logger.warning("the gateway JVM's memory could not be read or released (%s: %s); "
                           "logged once", type(exc).__name__, exc)
        return None


async def jvm_step(manager: Any) -> None:
    """L1's JVM step: read the gateway JVM's memory; under pressure (warning or critical) ask it
    to give back its free heap (a full GC; its launch-time uncommit delay then returns the pages).
    The facts show the reading and the release's effect; nothing here fails the sweep."""
    tier = str(getattr(getattr(manager, "memory", None), "last_state", "ok") or "ok")
    if tier not in ("warning", "critical"):
        raw = await _jvm_call(manager, "jvm_memory")
        if raw is not None:
            _note(manager, raw)
        return
    before = await _jvm_call(manager, "jvm_memory")
    after = await _jvm_call(manager, "jvm_release")
    if after is None:
        return
    released = {"at": time.time(),
                "heap_used_before_mb": _mb((before or {}).get("heap_used_bytes")),
                "heap_used_after_mb": _mb(after.get("heap_used_bytes"))}
    _note(manager, after, released)
    safety_net.record("jvm_release", **released)
