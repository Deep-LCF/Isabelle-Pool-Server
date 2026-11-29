"""Why a fill job stopped, and why its final check did not run, as fields (fourth fix round C1;
owner, 2026-11-23, Q4: "the server states a memory stop as a field; the LSP reads only fields, no
phrases"; EVAL5-3: a release, a close and the reap give distinct causes and reasons).

The contract the LSP MCP is built against (``server/app/fill/fill_ends.py``):
- ``stopped_by`` on the job's status body and on the 404 ``fill_job`` record: null when the job
  ended by itself; else ``memory_error``, ``cancel``, ``release``, ``close``, ``reap`` or
  ``session_lost``;
- ``final_check.cause``: null when the check confirmed or was not needed; else ``max_total_s``,
  ``memory_error``, ``release``,
  ``close``, ``reap``, ``session_lost``, ``job_error``, ``load_failed`` or ``second_check``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.core.config import Server
from server.app.errors import Retry, SessionBusyError, State, StrictRefused
from server.app.fill import (
    fill_cuts,
    fill_ends,
    fill_final,
    fill_rows,
    fill_splits,
)
from server.app.fill import (
    fill_sorries as fs,
)
from server.app.fill import (
    fill_stages as st,
)
from server.app.fill.fill_ends import StoppedBy
from server.app.main import app
from tests.api.test_outcomes import _Releasing
from tests.fill import test_fill_isolation as tir
from tests.fill import test_fill_routes as tfr
from tests.fill.test_fill_end_record import _GoneMgr, _register
from tests.fill.test_fill_final import THREE_PATCHED, _ans, _chain, _failed
from tests.fill.test_fill_final_load_rules import _CriticalMgr, _OomSess
from tests.fill.test_fill_isolation import FakeClock
from tests.fill.test_fill_job import _cmd, _JobMgr, _Session
from tests.fill.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.fill.test_fill_splits import _ProbeSession
from tests.fill.test_fill_stages import _job
from tests.memory.test_memory_api import LEASE, SID, _session, api  # noqa: F401  (harness)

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
        "memory_error",
        "cancel",
        "release",
        "close",
        "reap",
        "session_lost",
    }
    assert {w.value for w in fill_ends.CheckCause} == {
        "max_total_s",
        "memory_error",
        "release",
        "close",
        "reap",
        "session_lost",
        "job_error",
        "load_failed",
        "second_check",
        "late_proof",
    }  # seventh round item 5 (LEMMA8-6): a proof that arrived after the final load
    # an end that stops the job keeps the check from running under the same word; a DELETE runs it
    for by in fill_ends.StoppedBy:
        cause = fill_ends.check_cause(by)
        assert (cause is None) if by is fill_ends.StoppedBy.CANCEL else cause.value == by.value


# --- the job ended by itself: no stopped_by -------------------------------------------------------


def test_c1_a_job_that_ends_by_itself_and_confirms_has_no_stop_and_no_cause() -> None:
    sess = _chain()
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert _fields(body) == (None, "confirmed", None)


def test_c1_a_job_with_nothing_to_check_says_not_needed_with_no_cause() -> None:
    sess = _CheckSess({}, hammer=_hammer({}))
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS).to_dict()
    assert _fields(body) == (None, "not_needed", None)


def test_c1_a_running_job_says_no_stop_and_its_running_check_no_cause() -> None:
    sess = _chain()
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
    sess = _chain()
    slow, clock = sess.hammer, FakeClock()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            clock.advance(0.7)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(
            tir._start(  # pylint: disable=protected-access
                mgr,
                sess,
                tir.THREE,
                tir.THREE_CMDS,
                try0_s=1,
                max_total_s=0.5,
            )
        )
        await _until(lambda: job.status in TERMINAL)
        return job

    with clock:
        body = asyncio.run(go()).to_dict()
    assert _fields(body) == (None, "not_run", "max_total_s")


def test_c1_the_final_load_s_own_memory_error_below_critical() -> None:
    """A prover at its own cap (the tier ok): the job ended by itself; its check says
    memory_error."""
    sess = _OomSess(
        {(0, "by simp"): _ans(), (2, "using a by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=_hammer({2: "using a by simp"}),
    )

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert _fields(body) == (None, "not_confirmed", "memory_error")


def test_c1_the_final_load_s_own_memory_error_at_critical_is_the_jobs_own() -> None:
    sess = _OomSess(
        {(0, "by simp"): _ans(), (2, "using a by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=_hammer({2: "using a by simp"}),
    )

    async def go() -> Any:
        mgr = _CriticalMgr()
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return mgr, job

    mgr, job = asyncio.run(go())
    assert getattr(mgr, "memory_suspension", None) is None  # no server-wide part (①)
    assert _fields(job.to_dict()) == (None, "not_confirmed", "memory_error")  # as below critical


def test_c1_a_load_that_timed_out_or_was_refused_says_load_failed() -> None:
    sess = _chain(report=dict(THREE_PATCHED, timed_out=True))
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert _fields(body) == (None, "not_confirmed", "load_failed")
    sess2 = _chain()
    plain = sess2.load_document

    def refuse(text: str, *a: Any, **k: Any) -> Any:
        plain(text, *a, **k)
        raise StrictRefused(
            ["the strict check refused the reload (x); the document was reset"], State.RESET
        )

    sess2.load_document = refuse  # type: ignore[method-assign]
    body2 = _run_job(sess2, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert _fields(body2) == (None, "not_confirmed", "load_failed")


def test_c1_a_second_check_that_disagrees() -> None:
    text = 'lemma a: "A" sorry\nlemma b: "B" sorry\nlemma c: "C" sorry\nlemma d: "D" sorry\n'
    cmds = tir.THREE_CMDS + [C(6, "lemma", 4), C(7, "sorry", 4, 14)]
    patched = {
        "success": True,
        "commands": THREE_PATCHED["commands"]
        + [C(8, "lemma", 4), C(9, "using", 4, 14), C(10, "by", 4, 22)],
    }
    sess = _CheckSess(
        {
            (0, "by simp"): _ans(),
            (2, "using a by simp"): _ans(),
            (4, "using a by simp"): _ans(),
            (6, "using a by simp"): _ans(),
        },
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM, 6: tir.ATOM},
        hammer=_hammer({2: "using a by simp", 4: "using a by simp", 6: "using a by simp"}),
        reload_report=patched,
    )
    loads = [_failed(patched, 4), _failed(patched, 7)]  # load 1 rejects b's proof, load 2 c's
    plain = sess.load_document

    def load(text_: str, *a: Any, **k: Any) -> Any:
        out = plain(text_, *a, **k)
        sess.last_chunk_report = {"report": loads[min(len(sess.loads), 2) - 1]}
        return out

    sess.load_document = load  # type: ignore[method-assign]
    body = _run_job(sess, text, cmds, try0_s=1).to_dict()
    assert _fields(body) == (None, "not_confirmed", "second_check")


def test_c1_the_job_s_own_exception_says_job_error() -> None:
    sess = _chain()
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
        return {
            "found": True,
            "subgoals": 1,
            "results": [f"Try this: using {'a' if i == 2 else 'b'} by simp (1 ms)"],
        }

    sess = _chain()
    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        assert await mgr.fill.cancel_job(sess.session_id, sess, final=final, **kw)
        return job.to_dict()

    return asyncio.run(go())


def test_c1_a_delete_says_cancel_and_runs_the_check() -> None:
    body = _stopped(True)
    assert _fields(body) == ("cancel", "confirmed", None)


def test_c1_a_release_a_close_and_the_reap_say_which_with_distinct_reasons() -> None:
    bodies = {
        by: _stopped(False, stopped_by=by)
        for by in (fill_ends.StoppedBy.RELEASE, fill_ends.StoppedBy.CLOSE, fill_ends.StoppedBy.REAP)
    }
    reasons = set()
    for by, body in bodies.items():
        assert _fields(body) == (by.value, "not_run", by.value)
        assert body["status"] == "cancelled"
        reasons.add(body["final_check"]["reason"])
        assert (body["results"][1]["outcome"], body["results"][1]["confirmed"]) == ("proved", None)
    assert len(reasons) == 3  # EVAL5-3: each end its own words


def test_c1_a_discard_s_404_record_says_session_lost() -> None:
    holder: Dict[str, Any] = {}
    sess = _chain()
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
            app.dependency_overrides[get_session_manager] = (lambda m: lambda: m)(mgr)
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post(
                    f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                    json={"text": tfr.TEXT},
                    headers=tfr.LEASE,
                )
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
        app.dependency_overrides[get_session_manager] = (lambda m: lambda: m)(mgr)
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post(
                f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                json={"text": tfr.TEXT},
                headers=tfr.LEASE,
            )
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
        job = sm.fill.start_fill(
            sess,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
        await asyncio.sleep(0.01)
        sm.max_lease_age = 0.0
        sess.last_activity = 0.0
        await sm.sweep.cleanup_once()
        out.append(job.to_dict())

    asyncio.run(go())
    body = out[0]
    # the reap lands during the first step: nothing to check, so the check was not needed (fifth
    # fix round A4, RV6-2); the reap's own words with a proof to check: the release/close test
    assert body["stopped_by"] == "reap"
    assert (body["final_check"]["status"], body["final_check"]["cause"]) == ("not_needed", None)
    assert all("lease ended" not in str(r["reason"]) for r in body["results"])


# The fill job's Lows of the fifth fix round (A4): FILL6-2, FILL6-3, FILL6-4, RV6-2
# (``claude-work/2026-11-24-review-round2-fixes4/FILL.md``; scratch tests
# ``r6audit_FILL/test_fill_r6.py``, inverted here). The test gaps A2-m3, A2-m5, A5-m3, A6-m1 went
# with the final re-read and the waiting state (design A of the replacement round, owner
# 2026-11-24); A2-m5's rule (the load loads the plan's text) is
# ``tests/test_round2_fixes4_a2.py``'s.

NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}


# --- FILL6-2: per_subgoal masks only the rows that are not proved after a proof was found ---------


def _two_subgoal_job(status: str, outcome: str) -> fs.FillJob:
    job = fs.FillJob(
        session_id="s",
        text='lemma a: "A & B" sorry\n',
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets([C(0, "lemma", 1), C(1, "sorry", 1, 18)]),
    )
    row = job.results[0]
    row.subgoals, row.outcome = 2, outcome
    row.per_subgoal = [fs.StepResult(1, "proved", "by simp", ms=10)]
    job.status = status
    return job


def test_fill6_2_a_running_targets_proved_subgoal_keeps_its_method() -> None:
    row = _two_subgoal_job("running", fs.OUTCOME_SKIPPED).to_dict()["results"][0]
    assert row["outcome"] == "pending"
    assert row["per_subgoal"] == [{"i": 1, "outcome": "proved", "method": "by simp", "ms": 10}]


def test_fill6_2b_a_cancelled_targets_proved_subgoal_keeps_its_method() -> None:
    job = _two_subgoal_job("cancelled", fs.OUTCOME_SKIPPED)
    job.results[0].reason = "cancelled before this sorry was tried"
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "skipped"
    assert row["per_subgoal"] == [{"i": 1, "outcome": "proved", "method": "by simp", "ms": 10}]


def test_fill6_2_control_a_row_not_proved_after_a_proof_was_found_still_masks_it() -> None:
    for outcome in ("rests_on_sorry", "error"):
        row = _two_subgoal_job("done", outcome).to_dict()["results"][0]
        assert row["per_subgoal"] == [{"i": 1, "outcome": outcome, "method": None, "ms": 10}], (
            outcome
        )


# --- FILL6-3: a poisoned job's own discard closes the job -----------------------------------------


def test_fill6_3_a_poisoned_jobs_own_discard_closes_the_job(monkeypatch: Any) -> None:
    """A step raises SessionPoisoned: _run_fill's ``except Exception`` discards the session in a
    thread, and the discard (``note_ended`` -> ``cancel_job_nowait``) cancels the job's task on that
    very await. The job is closed as a discard closes it: status ``error``, ``ended`` set, its
    final check settled (nothing to check: ``not_needed``, RV6-2), ``stopped_by: session_lost``."""
    from server.app.errors import SessionPoisoned  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.gateway import backend_waits  # pylint: disable=import-outside-toplevel

    async def boom(*_a: Any, **_k: Any) -> None:
        raise SessionPoisoned("py4j network error")

    def discard(_exc: BaseException, session: Any, mgr: Any, _why: str) -> bool:
        mgr.fill.cancel_job_nowait(session.session_id)  # what discard_dead's note_ended does
        time.sleep(0.05)  # the close of the dead session
        return True

    monkeypatch.setattr(fill_stages, "run_pass", boom)
    monkeypatch.setattr(backend_waits, "discard_if_poisoned", discard)
    sess = _CheckSess({})

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        await asyncio.sleep(0.05)
        return job

    job = asyncio.run(go())
    assert job.task.cancelled()
    assert job.status == "error" and job.ended.is_set()
    assert job.final_check is not None and job.final_check["status"] == "not_needed"
    assert job.stopped_by is StoppedBy.SESSION_LOST
    assert all(r.reason for r in job.results)  # every untried row says why


# --- FILL6-4 and A1-m4: a reclosed split keeps its leaves' own "not tried" cause ------------------


def _split_job() -> Tuple[fs.FillJob, Any, List[Any]]:
    """lemma a (t0) proved; lemma c (t1) split into 3 leaves: leaf 1 proved, leaf 2 tried (none),
    leaf 3 not tried (the job was cancelled)."""
    text = 'lemma a: "A" sorry\nlemma c: "C & D & E" sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "sorry", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 22)]
    job = fs.FillJob(
        session_id="s",
        text=text,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(cmds),
    )
    t0, t1 = job.results
    t0.outcome, t0.replacement = "proved", "by simp"
    t1.stage, t1.split_k, t1.shape = fill_splits.STAGE_SPLIT, 3, "conj"
    leaves = [
        fs.TargetResult(
            target=fs.SorryTarget(
                index=10 + 2 * i,
                host_index=9 + 2 * i,
                line=3 + i,
                node_line=4 + i,
                col=9,
                end_col=14,
                host_kind="subgoal",
            )
        )
        for i in range(3)
    ]
    leaves[0].outcome, leaves[0].replacement = "proved", "by simp"
    leaves[1].outcome = "none"
    leaves[2].reason = "the job was cancelled before this leaf was tried"
    job.leaf_results, job.leaves_by_split = leaves, {t1.target.index: leaves}
    job.splits_closed = True
    fill_splits.close_split(t1, leaves, fill_splits.methods_of(t1, leaves), "the job was cancelled")
    return job, t1, leaves


def test_fill6_4_a_reclosed_split_keeps_the_leaves_own_not_tried_cause() -> None:
    """The final load rejects leaf 1's proof: the split is closed again with its leaves' own "not
    tried" cause, and says why the load took a leaf's proof."""
    from tests.fill import test_fill_row_model as a3  # pylint: disable=import-outside-toplevel

    job, t1, leaves = _split_job()
    assert t1.reason == "split into 3 leaves, 1 proved; 1 not tried (the job was cancelled)"
    cmd = a3.cmd
    final = {
        "success": False,
        "commands": [
            cmd(0, "lemma", 1),
            cmd(1, "by", 1, 14),
            cmd(2, "lemma", 2),
            cmd(3, "apply", 2, 22),
            cmd(4, "subgoal", 3),
            cmd(5, "by", 3, 9, "failed", "Failed to apply proof method"),
            cmd(6, "subgoal", 4),
            cmd(7, "sorry", 4, 9),
            cmd(8, "subgoal", 5),
            cmd(9, "sorry", 5, 9),
            cmd(10, "done", 6),
        ],
    }
    again = {
        "success": True,
        "commands": [
            cmd(0, "lemma", 1),
            cmd(1, "by", 1, 14),
            cmd(2, "lemma", 2),
            cmd(3, "sorry", 2, 22),
        ],
    }
    asyncio.run(fill_final.run(tir._FMgr().fill, job, a3.Sess({}, [final, again])))  # pylint: disable=protected-access
    assert t1.outcome == "none" and t1.replacement is None
    assert "1 not tried (the job was cancelled)" in t1.reason
    assert "not tried (the final" not in t1.reason
    assert "the final load rejected a leaf's proof" in t1.reason  # why leaf 1 lost its proof
    assert leaves[2].reason == "the job was cancelled before this leaf was tried"
    assert (leaves[0].outcome, leaves[0].confirmed) == ("error", False)
    assert job.final_check["status"] == "dropped"


# --- RV6-2: a release or a close with nothing to check reads not_needed ---------------------------


def _released(by: StoppedBy, *, proofs: bool) -> Dict[str, Any]:
    """c's step is slow; the end lands while it runs. ``proofs``: a and b are found (a proof to
    check); else no row has a proof."""

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 4:
            time.sleep(0.3)
        if proofs and i == 2:
            return {"found": True, "subgoals": 1, "results": ["Try this: using a by simp (1 ms)"]}
        return NONE

    sess = _CheckSess(
        {(0, "by simp"): _ans(), (2, "using a by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp" if proofs else ""), 2: tir.ATOM, 4: tir.ATOM},
        hammer=hammer,
    )

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        assert await mgr.fill.cancel_job(sess.session_id, sess, final=False, stopped_by=by)
        return job.to_dict()

    return asyncio.run(go())


def test_rv6_2_a_release_a_close_and_the_reap_with_nothing_to_check_read_not_needed() -> None:
    for by in (StoppedBy.RELEASE, StoppedBy.CLOSE, StoppedBy.REAP):
        body = _released(by, proofs=False)
        fc = body["final_check"]
        assert body["stopped_by"] == by.value
        assert (fc["status"], fc["cause"], fc["loads"]) == ("not_needed", None, 0), by
    body = _released(StoppedBy.RELEASE, proofs=True)  # control: a proof to check
    assert (body["final_check"]["status"], body["final_check"]["cause"]) == ("not_run", "release")


def test_rv6_2_a_memory_error_with_nothing_to_check_keeps_its_cause() -> None:
    """The memory word stays: after a memory error no new job is advised (owner Q5)."""
    body = _released(StoppedBy.MEMORY_ERROR, proofs=False)
    assert (body["final_check"]["status"], body["final_check"]["cause"]) == (
        "not_run",
        "memory_error",
    )


def test_rv6_2_a_discard_record_with_nothing_to_check_reads_not_needed() -> None:
    """The 404 record of a discard says the same as the job's own end would (``ended_record``)."""
    job = fs.FillJob(
        session_id="s",
        text=tir.THREE,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(tir.THREE_CMDS),
    )
    job.status, job.results[0].outcome = "running", "none"
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    assert record["stopped_by"] == "session_lost"
    assert (record["final_check"]["status"], record["final_check"]["cause"]) == ("not_needed", None)
    job.results[0].outcome, job.results[0].replacement = "proved", "by simp"  # control: a proof
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    assert (record["final_check"]["status"], record["final_check"]["cause"]) == (
        "not_run",
        "session_lost",
    )
    body = dict(job.to_dict(), stopped_by="memory_error")  # a memory error keeps its word
    body["results"] = [dict(r, outcome="none", method=None) for r in body["results"]]
    record = fill_rows.ended_record(body, "the job stopped: its prover ran out of memory")
    assert (record["final_check"]["status"], record["final_check"]["cause"]) == (
        "not_run",
        "memory_error",
    )


# The caller-reporting audit's round C3 (AUDIT.md): a fill job outlives its discarded session
# (G18); a lost session ends the job as an error, not as a cancellation, and says whose session
# it was (G19); every fill row has a reason (G30); a document load whose reset fails discards the
# session and says so (G21).


def test_g19_a_lost_session_is_an_error_that_says_whose() -> None:
    job = _job()
    own = st.lost_session_text(job, SimpleNamespace(session_id=job.session_id), "prover_died")
    helper = st.lost_session_text(job, SimpleNamespace(session_id="other"), "prover_died")
    assert "job's session was discarded" in own and "helper session" in helper
    assert "your own session is intact" in helper
    job.cancelled, job.error = True, own
    fill_cuts.close_rows(job)
    assert job.status == "error"
    assert all(r.reason and "not tried" in r.reason for r in job.results if r.outcome == "skipped")


def test_g19_a_cancelled_job_stays_cancelled() -> None:
    job = _job()
    job.cancelled = True
    fill_cuts.close_rows(job)
    assert job.status == "cancelled"
    assert all(
        r.reason == "cancelled before this sorry was tried"
        for r in job.results
        if r.outcome == "skipped"
    )


# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts:
# tests/live/test_full_operation_live.py. The evaluation side (F6, and G5's tests of F6 and F7) is
# in the evaluation repository.

_CMDS = [_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=12)]


def test_f11_cancel_job_returns_once_the_probe_left_the_session() -> None:
    async def go() -> Any:
        s = _ProbeSession(
            {(2, 1): {"found": True, "subgoals": 1, "results": ["No proof found"]}}, 0.5
        )
        mgr = _JobMgr()
        mgr.fill.start_fill(
            s,
            text="lemma a: A sorry\n",
            commands=_CMDS,
            timeout_s=20,
            max_total_s=600,
            provers="",
            try0_s=5,
            nitpick_s=0,
        )
        await asyncio.sleep(0.1)  # the probe is in its thread now; it never sets ``inflight``
        assert s.in_use
        cancelled = await mgr.fill.cancel_job(s.session_id)
        return cancelled, s.in_use, mgr.fill.fill_status(s.session_id)["status"]

    cancelled, in_use, status = asyncio.run(go())
    assert cancelled and status == "cancelled"
    assert not in_use, "cancel_job returned while the job's probe still held the session"


def test_f11_release_still_busy_after_cancelling_says_the_job_was_cancelled(api) -> None:  # noqa: F811
    class _Busy(_Releasing):
        def release_session(self, session_id: Any, lease_id: str) -> bool:
            raise SessionBusyError("Session is busy and cannot be released")

    r = api(_Busy(_session(), {"status": "running", "filled": 0})).post(
        f"/api/v1/sessions/{SID}/release", headers=LEASE
    )
    body = r.json()
    assert r.status_code == 409 and body["error"] == "session_busy", r.text
    assert body["state"] == "unchanged" and "fill job was cancelled" in body["detail"], body
    assert body["fill_job"]["status"] == "cancelled", body


def test_f11_cancel_reaches_the_job_with_the_callers_session(api) -> None:  # noqa: F811
    seen: Dict[str, Any] = {}

    class _Seen(_Releasing):
        async def cancel_job(self, session_id: Any, session: Any = None, **kw: Any) -> bool:
            seen["session"] = session
            return await super().cancel_job(session_id, session, **kw)

    sess = _session()
    r = api(_Seen(sess, {"status": "running", "filled": 0})).post(
        f"/api/v1/sessions/{SID}/release", headers=LEASE
    )
    assert r.status_code == 200 and r.json()["fill_job"]["status"] == "cancelled", r.text
    assert seen["session"] is sess


def test_f11_the_admin_close_reports_the_job_it_cancelled(api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(Server, "ADMIN_TOKEN", "admin-secret")
    r = api(_Releasing(_session(), {"status": "running", "filled": 0})).delete(
        f"/api/v1/sessions/{SID}", headers={"X-Admin-Token": "admin-secret"}
    )
    body = r.json()
    assert r.status_code == 200 and body["fill_job"]["status"] == "cancelled", r.text
    assert "cancelled" in body["note"], body


def test_f11_an_admin_close_still_busy_says_the_job_was_cancelled(api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(Server, "ADMIN_TOKEN", "admin-secret")

    class _Busy(_Releasing):
        def close_session(self, session_id: Any, **kw: Any) -> bool:
            raise SessionBusyError("Session is busy and cannot be closed")

    r = api(_Busy(_session(), {"status": "running", "filled": 0})).delete(
        f"/api/v1/sessions/{SID}", headers={"X-Admin-Token": "admin-secret"}
    )
    body = r.json()
    assert r.status_code == 409 and body["fill_job"]["status"] == "cancelled", r.text
