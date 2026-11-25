"""Second fix round, Part F (the safety net; the reviewer's NET re-audit, 2026-11-23).

F1 (NET3-2): release and close wait for the server's own GC on the session (bounded by the GC's
own bound) instead of answering 409; the GC settles by reading the next memory probe, which
Isabelle2026 runs after the GC (the protocol loop runs one command at a time), not by a sleep.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from server.app.api.v1.routes import sessions as session_routes
from server.app.services import memory_gc
from server.app.services.session_manager import SessionManager
from tests import test_isolation_round as tir


def _gc_takes(monkeypatch: Any, sess: Any, seconds: float, log: List[str]) -> None:
    """The fake prover's GC takes ``seconds`` (the protocol command, then the prover's work)."""
    def full_gc(_self: Any) -> None:
        time.sleep(seconds)
        log.append("full_gc")
    monkeypatch.setattr(type(sess.backend.raw), "full_gc", full_gc, raising=False)


def _manager() -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = False
    return sm, tir._session(sm)  # pylint: disable=protected-access


# ---- F1 (NET3-2) ---------------------------------------------------------------------------


def test_f1_release_and_close_wait_for_the_servers_gc(monkeypatch):
    """The reviewer's test_net3_2, inverted: both calls succeed once the GC has ended."""
    log: List[str] = []

    async def go() -> List[str]:
        sm, sess = _manager()
        _gc_takes(monkeypatch, sess, 0.4, log)
        _s, _reused, lease = await sm.acquire_session(theories=["Main"], field="HOL")
        gc = asyncio.create_task(memory_gc.gc_session(sess))
        await asyncio.sleep(0.1)  # the GC holds the session: the client releases, then closes
        out = [str((await session_routes.release_session(str(sess.session_id), sm, lease))["success"])]
        assert log == ["full_gc"]  # the release waited for the GC
        _s2, _r2, lease2 = await sm.acquire_session(theories=["Main"], field="HOL")
        gc2 = asyncio.create_task(memory_gc.gc_session(sess))
        await asyncio.sleep(0.1)
        out.append(str((await session_routes.close_session(
            str(sess.session_id), x_lease_id=lease2, x_admin_token=None, session_manager=sm))["success"]))
        await asyncio.gather(gc, gc2)
        return out

    assert asyncio.run(go()) == ["True", "True"]


def test_f1_no_gc_starts_while_a_release_waits(monkeypatch):
    """A release or close that waits holds the GC off: no second GC takes the session first."""
    log: List[str] = []

    async def go() -> Any:
        sm, sess = _manager()
        _gc_takes(monkeypatch, sess, 0.0, log)
        async with memory_gc.held_off(sess):
            return await memory_gc.gc_session(sess)

    assert asyncio.run(go()) is None and log == []


class _Raw:
    def __init__(self, order: List[str]) -> None:
        self.order = order

    def full_gc(self) -> None:
        self.order.append("full_gc")


class _S:
    """A 3 GB heap: the old settle slept about 3 s; the probe after the GC is the settle now."""

    def __init__(self, order: List[str]) -> None:
        self.session_id, self.status, self.in_use = "big", "active", False
        self.last_activity = time.time() - 120
        self.heap_mb, self.order = 3072.0, order
        self.backend = type("B", (), {"raw": _Raw(order)})()

    def _call_backend(self, fn: Any, timeout: float = 0.0) -> Any:
        return fn()

    def maybe_probe_mem(self, min_interval: float = 0.0) -> bool:
        self.order.append("probe")
        if "full_gc" in self.order:
            self.heap_mb = 1024.0
        return True


def test_f1_the_gc_settles_by_the_next_probe_not_a_sleep():
    order: List[str] = []
    s = _S(order)
    t0 = time.time()
    facts = asyncio.run(memory_gc.gc_session(s))
    assert facts is not None and facts["freed_mb"] == 2048.0
    assert order == ["probe", "full_gc", "probe"]
    assert time.time() - t0 < 1.0  # no sleep of about 1 s per GB of heap


def test_f1_the_wait_is_bounded_by_the_gcs_own_bound():
    from server.app.core.config import Repl, Timeouts  # noqa: PLC0415
    probe = Repl.MEM_TIMEOUT_S + Timeouts.BACKEND_GRACE_S
    assert memory_gc.gc_bound_s() == memory_gc.CALL_S + 2 * probe


# ---- F2 (NET3-3) ---------------------------------------------------------------------------


class _Critical:
    last_state = "critical"

    def can_admit(self) -> bool:
        return False

    def status_dict(self) -> dict:
        return {}


def _six_idle(monkeypatch: Any, order: List[str], gc_s: float) -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = True
    sm.memory = _Critical()
    for _ in range(6):
        s = tir._session(sm)  # pylint: disable=protected-access
        s.last_activity = time.time() - 5  # idle 5 s: due at warning and above
        _gc_takes(monkeypatch, s, gc_s, order)
        s.maybe_probe_mem = lambda *a, **k: True  # type: ignore[method-assign]  # a theory begun: its GC's end is seen
    sm.sample_sessions_rss = lambda: None  # type: ignore[method-assign]
    sm._relieve_memory_pressure = lambda *_a, **_k: order.append("relief")  # type: ignore
    sm.gateway = None
    return sm


def test_f2_the_sweep_calls_the_bounded_gc_pass_then_the_relief(monkeypatch):
    """The reviewer's test_net3_3: the relief waits for no unbounded GC pass. Since the third fix
    round (owner, NET4-4: L1 before L2) the bounded GC pass runs first, then the relief."""
    order: List[str] = []
    sm = _six_idle(monkeypatch, order, 0.0)
    asyncio.run(sm.cleanup_once())
    assert order.count("full_gc") == 6 and order[-1] == "relief"  # the sweep calls the GC pass


def test_f2_the_gc_pass_keeps_a_time_bound_per_sweep(monkeypatch):
    """Half the sweep interval: at 1 s, GCs of 0.25 s stop after about two; the rest wait for
    the next sweep (the largest heap first, as before)."""
    order: List[str] = []
    sm = _six_idle(monkeypatch, order, 0.25)
    sm.sweep_interval = lambda: 1.0  # type: ignore[method-assign]
    t0 = time.time()
    asyncio.run(sm.cleanup_once())
    assert 1 <= order.count("full_gc") <= 3 and time.time() - t0 < 1.2
    assert memory_gc.pass_budget_s(10.0) == 5.0


# ---- F3 (NET3-1) ---------------------------------------------------------------------------


def test_f3_a_session_that_owes_a_reset_is_not_collected(monkeypatch):
    """The reviewer's test_net3_1, inverted: the GC never runs a new lease's owed reset."""
    from server.app.smallstep import clean_start  # noqa: PLC0415
    log: List[str] = []

    async def go() -> Any:
        sm, sess = _manager()
        _gc_takes(monkeypatch, sess, 0.0, log)
        sess.command_history.append({"type": "step"})  # used by an earlier holder
        await sm.acquire_session(theories=["Main"], field="HOL")
        assert clean_start.owed(sess)
        before = sess.backend.resets
        sess.last_activity = time.time() - 120  # idle: due at ok
        due = memory_gc.candidates([sess], "ok")
        return sess, before, due, await memory_gc.gc_session(sess)

    sess, before, due, facts = asyncio.run(go())
    assert due == [] and facts is None and log == []
    assert sess.backend.resets == before and clean_start.owed(sess)  # the holder's first call resets


# ---- F4 (NET3-4, NET3-11) ------------------------------------------------------------------

from server.app.services import memory_suspension, oom_ranking, safety_net  # noqa: E402
from tests.test_memory_api import api  # noqa: E402,F401  (fixture)
from tests.test_round2_fixes_net import PROVER_A, _Sess, client, proc  # noqa: E402,F401


def _out_of_store() -> List[dict]:
    return [a for a in safety_net.actions() if a["kind"] == "out_of_store"]


def test_f4_a_line_a_call_read_is_in_the_safety_nets_facts(api):  # noqa: F811
    """The reviewer's test_net3_4, inverted."""
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.test_round2_fixes_memory import STORE, _step, _two_clients, _with_store_line  # noqa: PLC0415
    safety_net.reset()
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_step = SmallStepExecuteResult(success=False, error="Interrupt", subgoals=[],
                                           execution_time=0.1, in_node=True, inserted=True)
    r = _step(api(mgr))
    assert r.status_code == 503 and r.json()["memory_scope"] == "prover_cap"
    got = _out_of_store()
    assert len(got) == 1 and got[0]["line"] == STORE and got[0]["session_id"] == str(s.session_id)


class _RawLines:
    def __init__(self, out: str) -> None:
        self.out = out
        self.asked: List[int] = []

    def store_lines_since(self, ms: int) -> str:
        self.asked.append(ms)
        return self.out


def test_f4_the_entry_keeps_the_lines_own_time_and_is_recorded_once():
    from server.app.services.session_memory import SessionMemoryMixin  # noqa: PLC0415
    safety_net.reset()
    s = SessionMemoryMixin.__new__(SessionMemoryMixin)
    s.session_id = "sess-1"
    s.backend = type("B", (), {"raw": _RawLines("1700000000000\tRun out of store - interrupting threads")})()
    assert memory_suspension.store_line(s, 1.0) == "Run out of store - interrupting threads"
    assert memory_suspension.store_line(s, 1.0) == "Run out of store - interrupting threads"
    got = _out_of_store()
    assert len(got) == 1, got  # read twice, recorded once
    assert got[0]["line_at"] == 1700000000.0 and got[0]["session_id"] == "sess-1"


def _keys(x: Any) -> List[str]:
    if isinstance(x, dict):
        return [k for k, v in x.items() for k in [k, *_keys(v)]]
    if isinstance(x, list):
        return [k for v in x for k in _keys(v)]
    return []


def test_f4_no_pid_in_the_memory_facts(proc, client):  # noqa: F811
    """NET3-11: the ladder's entries name the class and the value, never a process id."""
    safety_net.reset()
    assert oom_ranking.rank_session(_Sess(PROVER_A, leased=True))
    body = client.get("/api/v1/memory").json()
    assert [a for a in body["safety_net"]["actions"] if a["kind"] == "oom_score_adj"]
    assert "pid" not in _keys(body), body["safety_net"]


# ---- F5 (NET3-10) --------------------------------------------------------------------------


def test_f5_the_turnkey_image_keeps_the_code_defaults_lease_age():
    """The turnkey image set 600 s while .env.example and the code say 7200 (round 2 fixes F5)."""
    import re  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415
    root = Path(__file__).resolve().parents[1]
    code = re.search(r'ISABELLE_MAX_LEASE_AGE", "(\d+)"', (root / "server/app/core/config.py").read_text())
    for place in ("deploy/Dockerfile.export", ".env.example"):
        got = re.findall(r"ISABELLE_MAX_LEASE_AGE=(\d+)", (root / place).read_text())
        assert code and got and all(v == code.group(1) for v in got), (place, got)


# ---- F6: F2's seven surviving mutants (NET3-8) and F6's last_gc_at (NET3-13) ----------------

from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: E402
from tests.test_memory_api import LEASE, SID  # noqa: E402
from tests.test_round2_fixes_memory import STORE, _step, _two_clients, _with_store_line  # noqa: E402

PLAIN = SmallStepExecuteResult(success=False, error="Interrupt", subgoals=[], execution_time=0.1,
                               in_node=True, inserted=True)  # below critical: no memory error
FAILED_CHUNK = {"report": {"success": False, "timed_out": False, "commands": [
    {"i": 0, "line": 1, "kind": "lemma", "status": "ok", "messages": []},
    {"i": 1, "line": 2, "kind": "by", "status": "failed",
     "messages": [{"sev": "error", "text": "Interrupt"}]}]}, "execution_time": 0.2}
DOC = {"text": "theory T imports Main begin lemma x: True by auto end"}


def _chunk(client: Any) -> Any:
    return client.post(f"/api/v1/sessions/{SID}/verify_chunk", json={"chunk": "lemma x: True by auto"},
                       headers=LEASE)


def _load(client: Any) -> Any:
    return client.put(f"/api/v1/sessions/{SID}/document", json=DOC, headers=LEASE)


def _dead_prover(s: Any, tmp_path: Any, monkeypatch: Any) -> None:
    from server.app.services import memory_monitor as mm  # noqa: PLC0415
    (tmp_path / "proc-empty").mkdir()
    monkeypatch.setattr(mm, "_PROC_ROOT", str(tmp_path / "proc-empty"))
    s.record_mem_stats({"pid": "999", "size_heap": "1"})  # pid known, process gone


def test_f6_m2a_a_line_from_before_the_call_does_not_count(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    before = time.time() - 60
    s.store_lines_since = lambda since: [STORE] if since <= before else []  # type: ignore
    s.canned_step = PLAIN
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["success"] is False, r.json()  # a plain failure


def test_f6_m2b_the_jvm_is_asked_in_milliseconds():
    from server.app.services.session_memory import SessionMemoryMixin  # noqa: PLC0415
    s = SessionMemoryMixin.__new__(SessionMemoryMixin)
    raw = _RawLines("")
    s.backend = type("B", (), {"raw": raw})()
    assert s.store_lines_since(1700000000.5) == [] and raw.asked == [1700000000500]


def test_f6_m2c_a_failed_chunk_whose_prover_printed_the_line_is_a_memory_error(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_chunk = FAILED_CHUNK
    r = _chunk(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["memory_scope"] == "prover_cap" and STORE in body["detail"], body


def test_f6_m2d_a_failed_load_whose_prover_printed_the_line_is_a_memory_error(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)
    s.canned_step = PLAIN
    r = _load(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["state"] == "reset" and STORE in body["detail"], body


def test_f6_m2e_a_chunk_whose_prover_died_after_the_line_is_a_memory_error(api, tmp_path, monkeypatch):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _dead_prover(s, tmp_path, monkeypatch)
    _with_store_line(s, "Failed to recover - exiting")
    body = _chunk(api(mgr)).json()
    assert body.get("error") == "memory_pressure" and body["state"] == "discarded", body
    assert mgr.discarded == [SID]


def test_f6_m2f_a_load_whose_prover_died_after_the_line_is_a_memory_error(api, tmp_path, monkeypatch):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _dead_prover(s, tmp_path, monkeypatch)
    _with_store_line(s, "Failed to recover - exiting")
    body = _load(api(mgr)).json()
    assert body.get("error") == "memory_pressure" and body["state"] == "discarded", body
    assert mgr.discarded == [SID]


def test_f6_m2i_a_step_that_succeeded_is_no_memory_error_whatever_stderr_says(api):  # noqa: F811
    s, _other, mgr = _two_clients("ok")
    _with_store_line(s)  # Poly/ML recovered: the step's own answer stands
    s.canned_step = SmallStepExecuteResult(success=True, error=None, subgoals=[], execution_time=0.1,
                                           in_node=True, inserted=True)
    r = _step(api(mgr))
    assert r.status_code == 200 and r.json()["success"] is True, r.json()


def test_f6_m6c_a_sessions_row_carries_its_last_gc_values():
    _sm, s = _manager()
    vars(s)["last_gc_at"], vars(s)["gc_freed_mb"] = 1700000000.0, 512.0
    row = s.memory_fields()
    assert row["last_gc_at"] == 1700000000.0 and row["gc_freed_mb"] == 512.0
