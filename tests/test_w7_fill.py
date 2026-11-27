"""Round 3 fix-round review, the fill job (REVIEW_IMPL_ROUND3_ROUND2.md):

- IR-47: the split pass reloaded its text with no strict check, so a strict timeout there was
  kept, against Q1; it is now checked as the fill input was, and a refusal reverts the splits;
- IR-53: an outdated snapshot was an unexplained `error` row with `subgoals: 0`, and try0 and
  nitpick were skipped silently; such a target is now skipped with a reason;
- IR-56: the previous job's done-callback cleared a new job's flag (reviewer L's `l5`).
"""

from __future__ import annotations

import functools

import asyncio
from types import SimpleNamespace
from typing import Any, List

import pytest

from server.app.core.config import Server
from server.app.errors import StrictRefused
from server.app.fill import fill_sorries as fs
from tests.prover_fakes import prover_of
from server.app.fill import fill_splits
from server.app.fill import fill_stages as st
from server.app.smallstep import session_ops
from server.app.strict import strict_steps
from tests.test_fill_stages import _job, _Manager, _Session, run

OUTDATED = {"ok": False, "found": False, "subgoals": -1, "outdated": True, "error": "outdated"}


def test_ir53_an_outdated_probe_skips_the_target_with_a_reason() -> None:
    job = _job(); r = job.results[0]
    m = _Manager([])
    run(st.run_target(m, job, r, _Session(OUTDATED), None))
    assert m.calls == [] and r.outcome == "skipped" and r.reason == st.OUTDATED_REASON
    assert r.to_dict()["subgoals"] == -1


def test_ir53_an_outdated_step_is_skipped_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def sledgehammer_at_command(self, *a: Any, **k: Any) -> Any:
            return OUTDATED

    async def start_op(session: Any, fn: Any, wait_s: float, take_slot: Any = None) -> Any:
        fut: "asyncio.Future[Any]" = asyncio.get_running_loop().create_future()
        fut.set_result(fn())
        return fut

    monkeypatch.setattr(session_ops, "start_op", start_op)
    monkeypatch.setattr(fs, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    # the registry over a pool with no ATP attribution
    mgr = fs.FillJobs(SimpleNamespace(atp=SimpleNamespace(track_sledgehammer=lambda sess: _Null())))
    job = _job(); r = job.results[0]
    step = run(mgr._run_step(job, r.target, 1, S(), None))  # pylint: disable=protected-access
    assert step.outcome == "skipped" and step.reason == st.OUTDATED_REASON and step.subgoals == -1


# what session_ops reads of a session: its request count and the hook of an operation's start
# and end (nothing to count or rank here)
_OPS = dict(_acquire_request=lambda: None, _release_request=lambda: None,
            in_use_changed=lambda: None)


class _Null:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *a: Any) -> None:
        return None


def _split_job() -> Any:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n'); r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k, r.replacement = "split", "split", "conj", 2, fill_splits.split_skeleton(2)
    return job, r


def test_ir47_a_strict_refusal_of_the_reload_reverts_the_splits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    checked: List[bool] = []

    def refuse(sess: Any, **kw: Any) -> Any:
        checked.append(kw.get("refuse_oracles", False))
        raise StrictRefused(["fact `x` rests on cooper"])

    monkeypatch.setattr(strict_steps, "check_document", refuse)
    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    job, r = _split_job()
    sess = SimpleNamespace(last_chunk_report={"report": {"commands": []}},
                           load_document=lambda *a: SimpleNamespace(success=True), **_OPS)
    run(st.run_split_pass(_Manager([]), job, sess, None, fs.TargetResult))
    assert checked == [False]  # every strict refusal of the reload is raised by load() (IR-61)
    assert "the strict check refused the reload" in (r.reason or ""), r.reason


def test_ir47_permissive_reloads_are_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True)
    monkeypatch.setattr(strict_steps, "check_document", lambda *a, **k: pytest.fail("checked"))
    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    job, r = _split_job()
    sess = SimpleNamespace(last_chunk_report={"report": {"commands": []}},
                           load_document=lambda *a: SimpleNamespace(success=True), **_OPS)
    run(st.run_split_pass(_Manager([]), job, sess, None, fs.TargetResult))
    assert "refused the reload" not in (r.reason or "") and job.error is None


def test_ir56_an_old_jobs_callback_leaves_a_new_jobs_flag() -> None:
    async def go() -> None:
        session = SimpleNamespace()
        gate = asyncio.Event()

        async def job1() -> None:
            return None  # its last step: the job's status already reads "done" inside it

        async def job2() -> None:
            await gate.wait()

        t1 = asyncio.ensure_future(job1())
        session_ops.mark_fill_job(session, t1)
        started: List[Any] = []

        async def new_request() -> None:  # a POST …/fill_sorries in the same loop turn
            t2 = asyncio.ensure_future(job2())
            session_ops.mark_fill_job(session, t2)
            started.append(t2)

        asyncio.ensure_future(new_request())
        for _ in range(3):
            await asyncio.sleep(0)
        assert t1.done() and not started[0].done()
        assert session.fill_job_active is True  # the old callback did not clear it
        gate.set()
        await started[0]
        await asyncio.sleep(0)
        assert session.fill_job_active is False

    asyncio.run(go())
