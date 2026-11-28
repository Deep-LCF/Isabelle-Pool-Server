"""The server's memory facts in words, for both MCP servers.

- ``scope_lines``: which memory ran out (``memory_scope``: ``prover_cap``, ``container`` or
  ``unknown``) and the failing prover's last probe (``heap_mb``, ``rss_mb``, ``probe_age_s``) of a
  memory answer: the 503 ``memory_pressure`` of a step, chunk, load, ``enter_theory``, fill POST
  or big-step, 409 ``bigstep_busy`` for its memory check, 409 ``heap_busy``; ``gateway`` is on a
  fill job's body only (its gateway ran out of memory: a gateway's end is a 404 on every route);
  before them, a dead prover's fields in words (``prover_end_lines``), on the memory 503, the 404
  ``session_gone`` and the 200 ``prover_died`` alike, and a theory build's kill (503
  ``build_killed``: no session, so the fields are said of the build). No line claims memory for a
  kill by signal 9 that the kernel's OOM-kill count does not show.
- ``admission_lines``: ``GET /api/v1/memory``'s ``admission`` (would the server admit a new
  session per field, or a build, on its reading now, and why not). ``admission`` is about a new session or
  a build only; a call on a session the caller holds is never refused for memory, except a
  Sledgehammer call, which starts no solver while memory is critical (503 ``memory_pressure``),
  and no fact promises that the call's text fits in memory.

- ``timeout_line``: a timed-out answer (``retry: larger_timeout``) carries the memory tier when
  the call ended (``memory_state``) and the prover's latest heap (``heap_mb``, ``probe_age_s``):
  one line when the tier was critical (a slow run can be memory pressure, not the text). The
  call is never repeated.

Facts only: no line names a time to wait (no timer; the caller reads the memory check first),
and none names a server path (the agent calls the MCP's tools).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:  # pragma: no cover
    from .memory_advice import ToolNames


SCOPE_FIELDS = ("memory_scope", "heap_mb", "rss_mb", "probe_age_s")
SCOPE_TEXT = {
    "prover_cap": ("This call's prover reached its own memory limit (its ML heap cap) while the "
                   "server had memory to spare (memory_scope prover_cap): the same text will fail "
                   "again, also once memory frees, so change it or split it (smaller steps, one "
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


#: The fields of a prover's end (the server's ``prover_judge.Verdict.fields``): on every answer of
#: a dead prover, the next call's 404 included.
PROVER_END_FIELDS = ("killed_by", "gateway_killed_by", "memory_cause", "memory_record",
                     "call_ran")
NOT_RAN_TEXT = ("Nothing of this call ran (call_ran false): the session's prover had already ended "
                "before it, running what the session held before this call; this call's own text "
                "never ran.")
#: A kill by signal 9 by its ``memory_cause``, for the session's prover and for the gateway.
KILLED_TEXT = {
    "unknown": ("{who} was killed by signal 9 ({field} signal_9). The kernel's OOM-kill count did "
                "not rise since it was last seen alive, or could not be read (memory_cause "
                "unknown), so the server cannot tell who sent the signal, nor whether memory was "
                "the cause."),
    "kernel_oom_kill": ("{who} was killed by signal 9 ({field} signal_9) while the kernel's "
                        "OOM-kill count rose (memory_cause kernel_oom_kill): most likely the "
                        "kernel's OOM killer. The count is container-wide, so it names the "
                        "container, not this process alone."),
    "poly_ml_out_of_store": ("{who} printed Poly/ML's out-of-store record during the call that "
                             "found its end and was then killed by signal 9 ({field} signal_9; "
                             "memory_cause poly_ml_out_of_store): it ran out of memory by its own "
                             "record."),
}
PROVER_WHO = "The session's prover"
GATEWAY_WHO = ("The prover server's gateway JVM (it holds every session; all of them ended, this "
               "one included)")
GATEWAY_OOM_TEXT = ("The prover server's gateway JVM ran out of memory by its own record "
                    "(memory_cause gateway_out_of_memory): every session on it ended, this one "
                    "included.")
UNREAD_TEXT = ("The server could not read the prover's memory record (memory_record unreadable): "
               "whether memory ran out is unknown.")
#: ``memory_cause: unknown`` with no kill (a reset's new prover that did not start): no kill and
#: no sender is claimed.
UNKNOWN_CAUSE_TEXT = ("The server cannot tell whether memory caused this end (memory_cause "
                      "unknown); the answer's detail says what its records show.")
#: The scope's words for a memory death found before the call ran (``call_ran`` false): said of
#: the text the prover ran then (a kept run of an earlier load, for example), never of this one.
NOT_RAN_SCOPE = {
    "prover_cap": ("The prover reached its own memory limit (its ML heap cap) while it ran what "
                   "the session held before this call, while the server had memory to spare "
                   "(memory_scope prover_cap): that text fails again the same way, also once "
                   "memory frees, so change it or split it before you load it again."),
    "unknown": ("The server cannot tell which memory ran out (memory_scope unknown) while the "
                "prover ran what the session held before this call. {memory_status} shows the "
                "memory now; if that text fails again while memory is not tight, change it or "
                "split it."),
}


#: A theory build killed by signal 9 whose sender the server cannot tell (503 ``build_killed``,
#: ``killed_by: signal_9``, ``memory_cause: unknown``): its fields said of the build.
BUILD_KILLED = "build_killed"
BUILD_KILLED_TEXT = ("The theory build was killed by signal 9 before it finished (killed_by "
                     "signal_9): nothing was verified, and this is no verdict on the text. The "
                     "kernel's OOM-kill count did not rise while the build ran, or could not be "
                     "read (memory_cause unknown), so the server cannot tell who sent the signal "
                     "(the kernel's OOM killer, an operator, another program), nor whether memory "
                     "was the cause.")


def prover_end_lines(body: Dict[str, Any]) -> List[str]:
    """A prover end's fields in words (``call_ran``, ``killed_by``, ``gateway_killed_by``,
    ``memory_cause``, ``memory_record``); a theory build's kill in its own words; nothing for a
    body without them."""
    if body.get("error") == BUILD_KILLED:  # a build has no session and no session's prover
        return [BUILD_KILLED_TEXT]
    lines = []
    if body.get("call_ran") is False:
        lines.append(NOT_RAN_TEXT)
    cause = str(body.get("memory_cause"))
    kills = [(f, who) for f, who in (("killed_by", PROVER_WHO), ("gateway_killed_by", GATEWAY_WHO))
             if body.get(f) == "signal_9"]
    for field, who in kills:
        lines.append(KILLED_TEXT.get(cause, KILLED_TEXT["unknown"]).format(who=who, field=field))
    if cause == "unknown" and not kills:
        lines.append(UNKNOWN_CAUSE_TEXT)
    if cause == "gateway_out_of_memory":
        lines.append(GATEWAY_OOM_TEXT)
    if body.get("memory_record") == "unreadable":
        lines.append(UNREAD_TEXT)
    return lines


def scope_lines(body: Dict[str, Any], tools: "ToolNames") -> List[str]:
    """A prover end's fields in words, then which memory ran out (``memory_scope``) and the
    prover's last probe; nothing more for a body without a scope (another error, or an older
    server). A memory death found before the call ran gets its scope's advice said of the text
    that ran then."""
    scope = body.get("memory_scope")
    lines = prover_end_lines(body)
    if scope is None:
        return lines
    text = SCOPE_TEXT.get(str(scope), SCOPE_TEXT["unknown"])
    if body.get("call_ran") is False and scope in NOT_RAN_SCOPE:
        text = NOT_RAN_SCOPE[str(scope)]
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
