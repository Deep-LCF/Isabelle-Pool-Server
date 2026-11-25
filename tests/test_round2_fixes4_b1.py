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
import threading
import time
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from server.app.dependencies import get_session_manager
from server.app.main import app
from server.app.services import memory_hooks
from server.app.fill import fill_stages
from tests import test_fill_routes as tfr
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _hammer
from tests.test_fill_sorry_fix2 import _ans
from tests.test_round2_fixes3_a1 import _GoneMgr, _register
from tests.test_round2_fixes3_a4 import _CriticalMgr, _OomSess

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
SPASS2 = {"success": False, "error": "Interrupt", "commands": [
    C(0, "lemma", 1), C(1, "apply", 1, 18), C(2, "subgoal", 2), C(3, "sorry", 2, 9),
    C(4, "subgoal", 3), C(5, "sorry", 3, 9), C(6, "done", 4)]}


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
    """a (try0), b from a: the final load's prover dies after Poly/ML's out-of-store line. With
    ``via_discard`` the real hooks find it dead and discard (MCP5-4); else a hook answers
    ``prover_died`` with no discard (the reviewer's FILL5-3b)."""
    sess = _OomSess({(0, "by simp"): _ans(), (2, "using a by simp"): _ans()},
                    probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                    hammer=_hammer({2: "using a by simp"}))
    discards: List[str] = []
    order: List[str] = []
    if via_discard:
        real = memory_hooks.check_prover_dead
        monkeypatch.setattr(memory_hooks, "check_prover_dead",
                            lambda s: bool(getattr(s, "pass2", False)) or real(s))
        plain_lines = sess.store_lines_since

        def lines(since: float) -> List[str]:
            order.append("store_line")
            return plain_lines(since)

        sess.store_lines_since = lines  # type: ignore[method-assign]
    else:
        real_hooks = fill_stages.run_with_memory_hooks

        def hooks(fn: Any, session: Any, manager: Any) -> Any:
            out = real_hooks(fn, session, manager)
            return (out[0], "prover_died") if getattr(session, "pass2", False) else out

        monkeypatch.setattr(fill_stages, "run_with_memory_hooks", hooks)

    class _Mgr(_CriticalMgr):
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


def test_fill5_3b_a_final_load_whose_prover_dies_after_the_store_line_is_a_memory_error(monkeypatch: Any) -> None:
    sess, mgr, job, _discards, _order = _final_load_dies(monkeypatch, via_discard=False)
    fc = job.to_dict()["final_check"]
    assert sess.since  # Poly/ML's line was read
    assert fc["status"] == "not_confirmed" and fc["cause"] == "memory_error"
    assert "ran out of memory" in fc["reason"] and STORE in fc["reason"]
    assert getattr(mgr, "memory_suspension", None) is None  # critical too: no server-wide part


def test_mcp5_4_the_line_is_read_before_the_discard_and_the_job_names_it(monkeypatch: Any) -> None:
    sess, mgr, job, discards, order = _final_load_dies(monkeypatch, via_discard=True)
    body = job.to_dict()
    assert discards == ["prover_died"]
    assert order.index("store_line") < order.index("discard")  # read before the discard
    assert sess.store_lines_since(0.0)
    fc = body["final_check"]
    assert fc["cause"] == "memory_error" and "ran out of memory" in fc["reason"]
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
    monkeypatch.setattr(memory_hooks, "check_prover_dead",
                        lambda s: bool(getattr(s, "dying", False)) or real(s))
    holder: Dict[str, Any] = {}

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if where == "step" and i == 2:
            s.dying = True
        return NONE

    sess = _DyingSess({(0, "by simp"): _ans()},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                      hammer=hammer)
    if where == "probe":
        plain = sess.fill_probe_at_command

        def probe(index: int, *a: Any) -> Any:
            if index == 2:
                sess.dying = True
            return plain(index, *a)

        sess.fill_probe_at_command = probe  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = _CriticalGone()
        holder["mgr"] = mgr
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return mgr, job

    mgr, job = asyncio.run(go())
    return sess, mgr, job


def test_b1_a_fill_step_whose_prover_dies_after_the_store_line_is_a_memory_error(monkeypatch: Any) -> None:
    sess, mgr, _job = _dies_in(monkeypatch, "step")
    record = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert record["stopped_by"] == "memory_error" and record["final_check"]["cause"] == "memory_error"
    assert "ran out of memory" in record["error"] and STORE in record["error"]
    assert getattr(mgr, "memory_suspension", None) is None  # at critical too: no server-wide part


def test_b1_the_probe_whose_prover_dies_after_the_store_line_is_a_memory_error(monkeypatch: Any) -> None:
    sess, mgr, _job = _dies_in(monkeypatch, "probe")
    record = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert record["stopped_by"] == "memory_error"
    assert getattr(mgr, "memory_suspension", None) is None


# --- the fill POST's load ---------------------------------------------------------------------------


def test_b1_the_fill_post_whose_prover_dies_after_the_store_line_answers_503(monkeypatch: Any) -> None:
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
    monkeypatch.setattr(memory_hooks, "check_prover_dead",
                        lambda s: bool(getattr(s, "dying", False)) or real(s))
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    mgr = tfr._Manager(_Dying())  # pylint: disable=protected-access
    mgr._lock, mgr._lru = threading.Lock(), {}  # pylint: disable=protected-access
    app.dependency_overrides[get_session_manager] = (lambda m: (lambda: m))(mgr)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post(f"/api/v1/sessions/{tfr.SID}/fill_sorries", json={"text": tfr.TEXT},
                            headers=tfr.LEASE)
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved
    assert r.status_code == 503, r.text
    body = r.json()
    assert body["error"] == "memory_pressure" and body["state"] == "discarded"
    assert STORE in body["detail"]
    assert mgr.fill_job(tfr.SID) is None
