"""MCP-side translation of the server's memory FACTS into agent ADVICE
(plan §2.C; owner decision D4 — the server never words advice).

Inputs are the server's structured payloads: the 503 body (``error`` key,
plan §3.1/§3.1a), ``GET /api/v1/memory`` and the ``X-Memory-State`` header.
Outputs name THIS server's tools (``ToolNames``) and the agent's own sessions
by what they are for — never a session id, a lease, or a server URL.

Advice rules (plan §2.C B2), in order:
1. the agent holds sessions it is not using (scratch, or idle for at least
   ``idle_s``) → release them;
2. nothing to release but the server lists idle sessions of others → the server reclaims
   those itself;
3. repeated failures, builds in flight, other task groups holding the memory,
   or external pressure → stop and tell the user: the agent cannot free that.
A time to call again is named only when the server names one (``retry: after_seconds`` with
``retry_after_s``). Since owner decision M3 (2026-11-20) the memory answers say
``retry: unknown``: the server cannot tell whether a retry helps, so the advice gives the facts
and leaves the choice to the caller; nothing here (or anywhere in the MCP) repeats a call.
A step whose prover ran out of memory answers the memory 503 with ``state`` ``rolled_back``
(a document load: ``reset``) and a ``suspension``: the advice says what the call left and that
a memory error suspended the server's sessions. The first line follows ``state`` (re-audit
MCP3-2): ``discarded`` (the prover died after Poly/ML's out-of-store line: the session is gone;
the MCP drops it, so the next call starts a new one), ``kept`` (a fill POST's text stays
loaded; no job started), ``unknown``, and ``unchanged`` (nothing ran).

Which memory ran out (owner decision 3, Part B, 2026-11-21): the server's memory answers (the
503 ``memory_pressure`` of a step, chunk, load, ``enter_theory``, fill POST or big-step; 409
``bigstep_busy`` for its memory check; 409 ``heap_busy``) carry ``memory_scope``
(``prover_cap``: one prover reached its own ML heap limit while the server had room, so the
same text fails again; ``container``: the server as a whole ran out, so the call can work once
memory frees; ``unknown``), the failing prover's last probe (``heap_mb``, ``rss_mb``,
``probe_age_s``) and ``check`` (the server's memory endpoint). The MCP passes them through,
words the advice by scope, and names its own memory tool as ``check`` (never a server path).
``GET /api/v1/memory`` adds ``admission`` (would the server admit a new session per field, or a
build, now; with the headroom) and ``suspension``: the memory status tool shows them and names
them in its advice as facts. Nothing names a time to wait (no timer: the caller checks first).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .memory_facts import (  # noqa: F401  (SCOPE_TEXT, probe_line re-exported)
    SCOPE_FIELDS,
    SCOPE_TEXT,
    _when,
    admission_lines,
    probe_line,
    scope_lines,
)
from .registry import KIND_SCRATCH, KIND_THEORY, Entry, SessionRegistry

MEMORY_PRESSURE = "memory_pressure"
TIERS = ("ok", "warning", "critical")


@dataclass(frozen=True)
class ToolNames:
    """How THIS MCP server names the actions the advice refers to."""

    release_idle: str
    close: str
    list_sessions: str
    memory_status: str
    reopen: str


def parse_http_error(exc: BaseException) -> Dict[str, Any]:
    """Status, the server's ``error`` key, detail, the JSON body and the
    retry hint of an ``httpx.HTTPStatusError`` (anything else: status None)."""
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    body: Any = {}
    if resp is not None:
        try:
            body = resp.json()
        except Exception:  # pylint: disable=broad-exception-caught
            body = {}
    if not isinstance(body, dict):
        body = {"detail": body}
    retry: Any = body.get("retry_after_s")
    if retry is None and resp is not None:
        retry = resp.headers.get("Retry-After")
    try:
        retry_s: Optional[int] = int(retry) if retry is not None else None
    except (TypeError, ValueError):
        retry_s = None
    return {
        "status": status,
        "error": body.get("error"),
        # never str(exc): it names the server's URL and the session id (caller-reporting M3)
        "detail": body.get("detail") or (f"HTTP {status}" if status else str(exc)),
        "body": body,
        "retry_after_s": retry_s,
    }


# What an agent should do for each `retry` word of a server failure (the caller contract).
RETRY_ADVICE = {
    "safe": "You can repeat the call as it is.",
    "after_seconds": "Repeat the call after {s}.",
    "larger_timeout": "Repeat the call with a larger timeout.",
    "change_input": "The same input fails again: change it before calling again.",
    "new_session": "This session is gone: {reopen}.",
    "check_state": ("The call may still have run: read the session's state (the proof state or "
                    "the source) before repeating anything that changes the document."),
    "never": "No retry can help: do not repeat this call.",
    "unknown": ("The server cannot tell whether a retry helps, and nothing repeats the call for "
                "you: decide from the facts in this answer whether and when to call again "
                "({memory_status} shows the memory now)."),
}
# What the call left (the `state` word), said before the retry advice.
STATE_TEXT = {
    "unchanged": "Nothing ran; the session is as it was.",
    "rolled_back": "The call ran and was rolled back; the session is as before it.",
    "reset": "The session's document was reset; it is empty now.",
    "kept": "The call's text was kept in the session.",
    "discarded": "The session was discarded.",
    "unknown": "What the call left in the session is unknown.",
}
CONTRACT_FIELDS = ("error", "detail", "state", "retry", "retry_after_s")


def _wait(seconds: Any) -> str:
    """``after_seconds`` without a number (no server sends one) names no invented time."""
    try:
        return f"{float(seconds):g} s" if seconds else "a short wait"
    except (TypeError, ValueError):
        return "a short wait"


def retry_line(body: Dict[str, Any], retry_after_s: Any, tools: "ToolNames") -> Optional[str]:
    """The state the call left and the advice for its ``retry`` word, in one line."""
    advice = RETRY_ADVICE.get(str(body.get("retry")))
    if not advice:
        return None
    line = advice.format(s=_wait(retry_after_s), reopen=tools.reopen,
                         memory_status=tools.memory_status)
    state = STATE_TEXT.get(str(body.get("state")))
    return f"{state} {line}" if state else line


def contract_answer(info: Dict[str, Any], tools: "ToolNames") -> Dict[str, Any]:
    """The agent-facing form of a failure that carries the server's contract fields: the word,
    why, the state left, the retry and its advice; other fields of the body (findings, uncovered
    imports, a lost session's fill job, a memory answer's scope and probe) pass through
    (caller-reporting M1-M3); ``check`` names the MCP's own memory tool."""
    body = info["body"]
    out = {k: body.get(k) for k in CONTRACT_FIELDS if body.get(k) is not None}
    out.update({k: v for k, v in body.items() if k not in out and k != "detail"})
    out["detail"] = info["detail"]
    if "check" in body:
        out["check"] = tools.memory_status
    lines = [ln for ln in (retry_line(body, info["retry_after_s"], tools),) if ln]
    lines += scope_lines(body, tools)
    if lines:
        out["advice"] = lines
    return out


def suspension_line(suspension: Any) -> Optional[str]:
    """What a memory error's suspension means for the caller (owner decision M3)."""
    if not isinstance(suspension, dict):
        return None
    cause = f" Its cause: {suspension['cause']}." if suspension.get("cause") else ""
    return (f"A memory error suspended every session of the prover server at "
            f"{_when(suspension.get('since'))}.{cause} Their fill jobs were cancelled and runs "
            f"kept in the background were reset. While the memory stays critical, a call that "
            f"adds text is refused; the first such call after it drops below critical runs and "
            f"ends that session's suspension.")


CALL_STATE_LINES = {
    "rolled_back": ("Isabelle ran out of memory on this call: it was rolled back, so the "
                    "session is as before the call."),
    "reset": ("Isabelle ran out of memory on this call: the session's document was reset, so "
              "it is empty now (the next load starts from nothing)."),
    "discarded": ("Isabelle ran out of memory on this call and its prover died: the session is "
                  "gone, with everything it held, and the MCP dropped it, so your next call "
                  "starts on a new session ({reopen})."),
    "kept": ("This call's text stays loaded in the session, and nothing more ran on it (a fill "
             "call started no job)."),
    "unknown": ("What this call left in the session is unknown: read the session's state (its "
                "source or proof state) before you repeat anything that changes the document."),
}


def call_state_line(facts: Dict[str, Any], state: str, tools: "ToolNames") -> str:
    """The first line of a memory answer: what the call left, by its ``state`` word (re-audit
    MCP3-2: ``discarded`` and ``kept`` used to read "Nothing ran")."""
    line = CALL_STATE_LINES.get(state)
    if line:
        return line.format(reopen=tools.reopen)
    if state == "unchanged":
        return ("Nothing ran: this session is suspended after a memory error."
                if facts.get("suspension") else
                "Nothing ran: the server admitted nothing under this memory pressure.")
    return STATE_TEXT.get(state) or f"The call left the session in state {state!r}."


def others_summary(facts: Dict[str, Any], owned_ids: set[str]) -> Dict[str, Any]:
    """What the agent does NOT own, aggregated (per task group, builds,
    external pressure) — the material for the "tell the user" message.
    Rows without an attributed size yet (``rss_mb`` None: no sweep has
    sampled them) are counted as ``unmeasured``, never as 0 MB."""
    rows = list(facts.get("evictable") or []) + list(facts.get("leased") or [])
    others = [r for r in rows if str(r.get("session_id")) not in owned_ids]
    builds = facts.get("builds_in_flight") or {}
    measured = [r for r in others if r.get("rss_mb") is not None]
    return {
        "sessions": len(others),
        "rss_mb": round(sum(float(r.get("rss_mb") or 0.0) for r in measured), 1),
        "unmeasured": len(others) - len(measured),
        "sledgehammer_mb": round(
            sum(float(r.get("sledgehammer_mb") or 0.0) for r in others), 1
        ),
        "task_groups": sorted(
            {str(r["task_group"]) for r in others if r.get("task_group")}
        ),
        "builds_in_flight": int(sum(int(v) for v in builds.values())) if builds else 0,
        "external_pressure": facts.get("external_pressure"),
    }


def _releasable(owned: List[Entry], idle_s: float, now: Optional[float]) -> List[Entry]:
    """Sessions the agent can give up without losing work: scratch sessions
    always, bindings/batch items idle for ``idle_s``. NEVER the stepwise
    theory session — idle there means the model was thinking, and closing it
    discards the live proof state (review d2bc679 S2)."""
    return [
        e
        for e in owned
        if e.kind != KIND_THEORY and (e.kind == KIND_SCRATCH or e.idle_s(now) >= idle_s)
    ]


def _theory_note(owned: List[Entry], tools: ToolNames) -> Optional[str]:
    if any(e.kind == KIND_THEORY for e in owned):
        return (
            f"Your current theory session is yours to keep: finish it, or {tools.close} "
            f"if you no longer need it."
        )
    return None


def _others_text(others: Dict[str, Any]) -> str:
    parts = []
    if others["sessions"]:
        groups = (
            f" in task group(s) {', '.join(others['task_groups'])}"
            if others["task_groups"]
            else ""
        )
        unmeasured = int(others.get("unmeasured") or 0)
        if unmeasured and not others["rss_mb"]:
            amount = "memory not yet measured"
        elif unmeasured:
            amount = f">= {others['rss_mb']} MB measured, {unmeasured} not yet measured"
        else:
            amount = f"~{others['rss_mb']} MB"
        sh = float(others.get("sledgehammer_mb") or 0.0)
        if sh:
            amount += f" plus ~{sh} MB of running sledgehammers"
        parts.append(
            f"{others['sessions']} session(s) of other clients{groups} hold {amount}"
        )
    if others["builds_in_flight"]:
        parts.append(f"{others['builds_in_flight']} theory build(s) are running")
    if others["external_pressure"]:
        parts.append("memory pressure comes from outside the prover server")
    return "; ".join(parts) if parts else "the prover server is out of memory"


def advise(  # pylint: disable=too-many-arguments
    facts: Dict[str, Any],
    owned: List[Entry],
    *,
    tools: ToolNames,
    failures: int = 0,
    idle_s: float = 120.0,
    now: Optional[float] = None,
) -> List[str]:
    """Ordered advice lines for a memory refusal (see the module docstring). A time to call
    again only when the server names one (``after_seconds``, or facts with no ``retry`` word
    and a ``retry_after_s``); with ``retry: unknown`` the choice is the caller's."""
    retry_word = facts.get("retry")
    seconds = facts.get("retry_after_s") if retry_word in (None, "after_seconds") else None
    retry = int(seconds) if seconds else None
    releasable = _releasable(owned, idle_s, now)
    others = others_summary(facts, {e.session_id for e in owned})
    advice: List[str] = []
    if releasable:
        names = ", ".join(e.describe(now) for e in releasable[:5])
        then = (f"then retry in {retry} s" if retry
                else "then decide whether to call again")
        advice.append(
            f"Release the {len(releasable)} session(s) you hold but are not using "
            f"({names}): call {tools.release_idle}, {then}."
        )
    elif facts.get("evictable"):
        then = (f" — retry in {retry} s" if retry
                else "; whether and when to call again is yours to decide")
        advice.append(
            f"You hold nothing idle; the server will reclaim {len(facts['evictable'])} idle "
            f"session(s) of other clients itself{then}."
        )
    note = _theory_note(owned, tools)
    if note:
        advice.append(note)
    if not any(a.startswith(("Release", "You hold")) for a in advice):
        first = (f"Retry in {retry} s" if retry else
                 "The server cannot tell whether a retry helps: whether and when to call "
                 "again is yours to decide")
        advice.append(
            f"{first}; if it keeps failing, tell the user the prover server "
            f"is out of memory ({tools.memory_status} shows the numbers)."
        )
    escalate = (
        failures >= 2
        or bool(others["external_pressure"])
        or (not releasable and (others["builds_in_flight"] or others["sessions"]))
    )
    if escalate:
        advice.append(
            "If it still fails, stop and tell the user: "
            + _others_text(others)
            + " — this agent cannot free that memory."
        )
    return advice


def translate_http_error(  # pylint: disable=too-many-arguments
    exc: BaseException,
    registry: SessionRegistry,
    owner: Any,
    *,
    tools: ToolNames,
    idle_s: float = 120.0,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """The agent-facing result for a failed server call (plan §3.3)."""
    info = parse_http_error(exc)
    status, error, retry = info["status"], info["error"], info["retry_after_s"]
    if status == 503 and error == MEMORY_PRESSURE:
        return memory_answer(info, registry, owner, tools=tools, idle_s=idle_s, now=now)
    if status == 503 and error == "gateway_unavailable":
        out = {k: info["body"][k] for k in ("state", "retry") if k in info["body"]}
        out.update(error="server_recovering", detail=info["detail"], advice=[
            f"The prover server is restarting its gateway; retry in {_wait(retry)}."])
        if retry:
            out["retry_after_s"] = retry
        return out
    if isinstance(info["body"].get("retry"), str):  # the caller contract (503s too: M3)
        out = contract_answer(info, tools)
        if error == "pool_full":
            out["advice"] = [f"Every prover session is busy or held; release what you no "
                             f"longer need ({tools.release_idle})."] + out.get("advice", [])
        return out
    if status == 503:
        then = f" and retry in {retry} s" if retry else ""
        out = {
            "error": "pool_full",
            "detail": info["detail"],
            "advice": [
                f"Every prover session is busy or held; release what you no longer "
                f"need ({tools.release_idle}){then}."
            ],
        }
        if retry:
            out["retry_after_s"] = retry
        return out
    if status == 409:
        return {
            "error": "busy",
            "advice": [
                "The session is still running a previous command; wait for it, "
                "then retry."
            ],
        }
    if status in (404, 410):
        return {
            "error": "session_gone",
            "detail": info["detail"],
            "advice": [
                "The session was closed or evicted (idle timeout, lease expiry, "
                f"memory, or a dead prover): {tools.reopen}."
            ],
        }
    return {
        "error": f"http_{status}" if status else type(exc).__name__,
        "detail": info["detail"],
    }


def memory_answer(  # pylint: disable=too-many-arguments
    info: Dict[str, Any],
    registry: SessionRegistry,
    owner: Any,
    *,
    tools: ToolNames,
    idle_s: float = 120.0,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """The agent-facing form of a memory 503: the server's contract fields (``state`` is what
    the call left, ``memory_state`` the tier), its ``suspension``, the facts, the caller's own
    sessions and what others hold, and the advice; the streak of memory failures in a row. A
    body of an older server, whose ``state`` was the tier, says ``unchanged`` (it admitted
    nothing)."""
    facts = info["body"]
    failures = registry.note_memory_failure(owner)
    registry.merge(list(facts.get("leased") or []) + list(facts.get("evictable") or []))
    owned = registry.owned(owner)
    tier, state = facts.get("memory_state"), facts.get("state")
    if tier is None and state in TIERS:
        tier, state = state, "unchanged"
    state = state or "unchanged"
    retry = facts.get("retry")
    seconds = info["retry_after_s"] if retry in (None, "after_seconds") else None
    memory = facts.get("memory") or {}
    lines = [call_state_line(facts, state, tools)]
    lines += [ln for ln in (suspension_line(facts.get("suspension")),) if ln]
    lines += scope_lines(facts, tools)
    if facts.get("memory_scope") != "prover_cap":  # releasing sessions frees no prover's own cap
        lines += advise({**facts, "retry_after_s": seconds}, owned, tools=tools,
                        failures=failures, idle_s=idle_s, now=now)
    out: Dict[str, Any] = {
        "error": MEMORY_PRESSURE,
        "detail": info["detail"],
        "state": state,
        "retry": retry,
        "memory_state": tier,
        "memory": {k: memory.get(k, facts.get(k))
                   for k in ("used_mb", "limit_mb", "available_mb", "pressure_pct")},
        "your_sessions": [e.to_agent(now) for e in owned],
        "others": others_summary(facts, {e.session_id for e in owned}),
        "advice": lines,
        "failures_in_a_row": failures,
    }
    for key in ("suspension", "note"):
        if facts.get(key) is not None:
            out[key] = facts[key]
    out.update({k: facts[k] for k in SCOPE_FIELDS if k in facts})  # a null probe passes too
    if "check" in facts:  # the server's memory endpoint: the agent calls the MCP's own tool
        out["check"] = tools.memory_status
    if seconds:
        out["retry_after_s"] = seconds
    return out


def memory_status_answer(  # pylint: disable=too-many-arguments
    facts: Dict[str, Any],
    owned: List[Entry],
    *,
    tools: ToolNames,
    idle_s: float = 120.0,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """The memory status tool's answer from ``GET /api/v1/memory`` (both MCP servers): the
    tier, the numbers, the caller's sessions and what others hold, the server's ``admission``
    and ``suspension`` facts, and the advice: the release advice while memory is tight, and
    the admission and suspension facts in words whenever the server gives them."""
    state = facts.get("state")
    memory = facts.get("memory") or {}
    advice = (advise(facts, owned, tools=tools, idle_s=idle_s, now=now)
              if state in ("warning", "critical") else [])
    out: Dict[str, Any] = {
        "state": state,
        "memory": {k: memory.get(k)
                   for k in ("used_mb", "limit_mb", "available_mb", "pressure_pct")},
        "your_sessions": [e.to_agent(now) for e in owned],
        "others": others_summary(facts, {e.session_id for e in owned}),
        "advice": advice + admission_lines(facts),
    }
    for key in ("admission", "suspension"):
        if facts.get(key) is not None:
            out[key] = facts[key]
    return out


def reminder(  # pylint: disable=too-many-arguments
    state: Optional[str],
    owned: List[Entry],
    *,
    tools: ToolNames,
    idle_s: float = 120.0,
    now: Optional[float] = None,
    pressure_pct: Optional[float] = None,
) -> Optional[str]:
    """The reminder appended to tool results while ``X-Memory-State`` is
    warning / critical (owner decision D3: remind, never evict)."""
    if state not in ("warning", "critical"):
        return None
    pct = f", {pressure_pct}% used" if pressure_pct is not None else ""
    idle = _releasable(owned, idle_s, now)
    if idle:
        names = ", ".join(e.describe(now) for e in idle[:5])
        body = (
            f"you hold {len(idle)} idle session(s) ({names}). Release what you no longer "
            f"need: {tools.release_idle} or {tools.close}."
        )
    elif owned:
        body = (
            f"you hold {len(owned)} session(s), none releasable. Finish or close the "
            f"work you no longer need ({tools.close})."
        )
    else:
        body = "you hold no sessions; other clients or builds are using the memory."
    if state == "critical":
        body += " Release now or expect memory failures."
    return f"MEMORY REMINDER ({state}{pct}): {body}"


def with_reminder(out: Any, note: str) -> Any:
    """Attach the reminder to a tool result: JSON objects get a
    ``memory_reminder`` key, anything else gets the note appended."""
    if not isinstance(out, str):
        return out
    try:
        obj = json.loads(out)
    except ValueError:
        return out + "\n\n" + note
    if isinstance(obj, dict):
        obj["memory_reminder"] = note
        return json.dumps(obj, default=str)
    return out + "\n\n" + note
