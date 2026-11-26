"""A memory error: the failing call undone, and its 503 (owner, 2026-11-20, round 2 decision 1;
its server-wide part removed by the memory round, sub-decision ①, owner 2026-11-25: "a").

- What counts as a memory error: Poly/ML's own out-of-store line on the prover's stderr since the
  call began (``prover_records.store_line``), a prover found dead that was killed by signal 9
  (Isabelle's return code 137, ``prover_records``; ``died``), else
  ``success_checker.classify_error_kind`` (a message's own head, never a printed goal;
  ``memory_error``). A call that timed out is no memory error.
- The call is undone in its own operation: a step that stayed in the document is rolled back
  (``step_undone``), a load's document is reset (``load_undone``: a load cannot be rolled back), a
  dead prover's session is discarded (the routes).
- The answer is 503 ``memory_pressure`` with ``retry: unknown`` (``failed``): what was undone, the
  memory facts, which memory ran out (``memory_scope``, ``SCOPES``) and the failing prover's last
  heap and RSS readings with their ages (``probe_facts``).

A memory error answers its own call only, at any tier: no other session's work is stopped, no
other session is marked, and the same session's next call runs as any call does.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from server.app.core.config import Memory
from server.app.core.logging import get_logger
from server.app.errors import MEMORY_CHECK, MemoryPressure, Retry, State
from server.app.errors import ERROR_KIND_PROVER_DIED
from server.app.memory import prover_records
from server.app.memory.memory_hooks import kind_for
from server.app.memory.session_memory import refresh_memory
from server.app.strict.strict_steps import _rolled_back, reset_document
from server.app.errors import ERROR_KIND_MEMORY

logger = get_logger(__name__)

#: What every memory 503 says of the rest of the server.
LOCAL_TEXT = "Only this call was affected: no other session's work was stopped"
UNKNOWN_TEXT = ("Whether a retry helps is unknown: the caller decides from the memory facts "
                "(GET /api/v1/memory)")
#: Which memory ran out (round 2 fixes B1, owner decision 3: "the caller should call memory check
#: endpoint to confirm the retry is safe"), and what each scope means for a caller.
SCOPES = {
    "prover_cap": ("one prover reached its own ML heap limit (--maxheap) while the server had "
                   "room: the same text fails again; change or split it"),
    "container": ("the server's memory was short (the tier was critical, or the kernel's OOM "
                  "killer stopped a process): the call can work once memory frees; read "
                  "GET /api/v1/memory first"),
    "unknown": "the server cannot tell which memory ran out",
}


def _oom_rose(manager: Any) -> bool:
    """The cgroup's OOM-kill count rose since the server last read it (``memory_facts``), where
    it can be read; else False."""
    read = getattr(getattr(manager, "memory", None), "oom_kills", None)
    try:
        now = read() if callable(read) else None
    except Exception:  # pylint: disable=broad-exception-caught
        now = None
    prev = getattr(manager, "_oom_kills_seen", None)
    if now is not None:
        manager._oom_kills_seen = now  # pylint: disable=protected-access
    return prev is not None and now is not None and now > prev


def scope_of(manager: Any, facts: Dict[str, Any], hint: Optional[str] = None,
             rose: bool = False) -> str:
    """``memory_scope`` from the facts the server has: ``container`` when the tier was critical,
    the OOM-kill count rose, or the caller's own fact says so (``hint``: a build killed by
    signal 9, or the cgroup's OOM-kill count rose during the call); a prover killed by signal 9
    (``hint`` ``killed``) is never its own heap cap, so ``unknown`` otherwise; ``prover_cap``
    when the tier was below critical; else ``unknown``."""
    tier = facts.get("state")
    if tier == "critical" or rose or hint == "container":
        return "container"
    if hint == KILLED_HINT:
        return "unknown"
    return "prover_cap" if tier in ("ok", "warning") else "unknown"


KILLED_HINT = "killed"


UNDONE = {
    State.ROLLED_BACK: "the text was rolled back: the document is as before",
    State.RESET: "the document was reset: it is empty now",
    State.UNCHANGED: "nothing was kept",
    State.DISCARDED: "the prover died and the session was discarded: open a new session",
}


def memory_error(text: Optional[str], manager: Any, *, timed_out: bool = False) -> bool:
    """True when ``text`` (Isabelle's error) says the prover ran out of memory."""
    return kind_for(text, manager, timed_out=timed_out) == ERROR_KIND_MEMORY


def _texts(messages: Any) -> List[str]:
    out: List[str] = []
    for m in messages or []:
        t = m.get("text") if isinstance(m, dict) else (m if isinstance(m, str) else getattr(m, "text", None))
        sev = m.get("sev") if isinstance(m, dict) else getattr(m, "sev", "error")
        if t and sev in (None, "error"):
            out.append(str(t))
    return out


def memory_line(texts: Iterable[Optional[str]], manager: Any, *, timed_out: bool = False) -> Optional[str]:
    """The first of ``texts`` that says the prover ran out of memory, else None."""
    for t in texts:
        if t and memory_error(t, manager, timed_out=timed_out):
            return t
    return None


def step_undone(session: Any, manager: Any, out: Any, verdict: Any,
                since: Optional[float] = None) -> Optional[Tuple[State, str]]:
    """In a step's operation: a failed step whose error says the prover ran out of memory is
    rolled back when it stayed in the document (permissive keeps a failed step); returns the
    state left and Isabelle's line, or None when it was no memory error."""
    result, override = out
    if override or result is None or getattr(result, "success", False):
        return None
    line = prover_records.store_line(session, since) or memory_line(  # the prover's own line first (F2)
        [getattr(result, "error", None), *_texts(getattr(result, "messages", None))],
        manager, timed_out=_flag(result, "timed_out"))
    if line is None:
        return None
    if getattr(result, "in_node", False) and not getattr(verdict, "rolled_back", False):
        _rolled_back(session, "a memory error")  # a failed rollback: poisoned, 404 (IR-38)
        return State.ROLLED_BACK, line
    gone = getattr(result, "inserted", False) or getattr(verdict, "rolled_back", False)
    return (State.ROLLED_BACK if gone else State.UNCHANGED), line


def _flag(result: Any, name: str) -> bool:
    """A result's step flag: a backend method (``Repl_Result``) or a plain field (the internal
    models)."""
    v = getattr(result, name, False)
    return bool(v() if callable(v) else v)


def report_line(report: Optional[Dict[str, Any]], manager: Any, *extra: Optional[str],
                timed_out: Optional[bool] = None) -> Optional[str]:
    """The memory line of a chunk or load report (any command's error, the report's own), or
    None. ``timed_out``: the call's own flag when the report has none (a ``report: false`` load,
    round 2 fixes A2); a timed-out call is no memory error."""
    rep = report or {}
    texts: List[Optional[str]] = [rep.get("error"), *extra]
    for c in rep.get("commands") or []:
        texts.extend(_texts(c.get("messages")))
    late = bool(rep.get("timed_out")) if timed_out is None else timed_out
    return memory_line(texts, manager, timed_out=late)


def load_undone(session: Any, manager: Any, out: Any, report: Optional[Dict[str, Any]],
                since: Optional[float] = None) -> Optional[str]:
    """In a document load's operation: a load whose error says the prover ran out of memory
    resets the document (a load cannot be rolled back); returns Isabelle's line, or None."""
    result, override = out
    if override or result is None or getattr(result, "success", False):
        return None
    timed_out = bool((report or {}).get("timed_out")) or _flag(result, "timed_out")
    line = prover_records.store_line(session, since) or report_line(  # the prover's own line first (F2)
        report, manager, getattr(result, "error", None), timed_out=timed_out)
    if line is None:
        return None
    vars(session)["_memory_probe"] = probe_facts(session)  # before the reset forgets it (MEM3-4)
    reset_document(session, "the reset after a memory error")  # failed: poisoned, 404 (IR-46)
    return line


def matched(text: Optional[str]) -> str:
    """The pattern that made ``text`` a memory error: the cause's words (no other text)."""
    lower = (text or "").lower()
    for pat in Memory.ERROR_PATTERNS:
        if pat.lower() in lower:
            return pat
    return "Interrupt while memory was critical"


def _facts(manager: Any) -> Dict[str, Any]:
    try:
        return dict(manager.memory_facts(None))
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("memory facts unavailable for a memory answer")
        return {}


def probe_facts(session: Any) -> Dict[str, Any]:
    """What the failing prover used (``heap_mb`` with ``probe_age_s``, the age of the latest heap
    figures from Isabelle's statistics stream; ``rss_mb`` with ``rss_age_s``, the last ``/proc``
    reading; None where never read), and where to read the memory now (``check``)."""
    now = time.time()

    def age(attr: str) -> Optional[float]:
        t = float(getattr(session, attr, 0.0) or 0.0) if session is not None else 0.0
        return round(now - t, 1) if t else None

    heap_age, rss_age = age("heap_sampled_at"), age("rss_sampled_at")  # each reading's own time
    return {"heap_mb": getattr(session, "heap_mb", None) if heap_age is not None else None,
            "probe_age_s": heap_age,
            "rss_mb": getattr(session, "rss_mb", None) if rss_age is not None else None,
            "rss_age_s": rss_age, "check": MEMORY_CHECK}


async def died(manager: Any, session: Any, override: Optional[str], what: str) -> Optional[str]:
    """A call whose prover the hooks found dead (``override`` ``prover_died``): 503
    ``memory_pressure`` (``state: discarded``, ``retry: unknown``) when the prover's own records
    say memory (Poly/ML's out-of-store line since the call began, or a kill by signal 9), else
    the ``prover_died`` answer's text with Isabelle's return code. None when no prover died."""
    if override != ERROR_KIND_PROVER_DIED:
        return None
    death = prover_records.death_of(session) or prover_records.ProverDeath()
    line = death.memory_line()
    if line is not None:
        hint = "container" if death.oom_rose else (KILLED_HINT if death.killed else None)
        raise await failed(manager, what=what, state=State.DISCARDED, error_text=line,
                           session=session, scope_hint=hint, killed=death.killed)
    return death.died_text()


async def failed(manager: Any, *, what: str, state: State, error_text: Optional[str],
                 scope_hint: Optional[str] = None, session: Any = None,
                 retry: Optional[Retry] = None, killed: bool = False) -> MemoryPressure:
    """The 503 for a call whose own work ran out of memory (its text already undone, as
    ``state`` says), with the memory facts read now and which memory ran out
    (``memory_scope``, ``SCOPES``). Only this call is affected."""
    rose = await asyncio.to_thread(_oom_rose, manager)
    facts = await asyncio.to_thread(_facts, manager)
    facts["memory_scope"] = scope_of(manager, facts, scope_hint, rose)
    held = vars(session).pop("_memory_probe", None) if hasattr(session, "__dict__") else None
    if held is None and session is not None:  # the prover's latest heap figures (Heap_Watch)
        await asyncio.to_thread(refresh_memory, session)
    facts.update(held or probe_facts(session))
    line = (error_text or "").strip().splitlines()[0][:300] if (error_text or "").strip() else matched(error_text)
    logger.warning("memory error: %s %s (%s); scope=%s tier=%s", what,
                   "lost its prover to signal 9" if killed else "ran out of memory",
                   line if killed else matched(error_text), facts["memory_scope"], facts.get("state"))
    head = f"{what} failed: {line}" if killed else f"{what} ran out of memory: {line}"
    return MemoryPressure(
        f"{head}; {UNDONE[state]}; this is no verdict on the text. {LOCAL_TEXT}. {UNKNOWN_TEXT}",
        facts=facts, state=state, retry=retry)
