"""Wait for the server's word, then try once (owner, 2026-11-21, decision 3, the reviewer's M6;
``BUILDER_BRIEF_ROUND2_FIXES.md`` B6).

When memory is short, no timer says when a call will work again. So a harness that wants to
try a refused or failed call again first reads ``GET /api/v1/memory`` until the server says it
would admit the call, and then tries **once**. The read is a poll of the facts, not a retry of
the call: it runs every ``ADMIT_POLL_S`` seconds for at most ``ADMIT_MAX_S`` seconds, and a bound
reached is recorded as such (the call is then not tried). Users: memscale's E3 recovery (a new
session: ``admission.sessions[<field>].admit``) and T6's larger-budget advance (a step on the
file's own session: ``step_admits``; a step is never refused for memory, so it admits whenever
the server gives the facts).

The facts (``GET /api/v1/memory``, main builder, rounds 4 and 5): ``admission: {enforced,
sessions: {<field>: {admit, reason}}, build: {admit}}`` and the session rows (``sessions``,
``leased``, ``evictable``). Since the memory round (2026-11-25) a memory error answers its own
call only: no session is ever suspended, so no row says ``suspended``.

No word, no try (owner, 2026-11-23, Q6 (ii) (a)): an IPS server whose ``GET /api/v1/memory``
has no ``admission`` is older than these facts, a wrong setup. ``require_facts`` refuses it
before a measurement starts (T6's cell, memscale's E3; the MCP-comparison preflight refuses an
arbiter without them), and a gate that still meets such facts says ``no_admission_facts`` and
does not try. A system with no memory endpoint by design (PIDE, I/Q, the Isabelle MCP) gets one
try, recorded ``ungated``."""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

#: How often the facts are read while waiting (s).
ADMIT_POLL_S = 5.0
#: The longest wait for the server's word (s); reached, the call is not tried.
ADMIT_MAX_S = 600.0
#: The server's default field (``ISABELLE_DEFAULT_FIELD``'s default). Its admission row stands
#: for a heap that has no row of its own: the server lists the default field's row and the
#: field asked for (``?field=``), and every row reads the same reading (re-audit EVAL3-4).
SERVER_DEFAULT_FIELD = "HOL"

Facts = Dict[str, Any]


def _admit_row(rows: Any, key: str) -> Optional[bool]:
    row = rows.get(key) if isinstance(rows, dict) else None
    return bool(row["admit"]) if isinstance(row, dict) and "admit" in row else None


def session_fact(facts: Facts, field: str) -> Tuple[Optional[bool], Optional[str]]:
    """Would the server admit a new session of ``field`` now, and which fact says so.

    ``admission.sessions[field]`` is read from the server's reading alone (the memory round,
    design (B)): the pool size and the reading, with no close counted, so at critical it says
    ``False`` where a create, which runs the relief first, may then be admitted. A heap with no row
    is not "no facts" (re-audit EVAL3-4): the default field's row answers for it, else the
    build's row, and the fact's name says which. (None, None): no ``admission`` at all, a
    server older than these facts."""
    adm = facts.get("admission")
    if not isinstance(adm, dict):
        return None, None
    rows = adm.get("sessions")
    word = _admit_row(rows, field)
    if word is not None:
        return word, f"admission.sessions.{field}"
    word = _admit_row(rows, SERVER_DEFAULT_FIELD)
    if word is not None:
        return word, (f"admission.sessions.{SERVER_DEFAULT_FIELD} (the default field's row: the "
                      f"server has no row for {field})")
    word = _admit_row(adm, "build")
    if word is not None:
        return word, (f"admission.build (the server has no row for {field} nor for the default "
                      f"field {SERVER_DEFAULT_FIELD})")
    return None, None


def session_admits(facts: Facts, field: str) -> Optional[bool]:
    """Would the server admit a new session of ``field`` now? (``session_fact``) None: no
    admission facts."""
    return session_fact(facts, field)[0]


def step_admits(facts: Facts, session_id: str) -> Optional[bool]:
    """Would the server run a step on ``session_id`` now? The server's rule for a step on a
    session the caller holds: no memory check (the memory round, sub-decision ①: a memory error
    answers its own call only, so no session is ever suspended; only a Sledgehammer call, which
    T6 does not make, is refused at critical). True whenever the server gives
    its memory facts (``admission`` and the ``sessions`` list); a session missing from the rows
    is not in the pool (its step answers 404). None: a server without these facts."""
    del session_id  # no per-session rule: kept for the callers' signature
    adm = facts.get("admission")
    if not isinstance(adm, dict) or not isinstance(facts.get("sessions"), list):
        return None
    return True


class FactsRefused(Exception):
    """The IPS server gives no memory facts (``require_facts``): the measurement does not start."""


def facts_refusal(facts: Any) -> Optional[str]:
    """Why a gated measurement must not run against this IPS server; None when its
    ``GET /api/v1/memory`` carries ``admission`` (round 4 and later)."""
    if not isinstance(facts, dict) or set(facts) == {"error"}:
        err = facts.get("error") if isinstance(facts, dict) else facts
        return (f"GET /api/v1/memory gave no facts ({str(err)[:200]}): no gated call could "
                f"wait for the server's word")
    if not isinstance(facts.get("admission"), dict):
        return ("GET /api/v1/memory has no `admission`: the server is older than the memory "
                "facts (round 4), so no gated call could wait for its word; a wrong setup "
                "(owner, 2026-11-23, Q6 (ii) (a)). Point the harness at a current server.")
    return None


async def require_facts(read_facts: Optional[Callable[[], Awaitable[Facts]]]) -> Dict[str, Any]:
    """The check before a gated measurement: ``gate: ungated`` for a system with no memory
    endpoint (each gated call is tried once, recorded ``ungated``); ``gate: gated`` for an IPS
    server with the facts; ``FactsRefused`` for one without them, or whose facts cannot be
    read. One read, never a retry."""
    if read_facts is None:
        return {"gate": "ungated", "why": "no memory endpoint by design: each gated call is "
                                          "tried once, with no word from the server"}
    try:
        facts: Any = await read_facts()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        facts = {"error": f"{type(exc).__name__}: {exc}"}
    why = facts_refusal(facts)
    if why is not None:
        raise FactsRefused(why)
    return {"gate": "gated", "state": facts.get("state"),
            "enforced": facts["admission"].get("enforced")}


@dataclass
class Gate:
    """What the wait saw: ``decision`` is ``admitted``, ``bound_reached`` (not tried),
    ``no_admission_facts`` (an IPS server with no word: not tried; ``require_facts`` refuses
    such a server first) or ``ungated`` (a system with no memory endpoint: tried once)."""

    decision: str
    waited_s: float
    polls: int
    read_errors: int
    poll_s: float
    max_s: float
    last: Optional[Facts] = None  # the last facts read: tier and admission
    fact: Optional[str] = None  # which fact the last read was judged by (``which``)

    @property
    def try_call(self) -> bool:
        """Try the call (once) on the server's word, or ungated; never with no word from an
        IPS server (bound reached, or no facts)."""
        return self.decision in ("admitted", "ungated")

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _last(facts: Facts) -> Facts:
    return {k: facts.get(k) for k in ("state", "admission")}


async def wait_until_admitted(
    read_facts: Optional[Callable[[], Awaitable[Facts]]],
    admits: Callable[[Facts], Optional[bool]],
    *,
    poll_s: float = ADMIT_POLL_S,
    max_s: float = ADMIT_MAX_S,
    sleep: Optional[Callable[[float], Awaitable[Any]]] = None,
    clock: Callable[[], float] = time.monotonic,
    which: Optional[Callable[[Facts], Optional[str]]] = None,
) -> Gate:
    """Read the facts until ``admits`` says yes, at most ``max_s`` seconds, one read every
    ``poll_s`` seconds. A read that fails (or answers ``{"error": …}``) counts in
    ``read_errors`` and the wait goes on. ``read_facts`` None: ``ungated`` at once.
    ``which`` names the fact each read was judged by (``Gate.fact``, the last one)."""
    sleep = sleep or asyncio.sleep
    t0 = clock()
    polls = errors = 0
    last: Optional[Facts] = None
    fact: Optional[str] = None

    def gate(decision: str) -> Gate:
        return Gate(decision, round(clock() - t0, 3), polls, errors, poll_s, max_s, last, fact)

    if read_facts is None:
        return gate("ungated")
    while True:
        facts: Any = None
        try:
            facts = await read_facts()
        except Exception:  # pylint: disable=broad-exception-caught
            facts = None
        if not isinstance(facts, dict) or set(facts) == {"error"}:  # a failed read
            errors += 1
        else:
            polls += 1
            last = _last(facts)
            fact = which(facts) if which is not None else None
            verdict = admits(facts)
            if verdict is None:
                return gate("no_admission_facts")
            if verdict:
                return gate("admitted")
        waited = clock() - t0
        if waited >= max_s:
            return gate("bound_reached")
        await sleep(min(poll_s, max(0.0, max_s - waited)))
