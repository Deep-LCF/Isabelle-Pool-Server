"""A memory error: the failing call undone, and its 503 (owner, 2026-11-20, round 2 decision 1;
its server-wide part removed by the memory round, sub-decision ①, owner 2026-11-25: "a").

- What counts as a memory error of a living prover, the prover's own records only
  (``prover_records``): Poly/ML's out-of-store line on the prover's stderr since the operation
  began (``read_store``). No message text decides it (an ``exception Size raised`` is a failed
  step with Isabelle's error). When Poly/ML's record cannot be read, the answer says so
  (``Reading.unread``, ``prover_records.UNREAD_STORE``). A prover found dead is judged once
  (``memory_hooks``, ``prover_judge``).
- The call is undone in its own operation: a step that stayed in the document is rolled back
  (``step_undone``), a load's document is reset (``load_undone``: a load cannot be rolled back).
- The answer is 503 ``memory_pressure`` with ``retry: unknown`` (``failed``): what was undone, the
  memory facts, which memory ran out (``memory_scope``, ``prover_judge.scope_of``) and the failing
  prover's last heap and RSS readings with their ages (``probe_facts``).

A memory error answers its own call only, at any tier: no other session's work is stopped, no
other session is marked, and the same session's next call runs as any call does.
"""

from __future__ import annotations

import asyncio
import time
import dataclasses
from typing import TYPE_CHECKING, Any, Dict, Optional

from server.app.core.logging import get_logger
from server.app.errors import MEMORY_CHECK, MemoryPressure, Retry, State
from server.app.memory import prover_records
from server.app.memory.prover_judge import LOCAL_TEXT, UNDONE, UNKNOWN_TEXT, scope_of
from server.app.memory.session_memory import refresh_memory
from server.app.strict.strict_steps import _rolled_back, reset_document

if TYPE_CHECKING:  # memory_hooks imports this module; the hosts name the memory policy
    from server.app.memory.memory_host import HookHost

logger = get_logger(__name__)


@dataclasses.dataclass(frozen=True)
class Reading:
    """What Poly/ML's record says of a failed call: its out-of-store ``line`` since the call
    began (a memory error, undone as ``state`` says), or none; ``unread`` when the record could
    not be read (the answer says so)."""

    line: Optional[str] = None
    state: Optional[State] = None
    unread: bool = False


def _failed(out: Any) -> bool:
    result, override = out
    return not (override or result is None or getattr(result, "success", False))


def step_undone(session: Any, out: Any, verdict: Any, since: Optional[float] = None) -> Reading:
    """In a step's operation: a failed step whose prover printed Poly/ML's out-of-store line
    since ``since`` is rolled back when it stayed in the document (permissive keeps a failed
    step); returns the line and the state left, else no line (``unread`` when the record could
    not be read)."""
    result = out[0]
    if not _failed(out):
        return Reading()
    got = prover_records.read_store(session, since)
    if got.line is None:
        return Reading(unread=not got.readable)
    if getattr(result, "in_node", False) and not getattr(verdict, "rolled_back", False):
        _rolled_back(session, "a memory error")  # a failed rollback: poisoned, 404 (IR-38)
        return Reading(got.line, State.ROLLED_BACK)
    gone = getattr(result, "inserted", False) or getattr(verdict, "rolled_back", False)
    return Reading(got.line, State.ROLLED_BACK if gone else State.UNCHANGED)


def load_undone(session: Any, out: Any, report: Optional[Dict[str, Any]],
                since: Optional[float] = None) -> Reading:
    """In a document load's operation: a failed load whose prover printed Poly/ML's out-of-store
    line since ``since`` resets the document (a load cannot be rolled back); returns the line,
    else no line (``unread`` when the record could not be read)."""
    del report
    if not _failed(out):
        return Reading()
    got = prover_records.read_store(session, since)
    if got.line is None:
        return Reading(unread=not got.readable)
    vars(session)["_memory_probe"] = probe_facts(session)  # before the reset forgets it (MEM3-4)
    reset_document(session, "the reset after a memory error")  # failed: poisoned, 404 (IR-46)
    return Reading(got.line, State.RESET)


def with_unread(note: Optional[str], unread: bool) -> Optional[str]:
    """An answer's note, with the words for a Poly/ML record that could not be read."""
    if not unread:
        return note
    return f"{note}; {prover_records.UNREAD_STORE}" if note else prover_records.UNREAD_STORE


def facts_now(manager: "HookHost") -> Dict[str, Any]:
    """The memory facts read now (``memory_facts``), or none when they cannot be read."""
    try:
        return dict(manager.memory_policy.memory_facts(None))
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("memory facts unavailable for a memory answer")
        return {}


def probe_facts(session: Any) -> Dict[str, Any]:
    """What the failing prover used (``heap_mb`` with ``probe_age_s``, the age of the latest heap
    figures from Isabelle's statistics stream; ``rss_mb`` with ``rss_age_s``, the last ``/proc``
    reading; None where never read), and where to read the memory now (``check``)."""
    now = time.time()
    prover = session.prover if session is not None else None

    def age(t: float) -> Optional[float]:
        return round(now - t, 1) if t else None

    # each reading's own time
    heap_age = age(prover.heap_sampled_at) if prover is not None else None
    rss_age = age(prover.rss_sampled_at) if prover is not None else None
    return {"heap_mb": prover.heap_mb if prover is not None and heap_age is not None else None,
            "probe_age_s": heap_age,
            "rss_mb": prover.rss_mb if prover is not None and rss_age is not None else None,
            "rss_age_s": rss_age, "check": MEMORY_CHECK}


async def failed(manager: "HookHost", *, what: str, state: State, error_text: Optional[str],
                 scope_hint: Optional[str] = None, session: Any = None,
                 retry: Optional[Retry] = None) -> MemoryPressure:
    """The 503 for a call whose own work ran out of memory (its text already undone, as
    ``state`` says), with the memory facts read now and which memory ran out
    (``memory_scope``, ``prover_judge.scope_of``). Only this call is affected."""
    rose = await asyncio.to_thread(manager.memory_policy.oom_rose)
    facts = await asyncio.to_thread(facts_now, manager)
    facts["memory_scope"] = scope_of(facts.get("state"), rose or scope_hint == "container")
    held = vars(session).pop("_memory_probe", None) if hasattr(session, "__dict__") else None
    if held is None and session is not None:  # the prover's latest heap figures (Heap_Watch)
        await asyncio.to_thread(refresh_memory, session)
    facts.update(held or probe_facts(session))
    line = ((error_text or "").strip().splitlines() or ["out of store"])[0][:300]
    logger.warning("memory error: %s ran out of memory (%s); scope=%s tier=%s", what,
                   line, facts["memory_scope"], facts.get("state"))
    head = f"{what} ran out of memory: {line}"
    return MemoryPressure(
        f"{head}; {UNDONE[state]}; this is no verdict on the text. {LOCAL_TEXT}. {UNKNOWN_TEXT}",
        facts=facts, state=state, retry=retry)
