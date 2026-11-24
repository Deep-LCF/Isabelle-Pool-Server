"""Third fix round, Part B (memory and the safety net; the reviewer's MEM and NET re-audit of the
second fix round, 2026-11-23). Unit-level fakes only: no server, no Isabelle.

B1 (MEM4-1): the release ledger's read is pure. The admission facts' dry run passes hypothetical
readings (the counted sessions' RSS already subtracted); reading the ledger against them used to
rewrite the real ledger, so a ``GET /api/v1/memory`` erased an ended session's credit and a later
build was refused. Every fact of one answer now comes from one ledger value, taken from the real
reading; only a real admission prunes.
"""
from __future__ import annotations

from typing import Any

from tests.test_round2_fixes2_memory import MB, _IdleSession, _create_manager


def _with_ended_and_idle(monkeypatch: Any, idle: bool = True) -> Any:
    """73 % used (10500 of 14336 MB); session X ended with 3000 MB not yet freed; session Y idle,
    unleased, in the pool (the dry run counts it)."""
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()  # the reading at the close
    sm.note_release(_IdleSession(3000, lambda: None))
    if idle:
        y = _IdleSession(3000, lambda: None)
        sm._lru[y.session_id] = y  # pylint: disable=protected-access
    return sm


# ---- B1 (MEM4-1) ------------------------------------------------------------------------------


def test_b1_mem4_1_a_memory_read_keeps_the_ledger_credit_a_build_needs(monkeypatch):
    """The reviewer's test_mem4_1, inverted: a read changes no later decision."""
    sm = _with_ended_and_idle(monkeypatch)
    snap = sm.memory.read()
    before_pending = sm.pending_release_bytes(snap) / MB
    build_before = sm.admits_build(snap)  # 10500 - 3000 + 4096 = 11596 < 12185.6: admitted
    facts = sm.memory_facts(sm.memory.read())  # GET /api/v1/memory, a read
    assert sm.pending_release_bytes(snap) / MB == before_pending == 3000
    assert build_before is True and sm.admits_build(snap) is True
    assert facts["admission"]["build"]["admit"] is True  # one ledger value for the whole answer


def test_b1_mem4_1c_the_mcp_words_agree_with_the_ledger(monkeypatch):
    """The reviewer's test_mem4_1c, inverted: no "would not admit a theory build" beside room."""
    from mcp_servers.common.memory_facts import admission_lines  # noqa: PLC0415
    sm = _with_ended_and_idle(monkeypatch)
    facts = sm.memory_facts(sm.memory.read())
    words = admission_lines({"admission": facts["admission"]})[0]
    assert "would admit a theory build" in words and "would not admit a theory build" not in words, words


def test_b1_b3f_a_ledger_credit_changes_a_sessions_admit_fact(monkeypatch):
    """Mutant B3f (the dry run's admit ignores the ledger): with no idle session to count, HOL
    (2048 MB) is admitted only by the ended session's 3000 MB credit."""
    sm = _with_ended_and_idle(monkeypatch, idle=False)
    facts = sm.memory_facts(sm.memory.read())  # 10500 + 2048 > 12185.6; 7500 + 2048 is not
    assert facts["admission"]["sessions"]["HOL"]["admit"] is True, facts["admission"]


def test_b1_the_ledger_read_is_pure_whatever_reading_it_is_given(monkeypatch):
    """A hypothetical reading changes no ledger entry, and since the fifth fix round's rule (B1,
    liveness) no credit either: a prover whose liveness cannot be read keeps its credit."""
    sm = _with_ended_and_idle(monkeypatch, idle=False)
    from tests.test_memory_batch3 import _snap  # noqa: PLC0415
    _lock, ledger = sm._ledger()  # pylint: disable=protected-access
    assert sm.pending_release_bytes(_snap(4000, 14336)) / MB == 3000  # as if 6500 MB were freed
    assert len(ledger) == 1 and sm.pending_release_bytes(sm.memory.read()) / MB == 3000


def test_b1_a_sessions_headroom_counts_the_eviction_and_the_credit_once_each(monkeypatch):
    """HOL at 10500 MB: the dry run counts the idle 3000 MB session, the ledger the ended 3000 MB
    one, both from the real reading: 12185.6 - (10500 - 3000 - 3000) - 2048 = 5637.6 MB."""
    sm = _with_ended_and_idle(monkeypatch)
    hol = sm.memory_facts(sm.memory.read())["admission"]["sessions"]["HOL"]
    assert hol == {"admit": True, "headroom_mb": 5637.6}, hol


def test_b1_a_real_admission_still_prunes_a_gone_provers_entry(monkeypatch):
    """Only a real path prunes; since the fifth fix round (B1) it drops the entry of a prover that
    exited (liveness, not the reading)."""
    from tests.test_round2_fixes5_memory import live_table, with_prover  # noqa: PLC0415
    table = live_table(monkeypatch)
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()
    x = with_prover(_IdleSession(3000, lambda: None), table)
    sm.note_release(x)
    _lock, ledger = sm._ledger()  # pylint: disable=protected-access
    sm.memory_facts(sm.memory.read())  # its prover lives: kept
    assert len(ledger) == 1
    table.discard(x.ml_pid)
    reading["mb"] = 7500.0
    sm.require_memory_for_build("bigstep")  # a build's admission: the real path
    assert ledger == [], ledger


# ---- B2 (NET4-4: L1 before L2) and B3 (NET4-2 = MEM4-9: the tier read every sweep) -------------

import asyncio  # noqa: E402
import time  # noqa: E402
from typing import List  # noqa: E402

import pytest  # noqa: E402

from server.app.services import memory_gc  # noqa: E402
from server.app.services.session_manager import SessionManager  # noqa: E402
from tests import test_isolation_round as tir  # noqa: E402
from tests.test_round2_fixes2_net import _gc_takes  # noqa: E402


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
        s.last_activity = time.time() - 5  # idle 5 s: due at warning and above only
        _gc_takes(monkeypatch, s, gc_s, order)
    sm.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    sm._relieve_memory_pressure = lambda *_a, **_k: order.append("relief")  # type: ignore
    sm.gateway = None
    return sm


def test_b2_the_gc_pass_runs_before_the_reliefs_evictions_on_a_fresh_reading(monkeypatch):
    """The owner's ladder: L1 (the GC) before L2 (the relief's evictions), then the relief decides
    on a reading taken after the GCs."""
    order: List[str] = []
    asyncio.run(_idle_pool(monkeypatch, order, "critical", cached="critical").cleanup_once())
    assert order.count("full_gc") == 3 and order.count("relief") == 1, order
    last_gc = max(i for i, o in enumerate(order) if o == "full_gc")
    assert order.index("relief") > last_gc, order
    assert "can_admit" in order[last_gc:order.index("relief")], order  # the relief's own reading


def test_b2_the_gc_pass_keeps_its_bound_before_the_relief(monkeypatch):
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", gc_s=0.25, cached="critical")
    sm.sweep_interval = lambda: 1.0  # type: ignore[method-assign]  # half: 0.5 s
    t0 = time.time()
    asyncio.run(sm.cleanup_once())
    # since the fourth fix round (owner Q3 (a), MEM5-2) the relief waits for the pass at most its
    # budget: a GC still running then ends after the relief started
    assert 1 <= order.count("full_gc") <= 3 and "relief" in order and time.time() - t0 < 1.2, order
    assert order.index("relief") > order.index("full_gc"), order  # L1 started before L2


def test_b2_no_gc_pass_in_a_sweep_that_found_the_gateway_dead(monkeypatch):
    """NET4-5's N8: the provers went with the gateway; the recovery runs, no GC."""
    order: List[str] = []
    sm = _idle_pool(monkeypatch, order, "critical", cached="critical")
    sm.gateway = object()
    sm.gateway_alive = lambda: False  # type: ignore[method-assign]
    sm._ensure_gateway = lambda: order.append("recover")  # type: ignore[method-assign]
    asyncio.run(sm.cleanup_once())
    assert "recover" in order and "full_gc" not in order, order


@pytest.mark.parametrize("managed", [True, False], ids=["on", "off"])
def test_b3_the_sweep_reads_the_tier_whatever_the_flag(monkeypatch, managed):
    """The reviewer's test_mem4_9 / test_net4_2, inverted: with management off the sweep reads
    the tier too, so L1 takes its warning branch (owner Q8: L1 and L10 stay); only the relief
    depends on management."""
    order: List[str] = []
    seen = {}
    sm = _idle_pool(monkeypatch, order, "warning", managed=managed)

    async def gc_sweep(manager: Any, budget: Any = None) -> int:
        seen["tier"] = manager.memory.last_state
        return 0

    monkeypatch.setattr(memory_gc, "sweep", gc_sweep)
    asyncio.run(sm.cleanup_once())
    assert order.count("read") == 1 and seen["tier"] == "warning", (order, seen)
    assert "relief" not in order  # warning: the relief's rule admits; with it off, never


# ---- B4: the mutants NET4-5 (N3, N4, N10) and MEM4-8 (B1d, B1e, the B5 test) named -------------

from pathlib import Path  # noqa: E402

from server.app.api.v1.routes import sessions as session_routes  # noqa: E402
from server.app.services import oom_ranking, safety_net  # noqa: E402
from tests.test_isolation_round2_bigstep import fake_build  # noqa: E402,F401  (fixture)
from tests.test_memory_api import api  # noqa: E402,F401  (fixture)
from tests.test_round2_fixes_net import PROVER_A, _kernel, _Sess, proc  # noqa: E402,F401


def _gc_manager() -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = False
    return sm, tir._session(sm)  # pylint: disable=protected-access


def test_b4_n3_an_admin_close_waits_for_the_gc(monkeypatch):
    """The reviewer's test_net4_admin_close_waits_for_the_gc_holds (kills N3)."""
    log: List[str] = []

    async def go() -> Any:
        sm, sess = _gc_manager()
        _gc_takes(monkeypatch, sess, 0.4, log)
        monkeypatch.setattr(session_routes.Server, "ADMIN_TOKEN", "tok")
        gc = asyncio.create_task(memory_gc.gc_session(sess))
        await asyncio.sleep(0.1)
        out = await session_routes.close_session(str(sess.session_id), x_lease_id=None,
                                                 x_admin_token="tok", session_manager=sm)
        await gc
        return out

    out = asyncio.run(go())
    assert out["success"] is True and log == ["full_gc"]


def test_b4_n4_the_wait_for_the_gc_is_bounded(monkeypatch):
    """The reviewer's test_net4_the_wait_is_bounded_holds (kills N4): a GC longer than the bound;
    the release waits the bound, then answers 409, not longer."""
    from server.app.errors import SessionBusyError  # noqa: PLC0415
    log: List[str] = []
    monkeypatch.setattr(memory_gc, "gc_bound_s", lambda: 0.2)

    async def go() -> Any:
        sm, sess = _gc_manager()
        _gc_takes(monkeypatch, sess, 1.0, log)
        _s, _r, lease = await sm.acquire_session(theories=["Main"], field="HOL")
        gc = asyncio.create_task(memory_gc.gc_session(sess))
        await asyncio.sleep(0.05)
        t0 = time.time()
        try:
            await session_routes.release_session(str(sess.session_id), sm, lease)
            out: Any = "released"
        except SessionBusyError:
            out = 409
        except Exception as exc:  # pylint: disable=broad-exception-caught
            out = getattr(exc, "status_code", type(exc).__name__)
        waited = time.time() - t0
        await gc
        return out, waited

    out, waited = asyncio.run(go())
    assert out == 409 and waited < 0.6, (out, waited)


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
    from server.app.services import build_verify  # noqa: PLC0415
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
    from server.app.services.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_decisions_memory import _step  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _two_clients  # noqa: PLC0415
    s, other, mgr = _two_clients("critical")
    mgr.memory_management_enabled = True
    s.canned_step = SmallStepExecuteResult(success=False, error="Out of memory", subgoals=[],
                                           execution_time=0.1)
    body = _step(api(mgr)).json()
    assert body.get("error") == "memory_pressure" and "suspension" in body, body
    assert memory_suspension.suspended(other) is not None
