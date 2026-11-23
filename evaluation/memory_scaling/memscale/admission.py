"""Wait for the server's word, then try once (owner, 2026-11-21, decision 3, the reviewer's M6;
``BUILDER_BRIEF_ROUND2_FIXES.md`` B6).

When memory is short, no timer says when a call will work again. So a harness that wants to
try a refused or failed call again first reads ``GET /api/v1/memory`` until the server says it
would admit the call, and then tries **once**. The read is a poll of the facts, not a retry of
the call: it runs every ``ADMIT_POLL_S`` seconds for at most ``ADMIT_MAX_S`` seconds, and a bound
reached is recorded as such (the call is then not tried). Users: memscale's E3 recovery (a new
session: ``admission.sessions[<field>].admit``) and T6's larger-budget advance (a step on the
file's own session: ``step_admits``, the session's own ``suspended`` and the tier).

The facts (``GET /api/v1/memory``, main builder, rounds 4 and 5): ``admission: {enforced,
sessions: {<field>: {admit, headroom_mb}}, build: {admit, headroom_mb}}``, ``suspension: {active,
since, cause, sessions_marked}`` (server-wide, a summary: never a gate), and ``suspended`` in each
session row (``sessions``, ``leased``, ``evictable``). A server without them (older than round
4) gives no word: the gate then says ``no_admission_facts`` and the caller tries once at once, as
before."""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass
from typing import Any, Awaitable, Callable, Dict, Optional

#: How often the facts are read while waiting (s).
ADMIT_POLL_S = 5.0
#: The longest wait for the server's word (s); reached, the call is not tried.
ADMIT_MAX_S = 600.0

Facts = Dict[str, Any]


def session_admits(facts: Facts, field: str) -> Optional[bool]:
    """Would the server admit a new session of ``field`` now? None: no such fact."""
    adm = facts.get("admission")
    row = (adm.get("sessions") or {}).get(field) if isinstance(adm, dict) else None
    if not isinstance(row, dict) or "admit" not in row:
        return None
    return bool(row["admit"])


def _session_row(facts: Facts, session_id: str) -> Optional[Dict[str, Any]]:
    """The session's own row: ``sessions`` (every pool session), else the capped ``leased`` /
    ``evictable`` rows (which carry ``suspended`` too since round 5, B6)."""
    for key in ("sessions", "leased", "evictable"):
        for row in facts.get(key) or []:
            if isinstance(row, dict) and row.get("session_id") == session_id:
                return row
    return None


def step_admits(facts: Facts, session_id: str) -> Optional[bool]:
    """Would the server run a step on ``session_id`` now? The server's own rule for that
    session's next call (``memory_suspension.admit``; re-audit EVAL3-1): a session whose own row
    says ``suspended`` refuses a call that adds text while the tier (``state``) is ``critical``,
    and below critical the call runs (and ends the mark); a session not marked has no memory
    check on a step. So False only for ``suspended`` at ``critical``. The server-wide
    ``suspension.active`` is never read: another session's mark says nothing about this one.
    With memory management off (``admission.enforced`` false) there is no suspension. A session
    missing from the rows is not in the pool: no suspension holds it (its step answers 404).
    None: a server without these facts (no ``admission``, no ``sessions`` list, or rows without
    ``suspended``)."""
    adm = facts.get("admission")
    if not isinstance(adm, dict) or not isinstance(facts.get("sessions"), list):
        return None
    if adm.get("enforced") is False:
        return True
    row = _session_row(facts, session_id)
    if row is None:
        return True
    if "suspended" not in row:
        return None
    return not (bool(row["suspended"]) and facts.get("state") == "critical")


@dataclass
class Gate:
    """What the wait saw: ``decision`` is ``admitted``, ``no_admission_facts`` (the server gives
    no word), ``no_endpoint`` (the client cannot read the facts) or ``bound_reached``."""

    decision: str
    waited_s: float
    polls: int
    read_errors: int
    poll_s: float
    max_s: float
    last: Optional[Facts] = None  # the last facts read: tier, admission, suspension

    @property
    def try_call(self) -> bool:
        """Try the call (once) unless the bound was reached without the server's word."""
        return self.decision != "bound_reached"

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _last(facts: Facts) -> Facts:
    return {k: facts.get(k) for k in ("state", "admission", "suspension")}


async def wait_until_admitted(
    read_facts: Optional[Callable[[], Awaitable[Facts]]],
    admits: Callable[[Facts], Optional[bool]],
    *,
    poll_s: float = ADMIT_POLL_S,
    max_s: float = ADMIT_MAX_S,
    sleep: Optional[Callable[[float], Awaitable[Any]]] = None,
    clock: Callable[[], float] = time.monotonic,
) -> Gate:
    """Read the facts until ``admits`` says yes, at most ``max_s`` seconds, one read every
    ``poll_s`` seconds. A read that fails (or answers ``{"error": …}``) counts in
    ``read_errors`` and the wait goes on. ``read_facts`` None: ``no_endpoint`` at once."""
    sleep = sleep or asyncio.sleep
    t0 = clock()
    polls = errors = 0
    last: Optional[Facts] = None

    def gate(decision: str) -> Gate:
        return Gate(decision, round(clock() - t0, 3), polls, errors, poll_s, max_s, last)

    if read_facts is None:
        return gate("no_endpoint")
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
            verdict = admits(facts)
            if verdict is None:
                return gate("no_admission_facts")
            if verdict:
                return gate("admitted")
        waited = clock() - t0
        if waited >= max_s:
            return gate("bound_reached")
        await sleep(min(poll_s, max(0.0, max_s - waited)))
