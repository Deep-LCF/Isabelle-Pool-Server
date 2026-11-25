"""Third fix round, Part B (memory and the safety net; the reviewer's MEM and NET re-audit of the
second fix round, 2026-11-23). Unit-level fakes only: no server, no Isabelle.

B1's tests (the release ledger's read) went with the ledger (the replacement round, M1), and the
GC pass's (B2, B4 N3/N4) with the GC pass (the memory round, sub-decision ②); the sweep's tier read
stays.
"""
from __future__ import annotations

from typing import Any



# ---- B2 (NET4-4: L1 before L2) and B3 (NET4-2 = MEM4-9: the tier read every sweep) -------------

import asyncio  # noqa: E402
import time  # noqa: E402
from typing import List  # noqa: E402

import pytest  # noqa: E402

from server.app.services.session_manager import SessionManager  # noqa: E402
from tests import test_isolation_round as tir  # noqa: E402


class _Tier:
    """A memory monitor whose reading says ``state``; counts its reads and its relief checks."""

    def __init__(self, state: str, order: List[str], cached: str = "ok") -> None:
        self.last_state, self.state, self.order = cached, state, order

    def read(self) -> Any:
        self.order.append("read")
        self.last_state = self.state
        return object()

    def can_admit(self, *_a: Any, **_k: Any) -> bool:
        self.order.append("can_admit")
        return self.state != "critical"

    def status_dict(self) -> dict:
        return {}


def _idle_pool(monkeypatch: Any, order: List[str], state: str, gc_s: float = 0.0,
               managed: bool = True, cached: str = "ok") -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = managed
    sm.memory = _Tier(state, order, cached)
    for _ in range(3):
        s = tir._session(sm)  # pylint: disable=protected-access
        s.last_activity = time.time() - 5  # idle 5 s
    sm.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    sm._relieve_memory_pressure = lambda *_a, **_k: order.append("relief")  # type: ignore
    sm.gateway = None
    return sm


@pytest.mark.parametrize("managed", [True, False], ids=["on", "off"])
def test_b3_the_sweep_reads_the_tier_whatever_the_flag(monkeypatch, managed):
    """The reviewer's test_mem4_9 / test_net4_2, inverted: with management off the sweep reads
    the tier too (its interval follows it); only the relief depends on management."""
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "warning", managed=managed)
    asyncio.run(sm.cleanup_once())
    assert order.count("read") == 1 and sm.memory.last_state == "warning", order
    assert sm.sweep_interval() < sm.cleanup_interval or sm.cleanup_interval <= 10
    assert "relief" not in order  # warning: the relief's rule admits; with it off, never


# ---- B4: the mutants NET4-5 (N3, N4, N10) and MEM4-8 (B1d, B1e, the B5 test) named -------------


from server.app.services import oom_ranking, safety_net  # noqa: E402
from tests.test_isolation_round2_bigstep import fake_build  # noqa: E402,F401  (fixture)
from tests.test_memory_api import api  # noqa: E402,F401  (fixture)
from tests.test_round2_fixes_net import PROVER_A, _kernel, _Sess, proc  # noqa: E402,F401


def test_b4_n10_the_raise_only_entry_shows_no_pid(proc, monkeypatch):  # noqa: F811
    safety_net.reset()
    monkeypatch.setattr(oom_ranking, "_write", _kernel(600))  # OOMScoreAdjust=600
    s = _Sess(PROVER_A)
    assert oom_ranking.rank_session(s)
    s.leased = True
    assert not oom_ranking.rank_session(s)  # 500 is below the minimum: refused, raise-only
    (refused,) = [a for a in safety_net.actions() if a["kind"] == "oom_score_adj_refused"]
    assert "pid" not in refused, refused
    assert all("pid" not in a for a in safety_net.actions())


def test_b4_b1d_an_exit_by_signal_minus_9_is_no_verdict(fake_build, tmp_path):  # noqa: F811
    from server.app.services import build_memory  # noqa: PLC0415
    from tests.test_round2_fixes2_memory import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _big_mgr  # noqa: PLC0415
    assert build_memory.build_memory_fact(-9, None) is not None
    mgr, _other = _big_mgr(tmp_path, "ok")
    fake_build["rc"], fake_build["err"] = -9, b""
    body = _bigstep(mgr, KILL_THEORY).json()
    assert body.get("error") == "memory_pressure" and body["memory_scope"] == "container", body


def test_b4_b1e_the_build_reads_its_sessions_return_code(fake_build, tmp_path, monkeypatch):  # noqa: F811
    """The session's return code 137 in Isabelle's build database, through the big-step path."""
    from server.app.bigstep import build_verify  # noqa: PLC0415
    from tests.test_round2_fixes2_memory import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _big_mgr  # noqa: PLC0415
    asked: List[Any] = []

    def rc(session_name: str, since: float, home: Any = None) -> int:
        asked.append((session_name, since))
        return 137

    monkeypatch.setattr(build_verify, "session_return_code", rc)
    mgr, _other = _big_mgr(tmp_path, "ok")
    fake_build["rc"], fake_build["err"] = 1, b"Build_x FAILED\n"  # a plain exit 1
    body = _bigstep(mgr, KILL_THEORY).json()
    assert asked and body.get("error") == "memory_pressure", (asked, body)
    assert "137" in body["detail"], body


def test_b4_b5_with_management_on_a_memory_error_at_critical_suspends(api):  # noqa: F811
    """MEM4-8: the B5 test asserted a fake's default only; this one runs the call."""
    from server.app.services import memory_suspension  # noqa: PLC0415
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _two_clients  # noqa: PLC0415
    s, other, mgr = _two_clients("critical")
    mgr.memory_management_enabled = True
    s.canned_step = SmallStepExecuteResult(success=False, error="Out of memory", subgoals=[],
                                           execution_time=0.1)
    body = _step(api(mgr)).json()
    assert body.get("error") == "memory_pressure" and "suspension" in body, body
    assert memory_suspension.suspended(other) is not None
