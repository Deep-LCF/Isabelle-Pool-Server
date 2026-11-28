"""The fill job and a dead or starved prover (``docs/MEMORY.md``, "A prover's death"): a helper
whose prover died in its load is discarded, not pooled; a load that timed out carries the memory
facts as fields; the Isar retry's own memory error is the row's;
a split-pass reload that timed out ends the pass."""
from __future__ import annotations

import functools

import asyncio
import time
import uuid
import threading
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from server.app.fill import fill_sorries as fs
from server.app.fill import fill_splits
from server.app.fill import fill_stages as st
from server.app.fill.fill_ends import CheckCause
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.test_fill_stages import _Manager, _Session, _job, run
from tests.memory.test_memory_api import LEASE, SID, api  # noqa: F401  (fixture)
from tests.memory.test_prover_death_routes import EVENTS, Event, Prover, _manager, _session
from tests.prover_fakes import prover_of


def test_a_fill_helper_whose_prover_died_in_its_load_is_discarded_not_pooled() -> None:
    own_prover = Prover(Event("alive"))
    sm = _manager(own_prover)
    own = _session(sm, own_prover)
    helper = _session(sm, Prover(EVENTS["E1_kill_during"]))
    with sm._lock:  # pylint: disable=protected-access
        del sm._lru[helper.session_id]  # pylint: disable=protected-access
    helper.session_id = uuid.uuid4()
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[helper.session_id] = helper  # pylint: disable=protected-access
    released = []

    async def acquire_session(**_kw: Any) -> Any:
        return helper, False, "lease-h"

    async def release_session(sid: Any, lease: Any, **_kw: Any) -> Any:
        released.append(sid)
        return True

    sm.slots = type("Slots", (), {"max_slots": 4})()  # room for one helper
    sm.acquire_session = acquire_session  # type: ignore[method-assign]
    sm.release_session = release_session  # type: ignore[method-assign]
    job = type("J", (), {"parallel": 2, "load_timeout": 30.0, "created_at": time.time(),
                         "max_total_s": 60.0, "text": "theory T imports Main begin\nend\n",
                         "cancelled": False, "session_id": SID, "stopped_by": None,
                         "error": None, "own_memory_error": None, "memory_scope": None})()
    out = asyncio.run(st.acquire_siblings(sm.fill, job, own, 1))
    assert out == [] and released == [], released
    assert helper.session_id not in sm._lru  # pylint: disable=protected-access
    assert "killed by signal 9" in str(sm.missing(helper.session_id)), str(sm.missing(helper.session_id))


@pytest.mark.parametrize("kept", [False, True], ids=["reset", "kept_sync_run"])
def test_the_fill_posts_load_that_timed_out_carries_the_memory_facts(api: Any, kept: bool) -> None:
    """A timed-out load starts no job; it says what it left: ``kept`` when an incremental sync
    kept its run (``background_since``), else ``reset``."""
    p = Prover(Event("alive"))
    sm = _manager(p)
    s = _session(sm, p)
    report = {"report": {"success": False, "timed_out": True, "commands": []}, "execution_time": 30.0}

    def load(*_a: Any, **_k: Any) -> Any:
        s.last_chunk_report = report
        if kept:
            s.background_since = time.time()  # the sync kept its run
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=30.0)

    s.load_document = load  # type: ignore[method-assign]
    body = api(sm).post(f"/api/v1/sessions/{SID}/fill_sorries",
                        json={"text": "theory T imports Main begin\nlemma \"True\" sorry\nend\n"},
                        headers=LEASE).json()
    assert body.get("retry") == "larger_timeout", body
    assert body.get("state") == ("kept" if kept else "reset"), body
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(body), body


def test_the_isar_retrys_memory_error_is_the_rows_and_the_row_is_not_split() -> None:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    failed = fs.StepResult(1, "none", lines=["e: One-line proof reconstruction failed"], subgoals=1)
    starved = fs.StepResult(1, "error", lines=["its prover ran out of memory"], subgoals=1,
                            reason="its prover ran out of memory (Poly/ML: Run out of store - "
                                   "interrupting threads)", cut_by=CheckCause.MEMORY_ERROR)
    m = _Manager([failed, starved])
    s = _Session({"ok": True, "subgoals": 1, "goal": "A ∧ B", "shape": "conj", "split": 2,
                  "try0": "", "nitpick": "none"})
    run(st.run_target(m, job, r, s, None))
    assert m.calls == [(3, 1, False), (3, 1, True)]
    assert r.cut_by is CheckCause.MEMORY_ERROR and "ran out of memory" in (r.reason or ""), r.to_dict()
    assert r.outcome != "split" and r.stage != "split", r.to_dict()


def test_a_split_reload_that_timed_out_ends_the_pass(monkeypatch: Any) -> None:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k = "split", "split", "conj", 2
    r.replacement = fill_splits.split_skeleton(2)

    class S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
        last_chunk_report = None

        def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
            pass

        def _release_request(self) -> None:
            pass

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        def load_document(self, text: str, thy: Any, imports: Any, timeout: Any, report: Any) -> Any:
            self.last_chunk_report = {"report": {"timed_out": True, "commands": [
                {"i": 0, "kind": "lemma", "line": 1}, {"i": 1, "kind": "apply", "line": 2},
                {"i": 2, "kind": "subgoal", "line": 3},
                {"i": 3, "kind": "sorry", "line": 3, "range": {"start": {"col": 9}, "end": {"col": 14}}}]}}
            return SimpleNamespace(success=False, error="timed out")

    m = _Manager([])
    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    run(st.run_split_pass(m, job, S(), None, fs.TargetResult))
    assert m.calls == [] and job.leaf_results == []  # no leaf from the discarded edit
    assert "sorry" in job.patched_text()[0]
    end = job.to_dict()["split_end"]  # the split pass's end, with a timed-out load's facts
    assert end["cause"] == "load_failed" and "timed out" in end["reason"], end
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(end), end
    assert end.get("memory_record") == "unreadable", end  # this fake has no Poly/ML record


def test_a_split_reload_that_timed_out_with_its_record_read_says_no_unread(
        monkeypatch: Any) -> None:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k = "split", "split", "conj", 2
    r.replacement = fill_splits.split_skeleton(2)

    class S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
        last_chunk_report = None

        def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
            pass

        def _release_request(self) -> None:
            pass

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        def store_lines_since(self, _since: float) -> Any:
            return []  # Poly/ML's record read: no out-of-store line

        def load_document(self, text: str, thy: Any, imports: Any, timeout: Any, report: Any) -> Any:
            self.last_chunk_report = {"report": {"timed_out": True, "commands": []}}
            return SimpleNamespace(success=False, error="timed out")

    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    run(st.run_split_pass(_Manager([]), job, S(), None, fs.TargetResult))
    end = job.to_dict()["split_end"]
    assert end["cause"] == "load_failed" and "memory_record" not in end, end


def test_a_split_pass_that_ran_says_no_end() -> None:
    job = _job(text='lemma a: "A"\n  sorry\n')
    assert job.to_dict()["split_end"] is None


def _fill_methods(s: Any) -> None:
    s.fill_queries.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
    s.fill_queries.fill_check_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "checked": True, "skip_proof": False, "oracles": [], "rests_on": [], "error": None}

    def no_probe(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no probe in this fake")

    s.fill_queries.fill_probe_at_command = no_probe  # type: ignore[method-assign]


def test_a_helpers_memory_death_in_its_load_does_not_say_the_job_was_stopped(
        monkeypatch: Any) -> None:
    """A parallel job's helper dies of memory in its load (Poly/ML's words, exit 1); the job's own
    session lives and runs every row: the helper is dropped, and the job ended by itself
    (``stopped_by`` null), as for a helper's death of anything else."""
    from server.app.fill import fill_final  # noqa: PLC0415
    from server.app.sessions.session_class import MemoryAwareSession  # noqa: PLC0415
    from tests import prover_world as W  # noqa: PLC0415
    from tests import test_fill_routes as tfr  # noqa: PLC0415
    from tests.memory.test_memory_api import FACTS  # noqa: PLC0415

    async def no_final(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(fill_final, "run", no_final)  # the final load is not this test's matter
    own_world, help_world = W.World(), W.World()
    help_world.provers[0].pid = 2000
    W.install(monkeypatch, own_world, help_world)
    sm = W.make_manager(FACTS)
    own = W.make_session(sm, own_world)
    _fill_methods(own)
    helper = MemoryAwareSession(session_id=uuid.uuid4(), session_theories=[], loaded_theories=["x"],
                                dependency_key="k", wrapper_theory=None, session_field="HOL",
                                backend=W.Backend(help_world), task_group="default")
    helper.acquire_lease("lease-h")
    helper.prover.record_pid("2000")
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[helper.session_id] = helper  # pylint: disable=protected-access

    def helper_load(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.05)
        help_world.cur.die(1, (W.ROS, W.FTR))  # the helper's prover at its cap: exit 1
        helper.last_chunk_report = {"report": tfr.REPORT}
        return type("R", (), {"success": False, "error": "Interrupt"})()

    helper.load_document = helper_load  # type: ignore[method-assign]

    async def acquire_session(**_kw: Any) -> Any:
        return helper, False, "lease-h"

    sm.acquire_session = acquire_session  # type: ignore[method-assign]
    sm.slots.max_slots = 4

    async def go() -> Any:
        job = sm.fill.start_fill(own, text=tfr.TEXT, commands=tfr.REPORT["commands"], timeout_s=5,
                            max_total_s=60, provers="", parallel=2, isar=False, split=False)
        for _ in range(300):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break
        return sm.fill.fill_status(own.session_id)

    body = asyncio.run(go())
    assert helper.session_id not in sm._lru  # pylint: disable=protected-access  # dropped
    assert "ran out of memory" in str(sm.missing(helper.session_id)), str(sm.missing(helper.session_id))
    assert body["status"] == "done" and body["results"][0]["outcome"] == "proved", body
    assert body.get("stopped_by") is None and body.get("memory_scope") is None, body
    assert body.get("error") is None, body



# --- the job's end words on a death in a step -------------------------------------------------------
def _hosted(sm: Any, world: Any, sid: Any = None, lease: str = "lease-h") -> Any:
    from server.app.sessions.session_class import MemoryAwareSession  # noqa: PLC0415
    from tests import prover_world as W  # noqa: PLC0415
    s = MemoryAwareSession(session_id=sid or uuid.uuid4(), session_theories=[],
                           loaded_theories=["x"], dependency_key="k", wrapper_theory=None,
                           session_field="HOL", backend=W.Backend(world), task_group="default")
    s.acquire_lease(lease)
    s.prover.record_pid(str(world.cur.pid))
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s


def _two_sorries() -> Any:
    from tests import test_fill_routes as tfr  # noqa: PLC0415
    text = tfr.TEXT + 'lemma b: "B" sorry\n'
    commands = list(tfr.REPORT["commands"]) + [
        {"i": 6, "kind": "lemma", "line": 3, "node_line": 4, "status": "ok",
         "range": {"start": {"line": 4, "col": 1}, "end": {"line": 4, "col": 13}}},
        {"i": 8, "kind": "sorry", "line": 3, "node_line": 4, "status": "ok",
         "range": {"start": {"line": 4, "col": 14}, "end": {"line": 4, "col": 19}}}]
    return text, commands


def _on_step(s: Any, then: Any) -> None:
    _fill_methods(s)

    def hammer(*_a: Any, **_k: Any) -> Any:
        then()
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    s.fill_queries.sledgehammer_at_command = hammer  # type: ignore[method-assign]


def _until_over(sm: Any, own: Any, **kw: Any) -> Any:
    async def go() -> Any:
        job = sm.fill.start_fill(own, timeout_s=5, max_total_s=60, provers="", isar=False,
                            split=False, **kw)
        for _ in range(300):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break
        await asyncio.sleep(0.1)
        return job

    return asyncio.run(go())


@pytest.mark.parametrize("how", ["poly_exit", "oom_kill", "bare_kill"])
def test_the_jobs_own_prover_death_in_a_step_ends_it_by_the_kill_rule(monkeypatch: Any,
                                                                       how: str) -> None:
    from server.app.memory import prover_records  # noqa: PLC0415
    from tests import prover_world as W  # noqa: PLC0415
    from tests import test_fill_routes as tfr  # noqa: PLC0415
    from tests.memory.test_memory_api import FACTS  # noqa: PLC0415
    monkeypatch.setattr(prover_records, "EXIT_LINE_WAIT_S", 0.01)
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    own = W.make_session(sm, world)

    def die() -> None:
        if how == "poly_exit":
            world.cur.die(1, (W.ROS, W.FTR))
        else:
            world.cur.die(137, oom=how == "oom_kill")

    _on_step(own, die)
    _until_over(sm, own, text=tfr.TEXT, commands=tfr.REPORT["commands"])
    gone = sm.missing(own.session_id, "lease-1")
    record = gone.extra().get("fill_job") or {}
    memory = how != "bare_kill"
    assert record["stopped_by"] == ("memory_error" if memory else "session_lost"), record
    fc = record["final_check"] or {}
    if memory:
        assert fc.get("cause") == "memory_error", fc
        assert record.get("memory_scope") == ("prover_cap" if how == "poly_exit" else "container")
    else:  # no row proved yet: no check was needed, else session_lost
        assert (fc.get("status"), fc.get("cause")) in (("not_needed", None),
                                                       ("not_run", "session_lost")), fc
        assert "cannot tell who sent it" in str(gone), str(gone)
        assert gone.extra().get("killed_by") == "signal_9", gone.extra()


def _with_helper(monkeypatch: Any) -> Any:
    from server.app.fill import fill_final  # noqa: PLC0415
    from server.app.memory import prover_records  # noqa: PLC0415
    from tests import prover_world as W  # noqa: PLC0415
    from tests.memory.test_memory_api import FACTS  # noqa: PLC0415
    monkeypatch.setattr(prover_records, "EXIT_LINE_WAIT_S", 0.01)

    async def no_final(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(fill_final, "run", no_final)  # the final load is not these tests' matter
    own_world, help_world = W.World(), W.World()
    help_world.provers[0].pid = 2000
    W.install(monkeypatch, own_world, help_world)
    sm = W.make_manager(FACTS)
    own = W.make_session(sm, own_world)
    helper = _hosted(sm, help_world)
    text, commands = _two_sorries()
    helper.last_chunk_report = {"report": {"success": True, "commands": commands}}
    helper.load_document = lambda *a, **k: SimpleNamespace(success=True, error=None)  # type: ignore[method-assign]

    async def acquire_session(**_kw: Any) -> Any:
        return helper, False, "lease-h"

    sm.acquire_session = acquire_session  # type: ignore[method-assign]
    sm.slots.max_slots = 4
    return sm, own, own_world, helper, help_world, text, commands


def test_a_helpers_memory_death_in_a_step_stops_the_job_memory_error(monkeypatch: Any) -> None:
    from tests import prover_world as W  # noqa: PLC0415
    sm, own, _ow, helper, help_world, text, commands = _with_helper(monkeypatch)
    _on_step(own, lambda: time.sleep(0.3))  # the own session's step lives
    _on_step(helper, lambda: help_world.cur.die(1, (W.ROS, W.FTR)))  # the helper's dies of memory
    _until_over(sm, own, text=text, commands=commands, parallel=2)
    body = sm.fill.fill_status(own.session_id)
    assert body["stopped_by"] == "memory_error" and body.get("memory_scope") == "prover_cap", body


def test_the_own_and_a_helpers_memory_deaths_together(monkeypatch: Any) -> None:
    from tests import prover_world as W  # noqa: PLC0415
    sm, own, own_world, helper, help_world, text, commands = _with_helper(monkeypatch)
    barrier = threading.Barrier(2, timeout=5)

    def die(world: Any) -> Any:
        def f() -> None:
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
            world.cur.die(1, (W.ROS, W.FTR))
        return f

    _on_step(own, die(own_world))
    _on_step(helper, die(help_world))
    _until_over(sm, own, text=text, commands=commands, parallel=2)
    record = sm.missing(own.session_id, "lease-1").extra().get("fill_job") or {}
    assert own.session_id not in sm._lru and helper.session_id not in sm._lru  # pylint: disable=protected-access
    assert record["stopped_by"] == "memory_error", record
    assert (record["final_check"] or {}).get("cause") == "memory_error", record["final_check"]


def test_a_timed_out_final_load_carries_the_memory_facts_on_final_check() -> None:
    pytest.importorskip("mcp")
    from tests import test_isolation_round as tir  # noqa: PLC0415
    from tests.test_fill_sorry_check import _run_job as run_job  # noqa: PLC0415
    from tests.test_fill_sorry_fix2 import THREE_PATCHED, _chain  # noqa: PLC0415
    body = run_job(_chain(report=dict(THREE_PATCHED, timed_out=True)), tir.THREE, tir.THREE_CMDS,
                   try0_s=1).to_dict()
    fc: Dict[str, Any] = body["final_check"]
    assert fc["cause"] == "load_failed", fc
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(fc), fc


def test_a_helper_lost_at_the_gateways_end_claims_no_intact_session() -> None:
    """On the gateway's end every session ended, the job's own one too: the words of a helper's
    loss then claim no intact own session."""
    from server.app.memory.prover_judge import Facts, Trigger, judge  # noqa: PLC0415
    from server.app.memory.prover_records import Record  # noqa: PLC0415
    verdict = judge(Record(gateway_end="replaced", gateway_cause="the gateway JVM ran out of memory"),
                    Trigger("a fill step"), Facts())
    job = SimpleNamespace(session_id=SID)
    helper = SimpleNamespace(session_id=uuid.uuid4())
    text = st.lost_session_text(job, helper, verdict.why, gateway_end=verdict.gateway_end)
    assert "intact" not in text and "every session on it ended" in text, text


def test_a_helper_lost_alone_says_the_own_session_is_intact() -> None:
    from server.app.memory.prover_judge import Facts, Trigger, judge  # noqa: PLC0415
    from server.app.memory.prover_records import Record  # noqa: PLC0415
    verdict = judge(Record(rc=137, rc_text="Return code: 137 (KILL SIGNAL)"), Trigger("a fill step"),
                    Facts())
    job = SimpleNamespace(session_id=SID)
    helper = SimpleNamespace(session_id=uuid.uuid4())
    text = st.lost_session_text(job, helper, verdict.why)
    assert "your own session is intact" in text, text
