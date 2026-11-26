"""The server's memory facts in words, for both MCP servers (owner decision 3, Part B,
2026-11-21; split out of memory_advice.py at the source-size gate).

- ``scope_lines``: which memory ran out (``memory_scope``: ``prover_cap``, ``container`` or
  ``unknown``) and the failing prover's last probe (``heap_mb``, ``rss_mb``, ``probe_age_s``)
  of a memory answer: the 503 ``memory_pressure`` of a step, chunk, load, ``enter_theory``,
  fill POST or big-step, 409 ``bigstep_busy`` for its memory check, 409 ``heap_busy``.
- ``admission_lines``: ``GET /api/v1/memory``'s ``admission`` (would the server admit a new
  session per field, or a build, on its reading now, and why not). ``admission`` is about a new session or
  a build only; a call on a session the caller holds is never refused for memory, except a
  Sledgehammer call, which starts no solver while memory is critical (503 ``memory_pressure``),
  and no fact promises that the call's text fits in memory (re-audit MCP3-4).

- ``timeout_line``: a timed-out answer (``retry: larger_timeout``) carries the memory tier when
  the call ended (``memory_state``) and the prover's latest heap (``heap_mb``, ``probe_age_s``):
  one line when the tier was critical (a slow run can be memory pressure, not the text). The
  call is never repeated.

Facts only: no line names a time to wait (no timer; the caller reads the memory check first,
owner decision 3), and none names a server path (decision D4: the agent calls the MCP's tools).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:  # pragma: no cover
    from .memory_advice import ToolNames


SCOPE_FIELDS = ("memory_scope", "heap_mb", "rss_mb", "probe_age_s")
SCOPE_TEXT = {
    "prover_cap": ("This call's prover reached its own memory limit (its ML heap cap) while the "
                   "server had memory to spare (memory_scope prover_cap): the same text will fail "
                   "again, also once memory frees. Change it or split it (smaller steps, one "
                   "subgoal at a time, fewer facts or smaller terms) before you call again."),
    "container": ("The prover server as a whole ran out of memory (memory_scope container): the "
                  "call may work once memory frees. Read {memory_status} first: its tier "
                  "(`state`) says how short memory is now; its `admission` is about a new "
                  "session or a build. None of them says that the call's text fits in "
                  "memory."),
    "gateway": ("The prover server's gateway (the JVM that holds every session) ran out of memory "
                "(memory_scope gateway): every session on it ended, this one included. Read "
                "{memory_status} before you open a new session."),
    "unknown": ("The server cannot tell which memory ran out, this call's prover's own limit or "
                "the server's as a whole (memory_scope unknown). {memory_status} shows the tier "
                "(`state`) and the `admission` of a new session or a build; none of them says "
                "that the call's text fits in memory: if the same text fails again while memory "
                "is not tight, change it or split it."),
}


def _num(value: Any) -> Optional[str]:
    try:
        return f"{float(value):.0f}"
    except (TypeError, ValueError):
        return None


def probe_line(body: Dict[str, Any]) -> Optional[str]:
    """The failing prover's last memory probe, as facts (``heap_mb``, ``rss_mb``,
    ``probe_age_s``); None when the server knows none."""
    heap, rss = _num(body.get("heap_mb")), _num(body.get("rss_mb"))
    parts = [p for p in (heap and f"ML heap {heap} MB", rss and f"RSS {rss} MB") if p]
    if not parts:
        return None
    age = _num(body.get("probe_age_s"))
    when = f", measured {age} s before this answer" if age is not None else ""
    return f"This call's prover last showed {' and '.join(parts)}{when}."


#: What a prover end's fields say (the server's ``prover_judge.Verdict.fields``).
NOT_RAN_TEXT = ("Nothing of this call ran: the session's prover had already ended before it "
                "(call_ran false), so this call's text was not the cause and needs no change.")
KILLED_TEXT = ("The session's prover was killed by signal 9 (killed_by signal_9); the server "
               "cannot tell from its records who sent the signal.")
#: The scope's words for a call that never ran (``call_ran`` false): no advice to change its text.
NOT_RAN_SCOPE = ("Which memory ran out before this call is not known (memory_scope {scope}). "
                 "{memory_status} shows the memory now; a new session can take this call.")
UNREAD_TEXT = ("The server could not read the prover's memory record (memory_record unreadable): "
               "whether memory ran out is unknown.")


def prover_end_lines(body: Dict[str, Any]) -> List[str]:
    """A prover end's fields in words (``call_ran``, ``killed_by``, ``memory_record``); nothing
    for a body without them."""
    lines = []
    if body.get("call_ran") is False:
        lines.append(NOT_RAN_TEXT)
    if body.get("killed_by") == "signal_9":
        lines.append(KILLED_TEXT)
    if body.get("memory_record") == "unreadable":
        lines.append(UNREAD_TEXT)
    return lines


def scope_lines(body: Dict[str, Any], tools: "ToolNames") -> List[str]:
    """Which memory ran out (``memory_scope``) and the prover's last probe, in words, after a
    prover end's fields; nothing more for a body without a scope (another error, or an older
    server). A text that never ran gets no advice to change it."""
    scope = body.get("memory_scope")
    lines = prover_end_lines(body)
    if scope is None:
        return lines
    text = SCOPE_TEXT.get(str(scope), SCOPE_TEXT["unknown"])
    if body.get("call_ran") is False and scope in ("prover_cap", "unknown"):
        text = NOT_RAN_SCOPE.replace("{scope}", str(scope))
    return lines + [text.format(memory_status=tools.memory_status)] + [
        ln for ln in (probe_line(body),) if ln]


#: The memory facts of a timed-out answer (the server's ``memory/timeout_facts.py``).
TIMEOUT_FIELDS = ("memory_state", "heap_mb", "probe_age_s")
TIMEOUT_CRITICAL = (
    "The server's memory was critical when this call ended (memory_state critical): a slow run "
    "can be memory pressure, not the text. {memory_status} shows the memory now; whether and "
    "when to call again with a larger timeout is yours to decide (nothing repeats the call).")


def timeout_line(body: Dict[str, Any], memory_status: str) -> Optional[str]:
    """One line for a timed-out answer whose memory tier was critical when the call ended;
    None otherwise."""
    if body.get("retry") == "larger_timeout" and body.get("memory_state") == "critical":
        return TIMEOUT_CRITICAL.format(memory_status=memory_status)
    return None


#: Why the server would refuse a new session now (``admission.sessions.<field>.reason``).
REASON_TEXT = {
    "pool_full": "the pool is full",
    "host_floor": "the host itself is short of memory that others hold",
    "memory": ("memory is short now; a create would first close idle sessions with no lease, "
               "one at a time"),
}


def admission_lines(facts: Dict[str, Any]) -> List[str]:
    """``GET /api/v1/memory``'s ``admission`` in words, as facts: whether the server would admit
    a new session (per field) or a build on its reading now, and why not. No time to wait: the
    server checks again when the call comes."""
    lines: List[str] = []
    adm = facts.get("admission")
    if isinstance(adm, dict):
        parts = []
        sessions = adm.get("sessions") if isinstance(adm.get("sessions"), dict) else {}
        admit = [name for name, row in sorted(sessions.items())
                 if isinstance(row, dict) and row.get("admit")]
        if admit:
            parts.append(f"would admit a new session for {', '.join(admit)}")
        for name, row in sorted(sessions.items()):
            if isinstance(row, dict) and not row.get("admit"):
                why = REASON_TEXT.get(str(row.get("reason")), "")
                parts.append(f"would not admit a new session for {name}"
                             + (f" ({why})" if why else ""))
        build = adm.get("build")
        if isinstance(build, dict):
            parts.append(f"{'would' if build.get('admit') else 'would not'} admit a theory build")
        if parts:
            lines.append("Right now the server " + "; it ".join(parts) + ". It checks again "
                         "when the call comes, on a fresh reading. These facts are about a new "
                         "session or a build only: a call on a session you hold (a step, a load, "
                         "a fill job) is never refused for memory, except a Sledgehammer call, "
                         "which starts no solver while memory is critical (503 memory_pressure), "
                         "and no fact here says that its text fits in its prover's memory (a call "
                         "whose own prover reached its limit, memory_scope prover_cap, fails again "
                         "even with room).")
    return lines
