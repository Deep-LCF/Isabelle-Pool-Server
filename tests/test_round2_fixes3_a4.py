"""The final check's memory and time rules (third fix round A4: FILL4-2, -3, -4, -8; owner,
2026-11-23, decisions 1 = (a) and 4).

The reviewer's scratch tests (``r4audit_FILL/test_fill_r4.py`` ``test_r2…``, ``test_r3…``,
``test_r4…``, ``test_r6…``, ``test_r8…``), copied here and inverted: each asserted what the job did
wrong at ``840b3f5``. Also the surviving mutants F1, F2 (``why_not``'s mark and tier), F8 (the
final load's memory error) and S2 (``_end_fill`` loads after a stop or a lost session).
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Dict, List

from server.app.services import fill_final, memory_suspension
from server.app.services import fill_sorries as fs
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer
from tests.test_fill_sorry_fix2 import _ans, _chain
from tests.test_isolation_round import FakeClock

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _slow_loads(sess: Any, starts: List[float], delay: float = 0.3) -> None:
    plain = sess.load_document

    def load(text: str, *a: Any, **k: Any) -> Any:
        starts.append(time.time())
        time.sleep(delay)
        return plain(text, *a, **k)

    sess.load_document = load  # type: ignore[method-assign]


# --- FILL4-2: a suspension that begins during the first final load --------------------------------


def _suspended_in_the_first_load(tier: str) -> Any:
    """_chain: a (clean), b from a, c from b; the final check refuses b, so a second load would
    follow. While the first load runs, another session's memory error suspends every session
    (the job's session is in the pool, so it is marked); the tier is ``tier`` then."""
    sess = _chain({(2, "using a by simp"): _ans(rests=["x"]), (5, "using b by simp"): _ans()})
    starts: List[float] = []
    _slow_loads(sess, starts)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        mgr._lock, mgr._lru = threading.Lock(), {sess.session_id: sess}  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: len(starts) >= 1)
        mgr.memory.last_state = "critical"
        s = memory_suspension.suspend_all(mgr, "a step of another session ran out of memory (Out of memory)")
        mgr.memory.last_state = tier
        await _until(lambda: job.status in TERMINAL)
        return s, job

    s, job = asyncio.run(go())
    return s, job, starts


def test_r2_no_second_final_load_starts_after_a_suspension_began() -> None:
    """The mark alone stops the second load (the tier is back below critical): kills F1."""
    s, job, starts = _suspended_in_the_first_load("ok")
    body = job.to_dict()
    assert len(starts) == 1 and not [t for t in starts if t > s.since]  # no load after it
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and fc["loads"] == 1 and "suspended" in fc["reason"]
    a, b, c = body["results"]
    assert b["outcome"] == c["outcome"] == "rests_on_sorry" and c["confirmed"] is False
    assert a["outcome"] == "proved" and a["confirmed"] is False


def test_a4_the_critical_tier_alone_stops_the_final_load() -> None:
    """No mark; the tier turns critical as the last step ends, memory management on: no final load
    (kills F2)."""
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.hammer
    holder: Dict[str, Any] = {}

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        out = plain(s, i, g, isar)
        if i == 4:
            holder["mgr"].memory.last_state = "critical"
        return out

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        holder["mgr"] = mgr
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert body["final_check"]["status"] == "not_run" and body["final_check"]["reason"] == "memory is critical"
    assert sess.loads == [] and body["results"][1]["outcome"] == "rests_on_sorry"


# --- FILL4-3: the final load's own memory error ---------------------------------------------------


class _OomSess(_CheckSess):
    """The final load fails; Poly/ML's own out-of-store line is on the prover's stderr (F2), the
    load's own error says nothing of memory. The reset is the backend's."""

    def __init__(self, *a: Any, **k: Any) -> None:
        super().__init__(*a, **k)
        self.resets = 0
        self.since: List[float] = []

        class _Raw:
            def reset(_self) -> None:  # noqa: N805
                self.resets += 1

        self.backend = type("B", (), {"raw": _Raw()})()

    def _call_backend(self, fn: Any, timeout: float = 0.0) -> Any:
        return fn()

    def _reset_bookkeeping(self) -> None:
        pass

    def store_lines_since(self, since: float) -> List[str]:
        self.since.append(since)
        return ["Run out of store - interrupting threads"] if self.pass2 else []

    def load_document(self, text: str, *_a: Any, **_k: Any) -> Any:
        self.loads.append(time.time())
        self.pass2 = True
        self.last_chunk_report = {"report": {"success": False, "error": "Interrupt", "commands": []}}
        return type("R", (), {"success": False, "error": "Interrupt", "timed_out": False})()


class _CriticalMgr(tir._FMgr):  # pylint: disable=protected-access
    def memory_facts(self, snap: Any = None) -> Dict[str, Any]:
        return {"state": "critical", "retry_after_s": 5}


def test_r3_a_memory_error_of_the_final_load_at_critical_suspends_every_session() -> None:
    """The tier was below critical when the check began and is critical when its load runs out
    of memory: the load's own out-of-store line (read since the load began) counts, the document
    is reset, and the server-wide part runs as for a fill step's memory error (kills F8)."""
    sess = _OomSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                     (4, "using b by simp"): _ans(proves=["c"], rests=["b"])},
                    probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                    hammer=_hammer({2: "using a by simp", 4: "using b by simp"}))

    async def go() -> Any:
        mgr = _CriticalMgr()
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return mgr, job

    mgr, job = asyncio.run(go())
    body = job.to_dict()
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "out of memory" in fc["reason"] and "Run out of store" in fc["reason"]
    assert sess.resets == 1
    assert sess.since and sess.since[-1] >= sess.loads[-1] - 1.0  # read since the load began
    assert getattr(mgr, "memory_suspension", None) is not None  # the server-wide part ran
    assert body["results"][1]["outcome"] == "rests_on_sorry" and body["status"] == "error"


# --- FILL4-4: max_total_s bounds the final check --------------------------------------------------


def test_r4_no_final_load_starts_after_max_total_s() -> None:
    """c's step starts in time and ends past max_total_s (a fake clock): no final load; the rows
    that waited for it are not proved and name max_total_s; a clean row stays proved, not
    confirmed."""
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    slow = sess.hammer
    clock = FakeClock()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            clock.advance(0.7)  # c's step ends after max_total_s
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                                    max_total_s=0.5))
        await _until(lambda: job.status in TERMINAL)
        return job

    with clock:
        job = asyncio.run(go())
    body = job.to_dict()
    a, b, c = body["results"]
    assert sess.loads == []
    assert body["final_check"]["status"] == "not_run" and "max_total_s" in body["final_check"]["reason"]
    assert a["outcome"] == "proved" and a["confirmed"] is False
    assert b["outcome"] == c["outcome"] == "rests_on_sorry"
    assert "max_total_s" in b["reason"] and "max_total_s" in c["reason"]


def test_a4_the_eta_counts_the_final_check_and_no_step_during_it() -> None:
    """While the job's steps run, the ETA adds the final check still to run; during the check it
    is the check alone (FILL4-4; the reviewer's R5 read 35 s for steps that never run)."""
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    starts: List[float] = []
    _slow_loads(sess, starts)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                         first_load_s=2.0)
        before = job.eta(0.0)  # nothing ran yet: the steps, and a check of no row yet
        await _until(lambda: job.final_phase)
        mid = job.to_dict()
        await _until(lambda: job.status in TERMINAL)
        return job, before, mid

    job, before, mid = asyncio.run(go())
    steps = 3 * (job.timeout_s + fs.STEP_OVERHEAD_S)
    assert before["worst"] == round(steps + 2 * fill_final.wait_s(job, 0), 1)
    assert before["typical"] == round(3 * fs.TYPICAL_STEP_S + 2.0, 1)
    assert mid["eta_s"] == {"worst": round(2 * fill_final.wait_s(job, 3), 1),
                            "typical": round(2.0 + 3 * fill_final.TYPICAL_CHECK_S, 1)}
    assert job.to_dict()["eta_s"] == {"worst": 0.0, "typical": 0.0}


# --- FILL4-8: memory management off ---------------------------------------------------------------


def test_r8_management_off_the_final_check_loads_at_critical() -> None:
    """Owner Q8 / decision 4: with memory management off, the check reads no tier."""
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        mgr.memory_management_enabled = False
        mgr.memory.last_state = "critical"
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert body["final_check"]["status"] == "confirmed" and len(sess.loads) == 1
    assert [(r["outcome"], r["confirmed"]) for r in body["results"]] == [("proved", True)] * 3


# --- a lost helper session (owner, decision 4) ----------------------------------------------------


def _lost(helper_lost: bool) -> Any:
    """parallel=2. The main session proves a (try0) and then c from a (depends_on [a]); one step
    returns the hook's prover_died override (G19): the helper's (``helper_lost``) or the main
    session's own."""
    from server.app.services import fill_sorries  # pylint: disable=import-outside-toplevel
    sess = _CheckSess({(0, "by simp"): _ans(proves=["a"]), (4, "using a by simp"): _ans(proves=["c"], rests=["a"])},
                      final={(4, "using a by simp"): _ans(proves=["c"])},  # its host in the patched text
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                      hammer=_hammer({4: "using a by simp"}),
                      reload_report={"success": True, "commands": [
                          C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 14),
                          C(4, "lemma", 3), C(5, "using", 3, 14), C(6, "by", 3, 22)]})

    class _Slow(tir._FSess):  # pylint: disable=protected-access
        def fill_probe_at_command(self, *a: Any) -> Any:
            time.sleep(0.6)
            return tir.ATOM

    helper = _Slow()
    helper.last_chunk_report = {"report": {"success": True, "commands": tir.THREE_CMDS}}
    helper.load_document = lambda *a, **k: type("R", (), {"success": True})()  # type: ignore[method-assign]
    real = fill_sorries.run_with_memory_hooks
    dying = helper if helper_lost else sess

    def hooks(fn: Any, s: Any, m: Any) -> Any:
        out = real(fn, s, m)
        if s is dying and s.calls and (helper_lost or s.calls[-1][1] == 4):
            return None, "prover_died"
        return out

    class _M(tir._FMgr):  # pylint: disable=protected-access
        async def acquire_session(self, **_k: Any) -> Any:
            return helper, False, "HL"

        def release_session(self, *_a: Any) -> bool:
            return True

    async def go() -> Any:
        mgr = _M()
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1, parallel=2)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    fill_sorries.run_with_memory_hooks = hooks
    try:
        job = asyncio.run(go())
    finally:
        fill_sorries.run_with_memory_hooks = real
    return job, sess


def test_r6_a_lost_helper_does_not_stop_the_final_check() -> None:
    """The helper's step meets a dead prover; the job's own session is intact: the final check
    runs there and confirms c."""
    job, sess = _lost(helper_lost=True)
    body = job.to_dict()
    assert body["status"] == "error" and "helper session" in body["error"]
    assert body["final_check"]["status"] == "confirmed" and len(sess.loads) == 1
    a, _b, c = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is True
    assert c["outcome"] == "proved" and c["confirmed"] is True and "using a by simp" in body["patched_text"]


def test_a4_a_lost_own_session_runs_no_final_check() -> None:
    """The job's own prover dies: no load (kills S2: ``_end_fill`` loads after a lost session)."""
    job, sess = _lost(helper_lost=False)
    body = job.to_dict()
    assert body["status"] == "error" and "job's session was discarded" in body["error"]
    assert body["final_check"]["status"] == "not_run" and sess.loads == []
