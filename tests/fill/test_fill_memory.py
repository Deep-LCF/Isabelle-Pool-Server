"""A fill job's loads and steps read their memory error (fourth fix round B1: FILL5-3, MCP5-4;
the fill paths of NET3-7).

The reviewer's scratch tests (``r5audit_FILL/test_fill_r5.py`` ``test_fill5_3…``, ``…3b…``;
``r5audit_MCP/tests/test_r5_lsp_advice.py`` ``test_r5_c4_a_final_load_whose_prover_died…``),
copied here and inverted: each asserted what the job did wrong at ``fa37f7c``. The server side
only: the LSP's words are the MCP helper's (it reads ``stopped_by`` and ``final_check.cause``).

- The split pass's reload is read as the final load is: Poly/ML's line from the load's start
  (``load_undone`` with ``since``), the document reset, and the pass ends with the reason.
- A prover that died after Poly/ML's out-of-store line ran out of memory, in a fill step, the
  probe, the split reload, the final load and the fill POST's load: the line is read before the
  hooks discard the session, so the discard's 404 record names it.

At any tier the error is the job's own: nothing else stops (the memory round, sub-decision ①).
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.fill import fill_sorries as fs
from server.app.fill import fill_splits, fill_stages
from server.app.fill import fill_stages as st
from server.app.fill.fill_ends import CheckCause
from server.app.main import app
from server.app.memory import memory_error, memory_hooks
from server.app.smallstep.internal_models import SmallStepExecuteResult
from server.app.strict import strict_steps
from tests.fakes.prover import prover_of
from tests.fill import test_fill_isolation as tir
from tests.fill import test_fill_routes as tfr
from tests.fill.test_fill_end_record import _GoneMgr, _register
from tests.fill.test_fill_final import _ans
from tests.fill.test_fill_final_load_rules import _CriticalMgr, _OomSess
from tests.fill.test_fill_sorry_check import _hammer
from tests.fill.test_fill_stages import _job, _Manager, _Session, run
from tests.memory.test_memory_api import LEASE, SID, api  # noqa: F401  (fixture)
from tests.memory.test_prover_death_routes import EVENTS, Event, Prover, _manager, _session

C = tir._cmd  # pylint: disable=protected-access


TERMINAL = ("done", "cancelled", "error")


NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}


STORE = "Run out of store - interrupting threads"


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


# --- FILL5-3: the split pass's reload runs out of memory --------------------------------------------

STEXT = 'lemma c: "C & D" sorry\n'


SCMDS = [C(0, "lemma", 1), C(1, "sorry", 1, 18)]


SPASS2 = {
    "success": False,
    "error": "Interrupt",
    "commands": [
        C(0, "lemma", 1),
        C(1, "apply", 1, 18),
        C(2, "subgoal", 2),
        C(3, "sorry", 2, 9),
        C(4, "subgoal", 3),
        C(5, "sorry", 3, 9),
        C(6, "done", 4),
    ],
}


class _OomReload(_OomSess):
    """The split reload fails; Poly/ML's own out-of-store line is on the prover's stderr; the
    report still lists the skeleton's leaves."""

    def load_document(self, text: str, *_a: Any, **_k: Any) -> Any:
        self.loads.append(time.time())
        self.pass2 = True
        self.last_chunk_report = {"report": SPASS2}
        return type("R", (), {"success": False, "error": "Interrupt", "timed_out": False})()


def _split_reload(mgr: Any) -> Any:
    sess = _OomReload({}, probes={0: tir.CONJ}, hammer=lambda *_a: NONE)

    async def go() -> Any:
        job = tir._start(mgr, sess, STEXT, SCMDS, split=True)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    return sess, asyncio.run(go())


def test_fill5_3_the_split_reload_s_memory_error_at_critical_is_read_and_is_the_jobs_own() -> None:
    mgr = _CriticalMgr()
    sess, job = _split_reload(mgr)
    body = job.to_dict()
    assert sess.since and sess.since[0] >= sess.loads[0] - 1.0  # read since the reload began
    assert sess.resets >= 1  # the document was reset
    assert getattr(mgr, "memory_suspension", None) is None  # no server-wide part
    assert [c for c in sess.calls if c[3]] == []  # no leaf hammered on that prover
    assert body["status"] == "error" and "split pass: the reload ran out of memory" in body["error"]
    assert body["stopped_by"] is None  # the job ended by itself, as below critical
    assert body["results"][0]["outcome"] != "split" and body["results"][0]["method"] is None


def test_fill5_3_below_critical_the_split_pass_ends_with_the_reason_and_suspends_nothing() -> None:
    mgr = tir._FMgr()  # pylint: disable=protected-access
    sess, job = _split_reload(mgr)
    body = job.to_dict()
    assert getattr(mgr, "memory_suspension", None) is None
    assert [c for c in sess.calls if c[3]] == []
    assert body["status"] == "error" and "split pass: the reload ran out of memory" in body["error"]
    assert STORE in body["error"] and body["stopped_by"] is None  # the job ended by itself


# --- FILL5-3b, MCP5-4: the final load's prover dies after Poly/ML's line ----------------------------


def _final_load_dies(monkeypatch: Any, via_discard: bool) -> Any:
    """a (try0), b from a: the final load's prover dies after Poly/ML's out-of-store line; the
    real hooks find it dead and discard (MCP5-4). (A hook that answered ``prover_died`` with no
    discard, the reviewer's FILL5-3b, no longer exists: the hooks raise the judged answer.)"""
    assert via_discard
    sess = _OomSess(
        {(0, "by simp"): _ans(), (2, "using a by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=_hammer({2: "using a by simp"}),
    )
    discards: List[str] = []
    order: List[str] = []
    if via_discard:
        real = memory_hooks.check_prover_dead
        monkeypatch.setattr(
            memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "pass2", False)) or real(s)
        )
        plain_lines = sess.prover.store_lines_since

        def lines(since: float) -> List[str]:
            order.append("store_line")
            return plain_lines(since)

        sess.prover.store_lines_since = lines  # type: ignore[method-assign]
    else:
        real_hooks = fill_stages.run_with_memory_hooks

        def hooks(fn: Any, session: Any, manager: Any) -> Any:
            out = real_hooks(fn, session, manager)
            return (out[0], "prover_died") if getattr(session, "pass2", False) else out

        monkeypatch.setattr(fill_stages, "run_with_memory_hooks", hooks)

    class _Mgr(_CriticalMgr):
        gateway = None  # the pool's gateway JVM: none in this fake

        def discard_dead(self, sid: Any, reason: str = "prover_died") -> bool:
            discards.append(reason)
            order.append("discard")
            return True

    async def go() -> Any:
        mgr = _Mgr()
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return mgr, job

    mgr, job = asyncio.run(go())
    return sess, mgr, job, discards, order


def test_mcp5_4_the_line_is_read_before_the_discard_and_the_job_names_it(monkeypatch: Any) -> None:
    sess, mgr, job, discards, order = _final_load_dies(monkeypatch, via_discard=True)
    body = job.to_dict()
    assert discards == ["prover_died"]
    assert order.index("store_line") < order.index("discard")  # read before the discard
    assert sess.prover.store_lines_since(0.0)
    fc = body["final_check"]
    assert fc["cause"] == "memory_error" and "ran out of memory" in fc["reason"]
    assert STORE in fc["reason"] and fc["status"] == "not_confirmed"  # Poly/ML's line is named
    assert body["stopped_by"] == "memory_error" and getattr(mgr, "memory_suspension", None) is None
    assert (body["results"][1]["outcome"], body["results"][1]["confirmed"]) == ("proved", None)


# --- a fill step and the probe whose prover dies after Poly/ML's line -------------------------------


class _CriticalGone(_GoneMgr):
    def memory_facts(self, snap: Any = None) -> Dict[str, Any]:
        return {"state": "critical", "retry_after_s": 5}


class _DyingSess(_OomSess):
    """Its prover dies in the operation that sets ``dying`` (Poly/ML's line on stderr first)."""

    dying = False

    def store_lines_since(self, since: float) -> List[str]:
        self.since.append(since)
        return [STORE] if self.dying else []


def _dies_in(monkeypatch: Any, where: str) -> Any:
    real = memory_hooks.check_prover_dead
    monkeypatch.setattr(
        memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "dying", False)) or real(s)
    )
    holder: Dict[str, Any] = {}

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if where == "step" and i == 2:
            s.dying = True
        return NONE

    sess = _DyingSess(
        {(0, "by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=hammer,
    )
    if where == "probe":
        plain = sess.fill_queries.fill_probe_at_command

        def probe(index: int, *a: Any) -> Any:
            if index == 2:
                sess.dying = True
            return plain(index, *a)

        sess.fill_queries.fill_probe_at_command = probe  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = _CriticalGone()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    return sess, mgr, job


def test_b1_a_fill_step_whose_prover_dies_after_the_store_line_is_a_memory_error(
    monkeypatch: Any,
) -> None:
    sess, mgr, _job = _dies_in(monkeypatch, "step")
    record = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert (
        record["stopped_by"] == "memory_error" and record["final_check"]["cause"] == "memory_error"
    )
    assert "ran out of memory" in record["error"] and STORE in record["error"]
    assert getattr(mgr, "memory_suspension", None) is None  # at critical too: no server-wide part


def test_b1_the_probe_whose_prover_dies_after_the_store_line_is_a_memory_error(
    monkeypatch: Any,
) -> None:
    sess, mgr, _job = _dies_in(monkeypatch, "probe")
    record = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert record["stopped_by"] == "memory_error"
    assert getattr(mgr, "memory_suspension", None) is None


# --- the fill POST's load ---------------------------------------------------------------------------


def test_b1_the_fill_post_whose_prover_dies_after_the_store_line_answers_503(
    monkeypatch: Any,
) -> None:
    """NET3-7's fill POST: a 503 memory_pressure, ``state: discarded``, Isabelle's own line; no job."""

    class _Dying(tfr._Session):  # pylint: disable=protected-access
        dying = False

        def load_document(self, *a: Any, **k: Any) -> Any:
            out = super().load_document(*a, **k)
            self.dying = True
            return out

        def store_lines_since(self, since: float) -> List[str]:
            return [STORE] if self.dying else []

    real = memory_hooks.check_prover_dead
    monkeypatch.setattr(
        memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "dying", False)) or real(s)
    )
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    mgr = tfr._Manager(_Dying())  # pylint: disable=protected-access
    mgr._lock, mgr._lru = threading.Lock(), {}  # pylint: disable=protected-access
    app.dependency_overrides[get_session_manager] = (lambda m: lambda: m)(mgr)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post(
                f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                json={"text": tfr.TEXT},
                headers=tfr.LEASE,
            )
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved
    assert r.status_code == 503, r.text
    body = r.json()
    assert body["error"] == "memory_pressure" and body["state"] == "discarded"
    assert STORE in body["detail"]
    assert mgr.fill.fill_job(tfr.SID) is None


# A fill load's memory error, read where it happens (fifth fix round C4: FILLEND6-3, FILLEND6-4,
# FILLEND6-6; the reviewer's scratch tests ``r6audit_FILLEND/test_r6_fillend.py`` T5, T8, T11).
#
# - FILLEND6-3: in the strict mode a reload (the split pass's, the final check's) read its own
#   strict check before its memory error, so a load that ran out of memory was refused as "the
#   strict check could not run": Poly/ML's line was never read, and at the critical tier no
#   server-wide part ran. ``fill_stages.reload_call`` now reads the load's memory error first.
# - FILLEND6-4: a prover that ran out of store and died during the final check's re-checks read
#   ``session_lost``. The re-checks went with design A of the replacement round (owner,
#   2026-11-24); what the final load reads after its load runs inside the hooks with the load's
#   watch (``tests/test_round2_fixes6_a2.py``).
# - FILLEND6-6: the fill POST's load reads Poly/ML's line from its own start (``since``); no test
#   said so (mutant B1-m10, ``since=None``, survived).

# --- FILLEND6-3: the strict mode reads the reload's memory error before its strict check ----------


def _strict_split_reload(monkeypatch: Any) -> Any:
    """Strict mode. The split reload fails with Poly/ML's line on stderr; the strict check of that
    load could not run (its walk raises on the starved prover)."""
    monkeypatch.setattr(strict_steps, "strict", lambda: True)
    walked: List[bool] = []

    def after(*_a: Any, **_k: Any) -> Any:
        walked.append(True)
        raise RuntimeError("Interrupt")

    monkeypatch.setattr(strict_steps, "after", after)
    monkeypatch.setattr(strict_steps, "_reset_document", lambda s: None)
    sess = _OomReload({}, probes={0: tir.CONJ}, hammer=lambda *_a: NONE)

    async def go() -> Any:
        mgr = _CriticalMgr()
        job = tir._start(mgr, sess, STEXT, SCMDS, split=True)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        await asyncio.sleep(0.05)
        return mgr, job

    mgr, job = asyncio.run(go())
    return sess, mgr, job, walked


def test_fillend6_3_a_strict_split_reload_reads_its_memory_error_first(monkeypatch: Any) -> None:
    sess, mgr, job, walked = _strict_split_reload(monkeypatch)
    body = job.to_dict()
    assert sess.since  # Poly/ML's line was read
    assert not walked  # no strict walk ran on the reset document
    assert getattr(mgr, "memory_suspension", None) is None  # at critical too: the job's own error
    assert body["stopped_by"] is None
    assert (
        "ran out of memory" in body["error"] and "strict check could not run" not in body["error"]
    )
    assert sess.resets == 1  # the document reset once, by the memory error


def test_fillend6_3_control_a_strict_reload_with_no_memory_error_is_still_checked(
    monkeypatch: Any,
) -> None:
    """A strict reload whose load failed for another reason still meets its strict check."""

    class _Plain(_OomReload):
        def store_lines_since(self, since: float) -> List[str]:
            self.since.append(since)
            return []

    monkeypatch.setattr(strict_steps, "strict", lambda: True)

    def after(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("Interrupt")

    monkeypatch.setattr(strict_steps, "after", after)
    monkeypatch.setattr(strict_steps, "_reset_document", lambda s: None)
    sess = _Plain({}, probes={0: tir.CONJ}, hammer=lambda *_a: NONE)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, STEXT, SCMDS, split=True)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert "strict check" in body["error"] and body["stopped_by"] is None


# --- FILLEND6-4: a store-out during the final check's re-checks is a memory error -----------------


# --- FILLEND6-6: the fill POST reads Poly/ML's line from its own load's start ---------------------


def test_fillend6_6_the_post_load_failing_with_only_the_store_line_is_a_memory_503(
    monkeypatch: Any,
) -> None:
    """The POST's load fails; its only memory sign is Poly/ML's line, read from the load's start
    (``since``): 503 ``memory_pressure``, ``state: reset``. With no ``since`` (B1-m10) the line is
    not read and the POST answers as for a plain failed load."""

    class _Oom(tfr._Session):  # pylint: disable=protected-access
        def load_document(self, *a: Any, **k: Any) -> Any:
            self.last_chunk_report = {
                "report": {"success": False, "error": "Interrupt", "commands": []}
            }
            return type("R", (), {"success": False, "error": "Interrupt", "timed_out": False})()

        def store_lines_since(self, since: float) -> List[str]:
            return [STORE] if since and since > 0 else []

    monkeypatch.setattr(memory_error, "reset_document", lambda s, why: None)
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    mgr = tfr._Manager(_Oom())  # pylint: disable=protected-access
    mgr._lock, mgr._lru = threading.Lock(), {}  # pylint: disable=protected-access
    app.dependency_overrides[get_session_manager] = (lambda m: lambda: m)(mgr)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post(
                f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                json={"text": tfr.TEXT},
                headers=tfr.LEASE,
            )
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved
    b = r.json()
    assert r.status_code == 503 and b["error"] == "memory_pressure" and b["state"] == "reset", (
        r.text
    )


# The fill job and a dead or starved prover (``docs/MEMORY.md``, "A prover's death"): a helper
# whose prover died in its load is discarded, not pooled; a load that timed out carries the memory
# facts as fields; the Isar retry's own memory error is the row's;
# a split-pass reload that timed out ends the pass.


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
    job = type(
        "J",
        (),
        {
            "parallel": 2,
            "load_timeout": 30.0,
            "created_at": time.time(),
            "max_total_s": 60.0,
            "text": "theory T imports Main begin\nend\n",
            "cancelled": False,
            "session_id": SID,
            "stopped_by": None,
            "error": None,
            "own_memory_error": None,
            "memory_scope": None,
        },
    )()
    out = asyncio.run(st.acquire_siblings(sm.fill, job, own, 1))
    assert out == [] and released == [], released
    assert helper.session_id not in sm._lru  # pylint: disable=protected-access
    assert "killed by signal 9" in str(sm.missing(helper.session_id)), str(
        sm.missing(helper.session_id)
    )


@pytest.mark.parametrize("kept", [False, True], ids=["reset", "kept_sync_run"])
def test_the_fill_posts_load_that_timed_out_carries_the_memory_facts(api: Any, kept: bool) -> None:
    """A timed-out load starts no job; it says what it left: ``kept`` when an incremental sync
    kept its run (``background_since``), else ``reset``."""
    p = Prover(Event("alive"))
    sm = _manager(p)
    s = _session(sm, p)
    report = {
        "report": {"success": False, "timed_out": True, "commands": []},
        "execution_time": 30.0,
    }

    def load(*_a: Any, **_k: Any) -> Any:
        s.last_chunk_report = report
        if kept:
            s.background_since = time.time()  # the sync kept its run
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=30.0)

    s.load_document = load  # type: ignore[method-assign]
    body = (
        api(sm)
        .post(
            f"/api/v1/sessions/{SID}/fill_sorries",
            json={"text": 'theory T imports Main begin\nlemma "True" sorry\nend\n'},
            headers=LEASE,
        )
        .json()
    )
    assert body.get("retry") == "larger_timeout", body
    assert body.get("state") == ("kept" if kept else "reset"), body
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(body), body


def test_the_isar_retrys_memory_error_is_the_rows_and_the_row_is_not_split() -> None:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    failed = fs.StepResult(1, "none", lines=["e: One-line proof reconstruction failed"], subgoals=1)
    starved = fs.StepResult(
        1,
        "error",
        lines=["its prover ran out of memory"],
        subgoals=1,
        reason="its prover ran out of memory (Poly/ML: Run out of store - interrupting threads)",
        cut_by=CheckCause.MEMORY_ERROR,
    )
    m = _Manager([failed, starved])
    s = _Session(
        {
            "ok": True,
            "subgoals": 1,
            "goal": "A ∧ B",
            "shape": "conj",
            "split": 2,
            "try0": "",
            "nitpick": "none",
        }
    )
    run(st.run_target(m, job, r, s, None))
    assert m.calls == [(3, 1, False), (3, 1, True)]
    assert r.cut_by is CheckCause.MEMORY_ERROR and "ran out of memory" in (r.reason or ""), (
        r.to_dict()
    )
    assert r.outcome != "split" and r.stage != "split", r.to_dict()


def test_a_split_reload_that_timed_out_ends_the_pass(monkeypatch: Any) -> None:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k = "split", "split", "conj", 2
    r.replacement = fill_splits.split_skeleton(2)

    class S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)
        last_chunk_report = None

        def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
            pass

        def _release_request(self) -> None:
            pass

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        def load_document(
            self, text: str, thy: Any, imports: Any, timeout: Any, report: Any
        ) -> Any:
            self.last_chunk_report = {
                "report": {
                    "timed_out": True,
                    "commands": [
                        {"i": 0, "kind": "lemma", "line": 1},
                        {"i": 1, "kind": "apply", "line": 2},
                        {"i": 2, "kind": "subgoal", "line": 3},
                        {
                            "i": 3,
                            "kind": "sorry",
                            "line": 3,
                            "range": {"start": {"col": 9}, "end": {"col": 14}},
                        },
                    ],
                }
            }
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
    monkeypatch: Any,
) -> None:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k = "split", "split", "conj", 2
    r.replacement = fill_splits.split_skeleton(2)

    class S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)
        last_chunk_report = None

        def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
            pass

        def _release_request(self) -> None:
            pass

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        def store_lines_since(self, _since: float) -> Any:
            return []  # Poly/ML's record read: no out-of-store line

        def load_document(
            self, text: str, thy: Any, imports: Any, timeout: Any, report: Any
        ) -> Any:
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
        "found": True,
        "subgoals": 1,
        "results": ["Try this: by simp (1 ms)"],
    }
    s.fill_queries.fill_check_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "checked": True,
        "skip_proof": False,
        "oracles": [],
        "rests_on": [],
        "error": None,
    }

    def no_probe(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no probe in this fake")

    s.fill_queries.fill_probe_at_command = no_probe  # type: ignore[method-assign]


def test_a_helpers_memory_death_in_its_load_does_not_say_the_job_was_stopped(
    monkeypatch: Any,
) -> None:
    """A parallel job's helper dies of memory in its load (Poly/ML's words, exit 1); the job's own
    session lives and runs every row: the helper is dropped, and the job ended by itself
    (``stopped_by`` null), as for a helper's death of anything else."""
    from server.app.fill import fill_final  # noqa: PLC0415
    from server.app.sessions.session_class import MemoryAwareSession  # noqa: PLC0415
    from tests.fakes import prover_world as W  # noqa: PLC0415
    from tests.fill import test_fill_routes as tfr  # noqa: PLC0415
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
    helper = MemoryAwareSession(
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=W.Backend(help_world),
        task_group="default",
    )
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
        job = sm.fill.start_fill(
            own,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
            parallel=2,
            isar=False,
            split=False,
        )
        for _ in range(300):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break
        return sm.fill.fill_status(own.session_id)

    body = asyncio.run(go())
    assert helper.session_id not in sm._lru  # pylint: disable=protected-access  # dropped
    assert "ran out of memory" in str(sm.missing(helper.session_id)), str(
        sm.missing(helper.session_id)
    )
    assert body["status"] == "done" and body["results"][0]["outcome"] == "proved", body
    assert body.get("stopped_by") is None and body.get("memory_scope") is None, body
    assert body.get("error") is None, body


# --- the job's end words on a death in a step -------------------------------------------------------
def _hosted(sm: Any, world: Any, sid: Any = None, lease: str = "lease-h") -> Any:
    from server.app.sessions.session_class import MemoryAwareSession  # noqa: PLC0415
    from tests.fakes import prover_world as W  # noqa: PLC0415

    s = MemoryAwareSession(
        session_id=sid or uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=W.Backend(world),
        task_group="default",
    )
    s.acquire_lease(lease)
    s.prover.record_pid(str(world.cur.pid))
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s


def _two_sorries() -> Any:
    from tests.fill import test_fill_routes as tfr  # noqa: PLC0415

    text = tfr.TEXT + 'lemma b: "B" sorry\n'
    commands = list(tfr.REPORT["commands"]) + [
        {
            "i": 6,
            "kind": "lemma",
            "line": 3,
            "node_line": 4,
            "status": "ok",
            "range": {"start": {"line": 4, "col": 1}, "end": {"line": 4, "col": 13}},
        },
        {
            "i": 8,
            "kind": "sorry",
            "line": 3,
            "node_line": 4,
            "status": "ok",
            "range": {"start": {"line": 4, "col": 14}, "end": {"line": 4, "col": 19}},
        },
    ]
    return text, commands


def _on_step(s: Any, then: Any) -> None:
    _fill_methods(s)

    def hammer(*_a: Any, **_k: Any) -> Any:
        then()
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    s.fill_queries.sledgehammer_at_command = hammer  # type: ignore[method-assign]


def _until_over(sm: Any, own: Any, **kw: Any) -> Any:
    async def go() -> Any:
        job = sm.fill.start_fill(
            own, timeout_s=5, max_total_s=60, provers="", isar=False, split=False, **kw
        )
        for _ in range(300):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break
        await asyncio.sleep(0.1)
        return job

    return asyncio.run(go())


@pytest.mark.parametrize("how", ["poly_exit", "oom_kill", "bare_kill"])
def test_the_jobs_own_prover_death_in_a_step_ends_it_by_the_kill_rule(
    monkeypatch: Any, how: str
) -> None:
    from server.app.memory import prover_records  # noqa: PLC0415
    from tests.fakes import prover_world as W  # noqa: PLC0415
    from tests.fill import test_fill_routes as tfr  # noqa: PLC0415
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
        assert (fc.get("status"), fc.get("cause")) in (
            ("not_needed", None),
            ("not_run", "session_lost"),
        ), fc
        assert "cannot tell who sent it" in str(gone), str(gone)
        assert gone.extra().get("killed_by") == "signal_9", gone.extra()


def _with_helper(monkeypatch: Any) -> Any:
    from server.app.fill import fill_final  # noqa: PLC0415
    from server.app.memory import prover_records  # noqa: PLC0415
    from tests.fakes import prover_world as W  # noqa: PLC0415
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
    from tests.fakes import prover_world as W  # noqa: PLC0415

    sm, own, _ow, helper, help_world, text, commands = _with_helper(monkeypatch)
    _on_step(own, lambda: time.sleep(0.3))  # the own session's step lives
    _on_step(helper, lambda: help_world.cur.die(1, (W.ROS, W.FTR)))  # the helper's dies of memory
    _until_over(sm, own, text=text, commands=commands, parallel=2)
    body = sm.fill.fill_status(own.session_id)
    assert body["stopped_by"] == "memory_error" and body.get("memory_scope") == "prover_cap", body


def test_the_own_and_a_helpers_memory_deaths_together(monkeypatch: Any) -> None:
    from tests.fakes import prover_world as W  # noqa: PLC0415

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
    from tests.fill import test_fill_isolation as tir  # noqa: PLC0415
    from tests.fill.test_fill_final import THREE_PATCHED, _chain  # noqa: PLC0415
    from tests.fill.test_fill_sorry_check import _run_job as run_job  # noqa: PLC0415

    body = run_job(
        _chain(report=dict(THREE_PATCHED, timed_out=True)), tir.THREE, tir.THREE_CMDS, try0_s=1
    ).to_dict()
    fc: Dict[str, Any] = body["final_check"]
    assert fc["cause"] == "load_failed", fc
    assert {"memory_state", "heap_mb", "probe_age_s"} <= set(fc), fc


def test_a_helper_lost_at_the_gateways_end_claims_no_intact_session() -> None:
    """On the gateway's end every session ended, the job's own one too: the words of a helper's
    loss then claim no intact own session."""
    from server.app.memory.prover_judge import Facts, Trigger, judge  # noqa: PLC0415
    from server.app.memory.prover_records import Record  # noqa: PLC0415

    verdict = judge(
        Record(gateway_end="replaced", gateway_cause="the gateway JVM ran out of memory"),
        Trigger("a fill step"),
        Facts(),
    )
    job = SimpleNamespace(session_id=SID)
    helper = SimpleNamespace(session_id=uuid.uuid4())
    text = st.lost_session_text(job, helper, verdict.why, gateway_end=verdict.gateway_end)
    assert "intact" not in text and "every session on it ended" in text, text


def test_a_helper_lost_alone_says_the_own_session_is_intact() -> None:
    from server.app.memory.prover_judge import Facts, Trigger, judge  # noqa: PLC0415
    from server.app.memory.prover_records import Record  # noqa: PLC0415

    verdict = judge(
        Record(rc=137, rc_text="Return code: 137 (KILL SIGNAL)"), Trigger("a fill step"), Facts()
    )
    job = SimpleNamespace(session_id=SID)
    helper = SimpleNamespace(session_id=uuid.uuid4())
    text = st.lost_session_text(job, helper, verdict.why)
    assert "your own session is intact" in text, text
