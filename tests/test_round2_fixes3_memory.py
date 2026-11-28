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

from server.app.sessions.session_manager import SessionManager  # noqa: E402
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

    def state_for(self, _snap: Any) -> str:
        return self.state


def _idle_pool(monkeypatch: Any, order: List[str], state: str, gc_s: float = 0.0,
               managed: bool = True, cached: str = "ok") -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = managed
    sm.memory = _Tier(state, order, cached)
    for _ in range(3):
        s = tir._session(sm)  # pylint: disable=protected-access
        s.last_activity = time.time() - 5  # idle 5 s
    sm.memory_policy.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(memory_plan, "relieve_unless_running",  # the sweep's relief
                        lambda *_a, **_k: order.append("relief"))
    sm.gateway = None
    return sm


@pytest.mark.parametrize("managed", [True, False], ids=["on", "off"])
def test_b3_the_sweep_reads_the_tier_whatever_the_flag(monkeypatch, managed):
    """The reviewer's test_mem4_9 / test_net4_2, inverted: with management off the sweep reads
    the tier too (its interval follows it); only the relief depends on management."""
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "warning", managed=managed)
    asyncio.run(sm.sweep.cleanup_once())
    assert order.count("read") == 1 and sm.memory.last_state == "warning", order
    assert sm.sweep.interval() < sm.cleanup_interval or sm.cleanup_interval <= 10
    assert "relief" not in order  # warning: the relief's rule admits; with it off, never


# ---- B4: the mutants NET4-5 (N3, N4, N10) and MEM4-8 (B1d, B1e, the B5 test) named -------------


from server.app.core import procfs  # noqa: E402
from server.app.memory import oom_ranking, safety_net  # noqa: E402
from server.app.memory import memory_plan
from tests.test_isolation_round2_bigstep import fake_build  # noqa: E402,F401  (fixture)
from tests.test_memory_api import api  # noqa: E402,F401  (fixture)
from tests.test_round2_fixes_net import PROVER_A, _kernel, _Sess, proc  # noqa: E402,F401


def test_b4_n10_the_raise_only_entry_shows_no_pid(proc, monkeypatch):  # noqa: F811
    safety_net.reset()
    monkeypatch.setattr(procfs, "write_oom_score_adj", _kernel(600))  # OOMScoreAdjust=600
    s = _Sess(PROVER_A)
    assert oom_ranking.rank_session(s)
    s.leased = True
    assert not oom_ranking.rank_session(s)  # 500 is below the minimum: refused, raise-only
    (refused,) = [a for a in safety_net.actions() if a["kind"] == "oom_score_adj_refused"]
    assert "pid" not in refused, refused
    assert all("pid" not in a for a in safety_net.actions())


def test_b4_b1d_an_exit_by_signal_minus_9_is_no_verdict(fake_build, tmp_path):  # noqa: F811
    from server.app.memory import build_memory  # noqa: PLC0415
    from tests.test_round2_fixes2_memory import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _big_mgr  # noqa: PLC0415
    assert build_memory.build_kill(-9, 0, 1) is not None
    mgr, _other = _big_mgr(tmp_path, "ok")
    mgr.verifier.oom_kills = iter([0, 1]).__next__  # the OOM-kill count rose during the build
    fake_build["rc"], fake_build["err"] = -9, b""
    body = _bigstep(mgr, KILL_THEORY).json()
    assert body.get("error") == "memory_pressure" and body["memory_scope"] == "container", body


def test_b4_b1e_a_plain_exit_1_is_a_failed_build_with_no_database_read(fake_build, tmp_path):  # noqa: F811
    """The build tool's exit code alone says "killed": a plain exit 1 is a failed build, and
    no build log database is read."""
    import inspect  # noqa: PLC0415

    from server.app.bigstep import build_verify  # noqa: PLC0415
    from server.app.memory import build_memory  # noqa: PLC0415
    from tests.test_round2_fixes2_memory import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _big_mgr  # noqa: PLC0415
    mgr, _other = _big_mgr(tmp_path, "ok")
    fake_build["rc"], fake_build["err"] = 1, b"Build_x FAILED\n"  # a plain exit 1
    r = _bigstep(mgr, KILL_THEORY)
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body
    for mod in (build_memory, build_verify):
        assert "sqlite3" not in inspect.getsource(mod), mod.__name__
