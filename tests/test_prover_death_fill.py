"""The fill job and a dead or starved prover (``docs/MEMORY.md``, "A prover's death"): a helper
whose prover died in its load is discarded, not pooled; a load that timed out carries the memory
facts as fields (owner, 2026-11-26, decision 4); the Isar retry's own memory error is the row's;
a split-pass reload that timed out ends the pass."""
from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace
from typing import Any

from server.app.fill import fill_sorries as fs
from server.app.fill import fill_splits
from server.app.fill import fill_stages as st
from server.app.fill.fill_ends import CheckCause
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.test_fill_stages import _Manager, _Session, _job, run
from tests.test_memory_api import LEASE, SID, api  # noqa: F401  (fixture)
from tests.test_prover_death_routes import EVENTS, Event, Prover, _manager, _session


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
    out = asyncio.run(st.acquire_siblings(sm, job, own, 1))
    assert out == [] and released == [], released
    assert helper.session_id not in sm._lru  # pylint: disable=protected-access
    assert "killed by signal 9" in str(sm.missing(helper.session_id)), str(sm.missing(helper.session_id))


def test_the_fill_posts_load_that_timed_out_carries_the_memory_facts(api: Any) -> None:
    p = Prover(Event("alive"))
    sm = _manager(p)
    s = _session(sm, p)
    report = {"report": {"success": False, "timed_out": True, "commands": []}, "execution_time": 30.0}

    def load(*_a: Any, **_k: Any) -> Any:
        s.last_chunk_report = report
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=30.0)

    s.load_document = load  # type: ignore[method-assign]
    body = api(sm).post(f"/api/v1/sessions/{SID}/fill_sorries",
                        json={"text": "theory T imports Main begin\nlemma \"True\" sorry\nend\n"},
                        headers=LEASE).json()
    assert body.get("retry") == "larger_timeout" and body.get("state") == "reset", body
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
        last_chunk_report = None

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
