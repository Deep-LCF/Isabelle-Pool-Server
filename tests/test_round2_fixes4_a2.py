"""The final load confirms only the rows it planned (fourth fix round A2, FILL5-2; kept under design
A of the replacement round, owner 2026-11-24).

The reviewer's scratch test (``r5audit_FILL/test_fill_r5.py`` ``test_fill5_2…``) asserted what the
job did wrong at ``fa37f7c``. A DELETE meets a step that outlasts both of the cancel's waits (a hung
backend); the step ends while the final load waits for the session's lock. Its result lands after
the load's plan was fixed: its proof is the row's (its own check found no sorry), no load covered
it (``confirmed: null``), and the session's document does not hold that ``patched_text``.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from server.app.services import fill_final, fill_memory, fill_stages
from tests import test_isolation_round as tir
from tests.test_fill_sorry_check import _CheckSess
from tests.test_fill_sorry_fix2 import _ans

TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
C = tir._cmd  # pylint: disable=protected-access


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.time()
    while not pred():
        if time.time() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def test_fill5_2_a_late_proof_during_the_final_load_s_lock_wait_is_not_confirmed(monkeypatch: Any) -> None:
    """a (try0) is planned and confirmed; c's step lands during the final load's lock wait: c is
    proved by its own check, ``confirmed: null``, and the document does not hold patched_text."""
    monkeypatch.setattr(fill_stages, "job_wait_s", lambda _job: 0.1)

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 4:
            time.sleep(0.8)
            return {"found": True, "subgoals": 1, "results": ["Try this: by blast (1 ms)"]}
        return NONE

    report = {"success": True, "commands": [C(0, "lemma", 1), C(1, "by", 1, 14), C(2, "lemma", 2),
                                            C(3, "sorry", 2, 14), C(4, "lemma", 3), C(5, "sorry", 3, 14)]}
    sess = _CheckSess({(0, "by simp"): _ans(), (4, "by blast"): _ans()},
                      probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                      hammer=hammer, reload_report=report)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: any(c[1] == 4 for c in sess.calls))
        cancelled = await mgr.cancel_job(sess.session_id, sess, final=True)  # the DELETE
        await _until(lambda: job.results[2].replacement is not None)
        return cancelled, job

    cancelled, job = asyncio.run(go())
    body = job.to_dict()
    a, _b, c = body["results"]
    assert cancelled is True and body["status"] in TERMINAL
    assert (a["outcome"], a["confirmed"]) == ("proved", True)  # planned
    assert (c["outcome"], c["method"], c["confirmed"]) == ("proved", "by blast", None)
    assert "by blast" in body["patched_text"]
    assert body["final_check"]["document_holds_patched_text"] is False


def test_a2_the_final_load_loads_the_planned_text_and_places_the_planned_proofs() -> None:
    """``_load`` and ``rejections`` read the plan, never the job: a late result that changes
    ``patched_text`` after the plan was fixed (an earlier row gets a two-line proof) moves no
    span and changes no loaded text."""
    from server.app.services import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    text = 'lemma a: "A" sorry\nlemma b: "B" sorry\n'
    cmds = [C(0, "lemma", 1), C(1, "sorry", 1, 14), C(2, "lemma", 2), C(3, "sorry", 2, 14)]
    job = fs.FillJob(session_id="s", text=text, timeout_s=5, max_total_s=60.0, provers="",
                     targets=fs.extract_targets(cmds))
    a, b = job.results
    b.outcome, b.replacement = "proved", "by simp"
    planned = fill_final.plan_of(job)
    a.outcome, a.replacement = "proved", "apply simp\n  done"  # lands after the plan was fixed
    report = {"success": False, "commands": [
        C(0, "lemma", 1), C(1, "sorry", 1, 14), C(2, "lemma", 2),
        dict(C(3, "by", 2, 14), status="failed", messages=[{"sev": "error", "text": "Failed"}])]}
    texts: List[str] = []
    sess = _CheckSess({}, reload_report=report)
    plain = sess.load_document

    def load(t: str, *x: Any, **k: Any) -> Any:
        texts.append(t)
        return plain(t, *x, **k)

    sess.load_document = load  # type: ignore[method-assign]
    watch = fill_memory.Watch(tir._FMgr(), job, sess, "test")  # pylint: disable=protected-access
    loaded = fill_final._load(tir._FMgr(), job, sess, planned, watch)  # pylint: disable=protected-access
    assert texts == ['lemma a: "A" sorry\nlemma b: "B" by simp\n']
    assert fill_final.rejections(planned, loaded.commands) == ({id(b): "Failed"}, [])
    assert loaded.records is None  # a load that rejected a proof reads no record: the text changes
    assert [r for r, _s in planned.rows] == [b]
