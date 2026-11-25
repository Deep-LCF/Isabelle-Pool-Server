"""D1 of the second fix round (``BUILDER_BRIEF_ROUND2_FIXES2.md`` Part D; re-audit EVAL3-1):
T6's step gate reads the session's own row and the tier, the rule the server uses for that
session's next call (``memory_suspension.admit``): a suspended session refuses a call that adds
text only while the tier is critical; below critical the call runs and ends the mark; a session
not marked has no memory check on a step. The server-wide ``suspension.active`` is never read.

The reviewer's scratch tests ``r3audit_EVAL/test_eval_r3.py::test_eval3_1a/b/c``, inverted. The
fakes give the facts' shape of round 5 (B6: ``suspended`` on every row of ``sessions``,
``leased`` and ``evictable``); two tests read the real route of this tree, whose ``sessions``
rows already carry the flag. No Isabelle, no server process."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "evaluation" / "memory_scaling", ROOT / "evaluation" / "training_metrics"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from memscale import admission  # noqa: E402

T6, IDLE = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


def _row(sid: str, suspended: bool, leased: bool) -> Dict[str, Any]:
    return {"session_id": sid, "field": "HOL", "leased": leased, "in_use": False,
            "rss_mb": 900.0, "suspended": suspended}


def facts(t6: Optional[bool], idle: bool = True, *, state: str = "ok",
          enforced: bool = True) -> Dict[str, Any]:
    """``GET /api/v1/memory`` as round 5 gives it: T6's session leased (``t6`` its mark; None:
    not in the pool), an idle prewarmed session unleased; the server-wide summary says a
    suspension is active whenever any row is marked."""
    rows = ([_row(T6, t6, True)] if t6 is not None else []) + [_row(IDLE, idle, False)]
    marked = sum(1 for r in rows if r["suspended"])
    return {
        "state": state, "memory": {"used_mb": 1.0, "limit_mb": 14336.0},
        "admission": {"enforced": enforced,
                      "sessions": {"HOL": {"admit": state == "ok", "headroom_mb": 1.0}},
                      "build": {"admit": state == "ok", "headroom_mb": 1.0}},
        "suspension": {"active": marked > 0, "since": 1.0 if marked else None,
                       "cause": "a step ran out of memory" if marked else None,
                       "sessions_marked": marked},
        "sessions": rows,
        "leased": [r for r in rows if r["leased"]],
        "evictable": [r for r in rows if not r["leased"]],
    }


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


def _wait(read: Any, admits: Any, max_s: float = 600.0) -> admission.Gate:
    clock = _Clock()
    return asyncio.run(admission.wait_until_admitted(read, admits, poll_s=5.0, max_s=max_s,
                                                     sleep=clock.sleep, clock=clock))


def _const(f: Dict[str, Any]) -> Any:
    async def read() -> Dict[str, Any]:
        return f
    return read


# --- EVAL3-1b inverted: a suspended session below critical: the server runs the step ---------


def test_d1_a_suspended_session_below_critical_is_admitted_at_the_first_read() -> None:
    f = facts(t6=True, idle=True, state="ok")
    assert f["suspension"]["active"]
    assert admission.step_admits(f, T6) is True
    gate = _wait(_const(f), lambda x: admission.step_admits(x, T6))
    assert gate.decision == "admitted" and gate.polls == 1 and gate.waited_s == 0.0
    assert gate.try_call


# --- EVAL3-1c inverted: another session's mark never holds this one --------------------------


@pytest.mark.parametrize("state", ["ok", "warning", "critical"])
def test_d1_an_unmarked_session_is_admitted_whatever_another_session_s_mark(state: str) -> None:
    """Even at critical: a session that is not marked has no memory check on a step."""
    f = facts(t6=False, idle=True, state=state)
    assert f["suspension"]["active"] and f["suspension"]["sessions_marked"] == 1
    assert admission.step_admits(f, T6) is True
    gate = _wait(_const(f), lambda x: admission.step_admits(x, T6))
    assert gate.decision == "admitted" and gate.polls == 1


def test_d1_a_suspended_session_at_critical_waits_until_the_tier_drops() -> None:
    answers: List[Dict[str, Any]] = [facts(True, state="critical"), facts(True, state="critical"),
                                     facts(True, state="warning")]
    seen: List[int] = []

    async def read() -> Dict[str, Any]:
        seen.append(1)
        return answers[min(len(seen), len(answers)) - 1]

    gate = _wait(read, lambda x: admission.step_admits(x, T6))
    assert gate.decision == "admitted" and gate.polls == 3 and gate.waited_s == 10.0
    stuck = _wait(_const(facts(True, state="critical")), lambda x: admission.step_admits(x, T6))
    assert stuck.decision == "bound_reached" and not stuck.try_call


# --- EVAL3-1a inverted: the session's own row, wherever the facts list it ----------------------


@pytest.mark.parametrize("keep", ["sessions", "leased", "evictable"])
def test_d1_the_gate_reads_the_session_s_own_row_in_any_list(keep: str) -> None:
    """``suspended`` is on every row of round 5 (B6); the row may sit in any of the three."""
    f = facts(t6=True, state="critical")
    row = dict(f["sessions"][0])
    for key in ("sessions", "leased", "evictable"):
        f[key] = [r for r in f[key] if r["session_id"] != T6]
    f[keep].append(row)
    assert admission.step_admits(f, T6) is False
    row["suspended"] = False
    assert admission.step_admits(f, T6) is True


@pytest.mark.parametrize("f,want", [
    (facts(False), True),
    (facts(True), True),                          # below critical: the step runs
    (facts(True, state="warning"), True),
    (facts(True, state="critical"), False),       # the only refusal
    (facts(False, state="critical"), True),
    (facts(None, state="critical"), True),        # not in the pool: no suspension holds it
    (facts(True, state="critical", enforced=False), True),  # management off: no suspension
], ids=["free", "suspended ok", "suspended warning", "suspended critical", "unmarked critical",
        "not in the pool", "management off"])
def test_d1_step_admits_is_the_server_s_rule(f: Dict[str, Any], want: bool) -> None:
    assert admission.step_admits(f, T6) is want


def test_d1_a_server_without_the_per_session_flag_gives_no_word() -> None:
    old_rows = facts(False)
    for key in ("sessions", "leased", "evictable"):
        for r in old_rows[key]:
            r.pop("suspended", None)  # the lists share the row objects
    no_admission = {k: v for k, v in facts(False).items() if k != "admission"}
    no_sessions = {k: v for k, v in facts(False).items() if k != "sessions"}
    for f in (old_rows, no_admission, no_sessions):
        assert admission.step_admits(f, T6) is None


# --- the real route of this tree: the gate agrees with memory_suspension.admit ----------------


def _real(used_mb: float, mark_t6: bool) -> "tuple[Any, Any]":
    from tests.test_round2_decisions_memory import _other, _suspended, _undo_session  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _memory_manager  # noqa: PLC0415
    sm = _memory_manager(used_mb)
    t6 = _undo_session()
    t6.acquire_lease("L-T6")
    idle = _other()
    sm._lru[t6.session_id] = t6  # pylint: disable=protected-access
    sm._lru[idle.session_id] = idle  # pylint: disable=protected-access
    _suspended(sm, idle)
    if mark_t6:
        _suspended(sm, t6)
    return sm, t6


@pytest.mark.parametrize("used_mb,mark_t6", [(2000, True), (2000, False), (13900, True),
                                             (13900, False)],
                         ids=["ok, marked", "ok, unmarked", "critical, marked",
                              "critical, unmarked"])
def test_d1_on_the_real_route_the_gate_says_what_the_server_does(used_mb: float,
                                                                 mark_t6: bool) -> None:
    from server.app.errors import MemoryPressure  # noqa: PLC0415
    from server.app.services import memory_suspension  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _memory_get  # noqa: PLC0415
    sm, t6 = _real(used_mb, mark_t6)
    f = _memory_get(sm)
    word = admission.step_admits(f, str(t6.session_id))
    try:
        asyncio.run(memory_suspension.admit(t6))  # the server's own check for that session
        ran = True
    except MemoryPressure:
        ran = False
    assert f["suspension"]["active"]  # the idle session's mark: never the gate's business
    assert word is ran, (f["state"], mark_t6, word, ran)
