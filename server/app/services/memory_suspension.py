"""A memory error suspends every session's incremental work (owner, 2026-11-20, round 2 decision 1).

The owner: "the rollback is necessary, but another auto action after a certain timeout is a no
go. When memory error occurs, all incremental actions should be immediately suspended." With the
owner's answers to the follow-up questions:

- The server-wide part runs only when the memory tier is ``critical`` at the moment the error is
  seen (``on_memory_error``; owner, round 2 fixes, decision 1 (a): "when I decide I did not bound
  the range"). Below critical, a memory error is the failing call's own: its undo and its 503,
  nothing else. What counts as a memory error: ``success_checker.classify_error_kind`` (a
  message's own head, never a printed goal; round 2 fixes A1).
- Any memory error is answered 503 ``memory_pressure`` with ``retry: unknown`` (``failed``): a
  step, chunk, theory entry or document load whose prover ran out of memory (the text it ran is
  rolled back; a load's document is reset, since a load cannot be rolled back), a fill job's
  sledgehammer step, and a big-step build (it keeps nothing). The 503 says what was undone and
  carries the memory facts and the ``suspension``.
- At critical, the error suspends every session (``suspend_all``): each is marked suspended, every
  fill job is stopped as a DELETE stops it (``_stop_job``, ``cancel_job``: ``status: "error"``,
  the server stopped it, not its caller, as a lost session's job, G19; its ``error`` and its
  untried rows say why; the status turns terminal only once its last step has left the session,
  round 2 fixes A4, A6) and every run kept in the background by an incremental document load is
  reset (its reset note says why). Steps already running finish.
- A suspended session refuses a call that adds text (``session_ops.claim_adds``: a step,
  ``verify_chunk``, ``PUT …/document``, ``enter_theory``, ``POST …/fill_sorries``, a
  diagnostic) with 503 ``memory_pressure``, nothing ran, while memory is critical. There is no
  timer (no automatic action after a time): the caller's next such call reads the memory tier
  once it holds the session (``admit``); below critical, the call runs and the session's
  suspension ends. Rollback, checkpoint restore, reads, release and close are never refused.

The cause names only what ran out of memory, never another session's id or text: every
suspended caller sees it.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from server.app.core.config import Memory
from server.app.core.logging import get_logger
from server.app.errors import MEMORY_CHECK, MemoryPressure, Retry, State
from server.app.services import safety_net
from server.app.smallstep import clean_start
from server.app.fill import fill_ends
from server.app.services.memory_hooks import kind_for
from server.app.strict.strict_steps import _rolled_back, reset_document
from server.app.errors import ERROR_KIND_MEMORY

logger = get_logger(__name__)

#: What the caller is told about the suspension in every 503 it causes or meets.
SUSPENDED_TEXT = ("a memory error suspends every session's work: every fill job was stopped, "
                  "runs kept in the background were reset, and a call that adds text is refused "
                  "while memory is critical")
LOCAL_TEXT = ("the server's memory was not critical, so only this call was affected: no other "
              "session's work was stopped")
UNKNOWN_TEXT = ("whether a retry helps is unknown: the caller decides from the memory facts "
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
    signal 9); ``prover_cap`` when the tier was below critical; else ``unknown``."""
    tier = facts.get("state")
    if tier == "critical" or rose or hint == "container":
        return "container"
    return "prover_cap" if tier in ("ok", "warning") else "unknown"


UNDONE = {
    State.ROLLED_BACK: "the text was rolled back: the document is as before",
    State.RESET: "the document was reset: it is empty now",
    State.UNCHANGED: "nothing was kept",
    State.DISCARDED: "the prover died and the session was discarded: open a new session",
}


@dataclass(frozen=True)
class Suspension:
    """One memory error's suspension: when, what ran out of memory, and how to read the memory
    facts now (the manager's ``memory_facts``, which reads the tier)."""

    since: float
    cause: str
    facts: Callable[[], Dict[str, Any]] = field(compare=False, repr=False)
    # memory management still on (owner Q8: off turns the suspension and its refusals off)
    enforced: Callable[[], bool] = field(compare=False, repr=False, default=lambda: True)

    def body(self) -> Dict[str, Any]:
        return {"since": round(self.since, 3), "cause": self.cause}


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


def store_line(session: Any, since: Optional[float]) -> Optional[str]:
    """The newest of Poly/ML's out-of-store lines on the session's prover stderr since ``since``
    (epoch s), the signal a client's text cannot write (round 2 fixes F2, A1); None when there
    is none, or it cannot be read. Blocks up to ``session_memory.STORE_READ_S``: call it in a
    worker thread."""
    read = getattr(session, "store_lines_since", None)
    if since is None or not callable(read):
        return None
    try:
        lines = read(since)
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    if not lines:
        return None
    _record_line(session, lines[-1])
    return str(lines[-1])


def _record_line(session: Any, line: Any) -> None:
    """L9's signal in the safety net's facts, once per line (second fix round F4, NET3-4): the
    session, the line and its own time (``line_at``, None when the reading has none)."""
    own = vars(session) if hasattr(session, "__dict__") else {}
    at = getattr(line, "at", None)
    seen = own.setdefault("_store_lines_recorded", set())
    if (at, str(line)) in seen:
        return
    seen.add((at, str(line)))
    safety_net.record("out_of_store", session_id=str(getattr(session, "session_id", "")),
                      line=str(line)[:300], line_at=at)


def step_undone(session: Any, manager: Any, out: Any, verdict: Any,
                since: Optional[float] = None) -> Optional[Tuple[State, str]]:
    """In a step's operation: a failed step whose error says the prover ran out of memory is
    rolled back when it stayed in the document (permissive keeps a failed step); returns the
    state left and Isabelle's line, or None when it was no memory error."""
    result, override = out
    if override or result is None or getattr(result, "success", False):
        return None
    line = store_line(session, since) or memory_line(  # the prover's own line first (F2)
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
    line = store_line(session, since) or report_line(  # the prover's own line first (F2)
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


def sessions_of(manager: Any) -> List[Any]:
    lock, lru = getattr(manager, "_lock", None), getattr(manager, "_lru", None)
    if lru is None:
        return []
    if lock is None:
        return list(lru.values())
    with lock:
        return list(lru.values())


def _facts(manager: Any) -> Dict[str, Any]:
    try:
        return dict(manager.memory_facts(None))
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("memory facts unavailable for a memory answer")
        return {}


def _managed(manager: Any) -> bool:
    """Memory management is on (``ISABELLE_ENABLE_MEMORY_MANAGEMENT``): only then does a memory
    error suspend sessions (owner Q8, second fix round B5); the GC (L1) and the kernel ranking
    (L10) do not depend on it."""
    return bool(getattr(manager, "memory_management_enabled", True))


def suspend_all(manager: Any, cause: str) -> Suspension:
    """On the event loop: mark every session suspended, stop every fill job (its task is
    cancelled now), reset every run kept in the background. Returns at once; each reset runs as
    its own task and waits for its session's running step, which finishes."""
    s = Suspension(time.time(), cause, lambda: _facts(manager), lambda: _managed(manager))
    manager.memory_suspension = s
    loop = asyncio.get_running_loop()
    for session in sessions_of(manager):
        vars(session)[clean_start.SUSPENSION_MARK] = s
        if getattr(session, "background_since", None) is not None:
            _spawn(loop, _reset_kept(manager, session, s))
    jobs = getattr(manager, "_jobs", None)
    for sid, job in list((jobs() if callable(jobs) else {}).items()):
        if job.status in ("queued", "running") and not getattr(job, "stopping", False):
            why = (f"stopped by a memory error ({cause}, at {_when(s)}): {SUSPENDED_TEXT}; the "
                   "results so far are kept")
            # at once, as at d727f23: the job's loop takes no next target from here (second fix
            # round C1, FILL3-1); the stop task keeps only the wait and the final close
            job.cancelled, job.error = True, why  # it ends "error", as a lost session's (G19)
            fill_ends.mark_stopped(job, fill_ends.StoppedBy.MEMORY_ERROR)  # the field (C1)
            _spawn(loop, _stop_job(manager, sid, why))
    logger.error("memory error: every session suspended cause=%s", cause)
    return s


_TASKS: "set[asyncio.Task[Any]]" = set()  # the stops and resets in flight (kept referenced)


def _spawn(loop: asyncio.AbstractEventLoop, coro: Any) -> None:
    task = loop.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _stop_job(manager: Any, sid: str, why: str) -> None:
    """A suspension's stop of one fill job, as a DELETE does (``cancel_job``): its status turns
    terminal only once its last step has left the session, so a late result never changes the
    rows or ``patched_text`` after it (round 2 fixes A4); a job whose task never ran ends
    ``error`` with every row's reason (A6). A parked step stops at once."""
    from server.app.smallstep import session_ops  # noqa: PLC0415  (cycle)
    session_ops.no_request()  # the server's stop, not the triggering request's
    try:
        await manager.cancel_job(sid, why=why)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("stopping a fill job after a memory error failed session_id=%s", sid)


def _when(s: Suspension) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s.since))


async def _reset_kept(manager: Any, session: Any, s: Suspension) -> None:
    from server.app.smallstep import kept_runs, session_ops  # noqa: PLC0415  (cycle)
    from server.app.gateway.backend_waits import discard_if_poisoned  # noqa: PLC0415
    session_ops.no_request()
    why = f"a memory error ({s.cause}) at {_when(s)} suspended every session, so the server reset the document"
    try:
        await session_ops.run_op(session, lambda: kept_runs.stop_kept_run(session, why),
                                 session_ops.op_wait_s())
    except Exception as exc:  # pylint: disable=broad-exception-caught
        if not await asyncio.to_thread(discard_if_poisoned, exc, session, manager, "kept-run reset"):
            logger.exception("resetting a kept run after a memory error failed session_id=%s",
                             getattr(session, "session_id", "?"))


async def on_memory_error(manager: Any, cause: str) -> "tuple[Dict[str, Any], Optional[Suspension]]":
    """A memory error was seen: read the tier once, now; only at ``critical`` does the
    server-wide part run (``suspend_all``; owner, round 2 fixes decision 1 (a)). Below it the
    error is the failing call's own (a prover at its own heap cap while the server has room).
    Returns the memory facts read (with ``oom_rose``: the OOM-kill count rose) and the
    suspension, if one started."""
    rose = await asyncio.to_thread(_oom_rose, manager)
    facts = {**await asyncio.to_thread(_facts, manager), "oom_rose": rose}
    if not _managed(manager):  # owner Q8: memory management off, no suspension (B5)
        return facts, None
    if facts.get("state") != "critical":
        logger.warning("memory error below the critical tier (%s): no suspension cause=%s",
                       facts.get("state"), cause)
        return facts, None
    return facts, suspend_all(manager, cause)


def probe_facts(session: Any) -> Dict[str, Any]:
    """What the failing prover used (``heap_mb`` with ``probe_age_s``, the age of the last probe
    that read a heap; ``rss_mb`` with ``rss_age_s``, the sweep's reading; None where never read),
    and where to read the memory now (``check``; round 2 fixes B2; second fix round B6: a failed
    probe no longer makes an old reading look fresh, MEM3-4)."""
    now = time.time()

    def age(attr: str) -> Optional[float]:
        t = float(getattr(session, attr, 0.0) or 0.0) if session is not None else 0.0
        return round(now - t, 1) if t else None

    heap_age, rss_age = age("heap_sampled_at"), age("rss_sampled_at")  # each reading's own time
    return {"heap_mb": getattr(session, "heap_mb", None) if heap_age is not None else None,
            "probe_age_s": heap_age,
            "rss_mb": getattr(session, "rss_mb", None) if rss_age is not None else None,
            "rss_age_s": rss_age, "check": MEMORY_CHECK}


async def failed(manager: Any, *, what: str, state: State, error_text: Optional[str],
                 scope_hint: Optional[str] = None, session: Any = None,
                 retry: Optional[Retry] = None) -> MemoryPressure:
    """The 503 for a call whose own work ran out of memory (its text already undone, as
    ``state`` says); every session is suspended only when the tier is critical now. It says
    which memory ran out (``memory_scope``, ``SCOPES``; B1)."""
    facts, s = await on_memory_error(manager, f"{what} ran out of memory ({matched(error_text)})")
    rose = bool(facts.pop("oom_rose", False))
    facts["memory_scope"] = scope_of(manager, facts, scope_hint, rose)
    held = vars(session).pop("_memory_probe", None) if hasattr(session, "__dict__") else None
    facts.update(held or probe_facts(session))
    line = (error_text or "").strip().splitlines()[0][:300] if (error_text or "").strip() else matched(error_text)
    reach = f"{SUSPENDED_TEXT}" if s is not None else LOCAL_TEXT
    extra = {"suspension": s.body()} if s is not None else {}
    return MemoryPressure(
        f"{what} ran out of memory: {line}; {UNDONE[state]}; this is no verdict on the text. "
        f"{reach}. {UNKNOWN_TEXT}",
        facts={**facts, **extra}, state=state, retry=retry)


async def post_stopped(manager: Any, s: Suspension) -> MemoryPressure:
    """The 503 for a fill POST whose load ran when a suspension began: no job starts; the text
    it loaded stays in the document (round 2 fixes A5, FILL2-2)."""
    facts = {**await asyncio.to_thread(s.facts), "memory_scope": "container"}  # at critical only
    return MemoryPressure(
        f"a memory error suspended every session while this POST loaded its text ({s.cause}, at "
        f"{_when(s)}): no fill job was started; the text stays loaded. {SUSPENDED_TEXT}. "
        f"{UNKNOWN_TEXT}", facts={**facts, "suspension": s.body()}, state=State.KEPT)


def suspension_facts(manager: Any) -> Dict[str, Any]:
    """``GET /api/v1/memory``'s ``suspension`` (round 2 fixes B3, A9, MEM2-7): whether any
    session is marked now, the latest suspension's time and cause, how many sessions are
    marked; ``marked`` (their ids) is for the rows' ``suspended`` flag, not the summary."""
    marks = [(x, m) for x in sessions_of(manager) if (m := suspended(x)) is not None]
    last = max((m for _x, m in marks), key=lambda m: m.since, default=None)
    return {"active": last is not None, "since": round(last.since, 3) if last else None,
            "cause": last.cause if last else None, "sessions_marked": len(marks),
            "marked": [str(getattr(x, "session_id", "")) for x, _m in marks]}


def suspended(session: Any) -> Optional[Suspension]:
    own = vars(session) if hasattr(session, "__dict__") else {}
    s = own.get(clean_start.SUSPENSION_MARK)
    return s if isinstance(s, Suspension) else None


async def admit(session: Any) -> None:
    """With the session's lock held, for a call that adds text: a suspended session reads the
    memory tier now; critical, 503 (nothing ran); otherwise its suspension ends here and the
    call runs. No timer ends a suspension: only the caller's call does."""
    s = suspended(session)
    if s is None:
        return
    if not s.enforced():  # memory management turned off: no refusal (owner Q8, B5)
        vars(session).pop(clean_start.SUSPENSION_MARK, None)
        return
    facts = await asyncio.to_thread(s.facts)
    facts["memory_scope"] = scope_of(None, facts)
    if facts.get("state") == "critical":
        raise MemoryPressure(
            f"this session is suspended since {_when(s)}: {s.cause}. {SUSPENDED_TEXT}; memory "
            f"is still critical, so nothing ran. {UNKNOWN_TEXT}",
            facts={**facts, "suspension": s.body()}, state=State.UNCHANGED)
    vars(session).pop(clean_start.SUSPENSION_MARK, None)
    logger.info("memory suspension ended by the caller's call session_id=%s tier=%s",
                getattr(session, "session_id", "?"), facts.get("state"))
