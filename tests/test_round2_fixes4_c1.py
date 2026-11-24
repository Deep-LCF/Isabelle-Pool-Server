"""Why a fill job stopped, and why its final check did not run, as fields (fourth fix round C1;
owner, 2026-11-23, Q4: "the server states a memory stop as a field; the LSP reads only fields, no
phrases"; EVAL5-3: a release, a close and the reap give distinct causes and reasons).

The contract the LSP MCP is built against (``server/app/services/fill_ends.py``):
- ``stopped_by`` on the job's status body and on the 404 ``fill_job`` record: null when the job
  ended by itself; else ``memory_error``, ``cancel``, ``release``, ``close``, ``reap`` or
  ``session_lost``;
- ``final_check.cause``: null when the check confirmed or was not needed; else ``max_total_s``,
  ``memory_critical`` (the tier alone, no memory error), ``memory_error``, ``release``,
  ``close``, ``reap``, ``session_lost``, ``job_error``, ``load_failed`` or ``second_check``.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from server.app.dependencies import get_session_manager
from server.app.errors import State, StrictRefused
from server.app.main import app
from server.app.services import fill_ends, memory_suspension
from tests import test_fill_routes as tfr
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _ans, _chain
from tests.test_isolation_round import FakeClock
from tests.test_round2_fixes3_a1 import _GoneMgr, _register
from tests.test_round2_fixes3_a4 import _CriticalMgr, _OomSess

C = tir._cmd  # pylint: disable=protected-access
TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def _fields(body: Dict[str, Any]) -> Any:
    return body["stopped_by"], body["final_check"]["status"], body["final_check"]["cause"]


# --- the words: defined once, the contract the MCP helper builds against --------------------------


def test_c1_the_words_are_the_contract() -> None:
    assert {w.value for w in fill_ends.StoppedBy} == {
        "memory_error", "cancel", "release", "close", "reap", "session_lost"}
    assert {w.value for w in fill_ends.CheckCause} == {
        "max_total_s", "memory_critical", "memory_error", "release", "close", "reap",
        "session_lost", "job_error", "load_failed", "second_check"}
    # an end that stops the job keeps the check from running under the same word; a DELETE runs it
    for by in fill_ends.StoppedBy:
        cause = fill_ends.check_cause(by)
        assert (cause is None) if by is fill_ends.StoppedBy.CANCEL else cause.value == by.value


# --- the job ended by itself: no stopped_by -------------------------------------------------------


def test_c1_a_job_that_ends_by_itself_and_confirms_has_no_stop_and_no_cause() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert _fields(body) == (None, "confirmed", None)


def test_c1_a_job_with_nothing_to_check_says_not_needed_with_no_cause() -> None:
    sess = _CheckSess({}, hammer=_hammer({}))
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS).to_dict()
    assert _fields(body) == (None, "not_needed", None)


def test_c1_a_running_job_says_no_stop_and_its_running_check_no_cause() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.load_document

    def slow(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        return plain(text, *a, **k)

    sess.load_document = slow  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.final_phase)
        mid = job.to_dict()
        await _until(lambda: job.status in TERMINAL)
        return mid

    mid = asyncio.run(go())
    assert _fields(mid) == (None, "running", None)


# --- the final check's own causes -----------------------------------------------------------------


def test_c1_max_total_s_before_the_load() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    slow, clock = sess.hammer, FakeClock()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            clock.advance(0.7)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                                    max_total_s=0.5))
        await _until(lambda: job.status in TERMINAL)
        return job

    with clock:
        body = asyncio.run(go()).to_dict()
    assert _fields(body) == (None, "not_run", "max_total_s")


def test_c1_memory_critical_alone_is_not_a_memory_error() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain, holder = sess.hammer, {}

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
    assert _fields(body) == (None, "not_run", "memory_critical")
    assert body["error"] is None


def test_c1_the_final_load_s_own_memory_error_below_critical() -> None:
    """A prover at its own cap (the tier ok): the job ended by itself; its check says memory_error."""
    sess = _OomSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"])},
                    probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                    hammer=_hammer({2: "using a by simp"}))

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert _fields(body) == (None, "not_confirmed", "memory_error")


def test_c1_the_final_load_s_own_memory_error_at_critical_stops_the_job() -> None:
    sess = _OomSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"])},
                    probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                    hammer=_hammer({2: "using a by simp"}))

    async def go() -> Any:
        mgr = _CriticalMgr()
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return mgr, job

    mgr, job = asyncio.run(go())
    assert getattr(mgr, "memory_suspension", None) is not None
    assert _fields(job.to_dict()) == ("memory_error", "not_confirmed", "memory_error")


def test_c1_a_load_that_timed_out_or_was_refused_says_load_failed() -> None:
    sess = _chain({}, report=dict(THREE_PATCHED, timed_out=True))
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert _fields(body) == (None, "not_confirmed", "load_failed")
    sess2 = _chain({})
    plain = sess2.load_document

    def refuse(text: str, *a: Any, **k: Any) -> Any:
        plain(text, *a, **k)
        raise StrictRefused(["the strict check refused the reload (x); the document was reset"], State.RESET)

    sess2.load_document = refuse  # type: ignore[method-assign]
    body2 = _run_job(sess2, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert _fields(body2) == (None, "not_confirmed", "load_failed")


def test_c1_a_second_check_that_disagrees() -> None:
    text = 'lemma a: "A" sorry\nlemma b: "B" sorry\nlemma c: "C" sorry\nlemma d: "D" sorry\n'
    cmds = tir.THREE_CMDS + [C(6, "lemma", 4), C(7, "sorry", 4, 14)]
    patched = {"success": True, "commands": THREE_PATCHED["commands"] + [
        C(8, "lemma", 4), C(9, "using", 4, 14), C(10, "by", 4, 22)]}
    sess = _CheckSess({(0, "by simp"): _ans(proves=["a"]), (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                       (4, "using a by simp"): _ans(proves=["c"], rests=["a"]),
                       (6, "using a by simp"): _ans(proves=["d"], rests=["a"])},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM, 6: tir.ATOM},
                      hammer=_hammer({2: "using a by simp", 4: "using a by simp", 6: "using a by simp"}),
                      reload_report=patched)
    answers = {2: [_ans(rests=["x"])], 5: [_ans(), _ans(rests=["y"])], 8: [_ans(), _ans()]}
    first = _CheckSess.fill_check_at_command

    def final_check(index: int, text_: str, check_s: int) -> Any:
        if not sess.pass2 or index not in answers:
            return first(sess, index, text_, check_s)
        queue = answers[index]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    sess.fill_check_at_command = final_check  # type: ignore[method-assign]
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    assert _fields(body) == (None, "not_confirmed", "second_check")


def test_c1_the_job_s_own_exception_says_job_error() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            raise RuntimeError("the backend broke")
        return plain(s, i, g, isar)

    sess.hammer = hammer
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert body["status"] == "error"
    assert _fields(body) == (None, "not_run", "job_error")


# --- ends that stop the job -----------------------------------------------------------------------


def _stopped(final: bool, **kw: Any) -> Dict[str, Any]:
    """b and c are found; c's step is slow: the stop waits for it."""
    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 4:
            time.sleep(0.3)
        return {"found": True, "subgoals": 1, "results": [f"Try this: using {'a' if i == 2 else 'b'} by simp (1 ms)"]}

    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        assert await mgr.cancel_job(sess.session_id, sess, final=final, **kw)
        return job.to_dict()

    return asyncio.run(go())


def test_c1_a_delete_says_cancel_and_runs_the_check() -> None:
    body = _stopped(True)
    assert _fields(body) == ("cancel", "confirmed", None)


def test_c1_a_release_a_close_and_the_reap_say_which_with_distinct_reasons() -> None:
    bodies = {by: _stopped(False, stopped_by=by) for by in (
        fill_ends.StoppedBy.RELEASE, fill_ends.StoppedBy.CLOSE, fill_ends.StoppedBy.REAP)}
    reasons = set()
    for by, body in bodies.items():
        assert _fields(body) == (by.value, "not_run", by.value)
        assert body["status"] == "cancelled"
        reasons.add(body["final_check"]["reason"])
        assert body["results"][1]["outcome"] == "rests_on_sorry"
        assert body["final_check"]["reason"] in body["results"][1]["reason"]
    assert len(reasons) == 3  # EVAL5-3: each end its own words


def test_c1_a_memory_suspension_s_stop_says_memory_error() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    slow = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            time.sleep(0.3)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        mgr._lock, mgr._lru = threading.Lock(), {sess.session_id: sess}  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        mgr.memory.last_state = "critical"
        memory_suspension.suspend_all(mgr, "a step of another session ran out of memory (Out of memory)")
        mid = job.to_dict()
        await _until(lambda: job.status in TERMINAL)
        return mid, job.to_dict()

    mid, body = asyncio.run(go())
    assert mid["stopped_by"] == "memory_error" and mid["stopping"] is True
    assert _fields(body) == ("memory_error", "not_run", "memory_error") and body["status"] == "error"


def test_c1_a_discard_s_404_record_says_session_lost() -> None:
    holder: Dict[str, Any] = {}
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.hammer

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:  # c's step: the prover died (the hook's discard_dead, in the step's thread)
            holder["mgr"].discard_dead(s.session_id, "prover_died")
            return {"found": True, "subgoals": 1, "results": ["No proof found"]}
        return plain(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = _GoneMgr()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    record = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert _fields(record) == ("session_lost", "not_run", "session_lost")
    assert _fields(job.to_dict()) == ("session_lost", "not_run", "session_lost")  # in memory too


# --- the routes and the reaper name their end -----------------------------------------------------


def test_c1_the_release_and_close_routes_answer_with_their_end() -> None:
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    seen: Dict[str, Any] = {}
    try:
        for route in ("close", "release"):
            mgr = tfr._RecordingManager(tfr._Session(delay=0.5))  # pylint: disable=protected-access
            app.dependency_overrides[get_session_manager] = (lambda m: (lambda: m))(mgr)
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post(f"/api/v1/sessions/{tfr.SID}/fill_sorries", json={"text": tfr.TEXT},
                                headers=tfr.LEASE)
                assert r.status_code == 202
                if route == "close":
                    r = client.delete(f"/api/v1/sessions/{tfr.SID}", headers=tfr.LEASE)
                else:
                    r = client.post(f"/api/v1/sessions/{tfr.SID}/release", headers=tfr.LEASE)
                assert r.status_code == 200, r.text
                seen[route] = r.json()["fill_job"]
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved
    assert seen["release"]["stopped_by"] == "release"
    assert seen["close"]["stopped_by"] == "close"
    assert seen["release"]["final_check"]["cause"] == "release"
    assert seen["close"]["final_check"]["cause"] == "close"
    assert seen["release"]["final_check"]["reason"] != seen["close"]["final_check"]["reason"]


def test_c1_the_delete_route_answers_cancel() -> None:
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    try:
        mgr = tfr._Manager(tfr._Session(delay=0.5))  # pylint: disable=protected-access
        app.dependency_overrides[get_session_manager] = (lambda m: (lambda: m))(mgr)
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post(f"/api/v1/sessions/{tfr.SID}/fill_sorries", json={"text": tfr.TEXT},
                            headers=tfr.LEASE)
            assert r.status_code == 202
            r = client.delete(f"/api/v1/sessions/{tfr.SID}/fill_sorries", headers=tfr.LEASE)
            assert r.status_code == 200, r.text
            assert r.json()["stopped_by"] == "cancel"
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved


def test_c1_the_reaper_says_reap() -> None:
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access
    out: List[Any] = []

    async def go() -> None:
        job = sm.start_fill(sess, text=tfr.TEXT, commands=tfr.REPORT["commands"], timeout_s=5,
                            max_total_s=60, provers="")
        await asyncio.sleep(0.01)
        sm.max_lease_age = 0.0
        sess.last_activity = 0.0
        await sm.cleanup_once()
        out.append(job.to_dict())

    asyncio.run(go())
    body = out[0]
    # the reap lands during the first step: nothing to check, so the check was not needed (fifth
    # fix round A4, RV6-2); the reap's own words with a proof to check: the release/close test
    assert body["stopped_by"] == "reap"
    assert (body["final_check"]["status"], body["final_check"]["cause"]) == ("not_needed", None)
    assert all("lease ended" not in str(r["reason"]) for r in body["results"])
