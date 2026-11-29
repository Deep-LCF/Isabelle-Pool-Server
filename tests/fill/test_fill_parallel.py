"""The fill job's helper sessions (``parallel``): each takes targets from the queue; an error or a
cancel stops the others and releases every helper once its step has ended; the job reports the
parallelism that ran."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

import pytest

from server.app.errors import Retry, SessionBusyError, State
from server.app.fill import fill_stages
from tests.fill.test_fill_job import _cmd, _JobMgr, _Session
from tests.fill.test_fill_splits import _ProbeSession

# FILL-1 (decision D5, B-23 C3): chunk mode is gone; a timed-out document load starts no
# job; the job reports the parallelism that actually ran.


def test_the_job_reports_the_parallelism_that_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_siblings(*a, **k):
        return []  # no sibling session could be had

    monkeypatch.setattr(fill_stages, "acquire_siblings", no_siblings)
    s, mgr = _Session({}, delay=0.0), _JobMgr()

    async def go() -> None:
        job = mgr.fill.start_fill(
            s,
            text="lemma a: A sorry\n",
            commands=[_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=12)],
            timeout_s=5,
            max_total_s=1.0,
            provers="",
            parallel=3,
        )
        t = time.time()
        while job.status not in ("done", "cancelled", "error") and time.time() - t < 5:
            await asyncio.sleep(0.05)
        assert mgr.fill.fill_status(s.session_id)["parallel"] == 1  # asked for 3, ran with 1

    asyncio.run(go())


# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts:
# tests/live/test_full_operation_live.py. The evaluation side (F6, and G5's tests of F6 and F7) is
# in the evaluation repository.

# ----- F5: a parallel job's helper sessions are released, and an error stops every worker -------


class _Helper(_ProbeSession):
    """A fill fake whose sledgehammer step takes ``delay`` s (or raises), with ``in_use``."""

    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        super().__init__(_PAR_REPLIES, 0.0)
        self.delay, self.fail = delay, fail

    def sledgehammer_at_command(
        self, index: int, subgoal: int, timeout_s: int, max_proofs: int, provers: str
    ) -> Any:
        if self.fail:
            time.sleep(0.05)
            raise RuntimeError("Python wait expired while the backend ran (stand-in)")
        return super().sledgehammer_at_command(index, subgoal, timeout_s, max_proofs, provers)


_PAR_CMDS: list = []


_PAR_REPLIES: Dict[Any, Any] = {}


for _k in range(6):
    _PAR_CMDS += [_cmd(2 + 4 * _k, "lemma", _k + 1), _cmd(4 + 4 * _k, "sorry", _k + 1, col=12)]
    _PAR_REPLIES[(2 + 4 * _k, 1)] = {"found": True, "subgoals": 1, "results": ["No proof found"]}


_PAR_TEXT = "".join(f"lemma l{k}: A sorry\n" for k in range(6))


class _ParMgr(_JobMgr):
    def __init__(self, helper: Any) -> None:
        super().__init__()
        self.helper, self.released, self.closed = helper, [], []

    def release_session(self, sid: Any, lease: str) -> bool:
        if self.helper.in_use:
            raise SessionBusyError("busy and cannot be released")
        self.released.append(sid)
        return True

    def close_session(self, sid: Any, **kw: Any) -> bool:
        self.closed.append(sid)
        return True


def _parallel_job(monkeypatch: Any, primary: Any, helper: Any) -> Any:
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel

    async def one_helper(manager: Any, job: Any, session: Any, n: int) -> list:
        return [(helper, "lease-h")]

    monkeypatch.setattr(fill_stages, "acquire_siblings", one_helper)
    mgr = _ParMgr(helper)
    job = mgr.fill.start_fill(
        primary,
        text=_PAR_TEXT,
        commands=_PAR_CMDS,
        timeout_s=20,
        max_total_s=600,
        provers="",
        try0_s=0,
        nitpick_s=0,
        split=False,
        parallel=2,
    )
    return mgr, job


def test_f5_a_worker_error_stops_the_other_workers_and_releases_the_helper(monkeypatch) -> None:
    async def go() -> Any:
        helper = _Helper(delay=0.3)
        mgr, job = _parallel_job(monkeypatch, _Helper(fail=True), helper)
        await asyncio.wait_for(job.task, 10.0)
        n_end, rows_end = len(helper.calls), [r.outcome for r in job.results]
        await asyncio.sleep(1.0)
        return job, mgr, helper, n_end, rows_end

    job, mgr, helper, n_end, rows_end = asyncio.run(go())
    assert job.status == "error", job.status
    assert len(helper.calls) == n_end, "a helper worker went on after the job ended"
    assert [r.outcome for r in job.results] == rows_end, "rows changed after the job ended"
    assert mgr.released == [helper.session_id] and not helper.in_use, (mgr.released, mgr.closed)


def test_f5_a_cancel_releases_the_helper_once_its_step_has_ended(monkeypatch) -> None:
    async def go() -> Any:
        helper, primary = _Helper(delay=0.5), _Helper(delay=0.5)
        mgr, job = _parallel_job(monkeypatch, primary, helper)
        await asyncio.sleep(0.2)  # both workers are in a step's thread now
        assert helper.in_use
        await mgr.fill.cancel_job(primary.session_id)
        return mgr, helper, job

    mgr, helper, job = asyncio.run(go())
    assert job.status == "cancelled"
    assert mgr.released == [helper.session_id] and not helper.in_use, (mgr.released, mgr.closed)


def test_f5_a_cancel_while_helpers_are_acquired_releases_them() -> None:
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.fill.fill_sorries import FillJob  # pylint: disable=import-outside-toplevel

    class _Slow(_ProbeSession):
        def load_document(self, *a: Any, **k: Any) -> Any:
            time.sleep(0.5)
            return None

    class _Acq(_ParMgr):
        async def acquire_session(self, **kw: Any) -> Any:
            return self.helper, True, "lease-h"

    async def go() -> Any:
        helper = _Slow({}, 0.0)
        mgr = _Acq(helper)
        job = FillJob(
            session_id="p",
            text="x",
            timeout_s=5,
            max_total_s=60,
            provers="",
            targets=[],
            parallel=2,
            load_timeout=5,
        )
        task = asyncio.ensure_future(
            fill_stages.acquire_siblings(mgr.fill, job, _ProbeSession({}, 0.0), 1)
        )
        await asyncio.sleep(0.1)  # the helper is acquired and loading
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0.8)
        return mgr, helper

    mgr, helper = asyncio.run(go())
    assert mgr.released == [helper.session_id], "a helper acquired before the cancel stayed leased"


def test_g5_f5_after_an_error_the_helper_takes_no_new_target(monkeypatch) -> None:
    """Agent F (mutation M5a: an error waits for the other workers instead of cancelling them)."""

    async def go() -> Any:
        helper = _Helper()
        plain = helper.fill_queries.sledgehammer_at_command

        def slow(*a: Any, **k: Any) -> Any:
            time.sleep(0.3)
            return plain(*a, **k)

        helper.fill_queries.sledgehammer_at_command = slow  # type: ignore[method-assign]
        _mgr, job = _parallel_job(monkeypatch, _Helper(fail=True), helper)
        await asyncio.wait_for(job.task, 10.0)
        return job, helper

    job, helper = asyncio.run(go())
    assert job.status == "error"
    assert len(helper.calls) <= 1, (
        f"the helper ran {len(helper.calls)} steps after the primary's error"
    )


def test_g5_f5_a_helper_whose_load_failed_is_released() -> None:
    """Mutation M5e: a helper whose load did not reproduce the command count was never released."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.fill.fill_sorries import FillJob  # pylint: disable=import-outside-toplevel

    class _Mismatch(_ProbeSession):
        def load_document(self, *a: Any, **k: Any) -> Any:
            self.last_chunk_report = {"report": {"commands": [1, 2, 3]}}  # not the primary's count
            return SimpleNamespace(success=True)

    class _Acq(_ParMgr):
        async def acquire_session(self, **kw: Any) -> Any:
            return self.helper, True, "lease-h"

    helper = _Mismatch({}, 0.0)
    mgr = _Acq(helper)
    job = FillJob(
        session_id="p",
        text="x",
        timeout_s=5,
        max_total_s=60,
        provers="",
        targets=[],
        parallel=2,
        load_timeout=5,
    )
    got = asyncio.run(fill_stages.acquire_siblings(mgr.fill, job, _ProbeSession({}, 0.0), 1))
    assert got == [] and mgr.released == [helper.session_id], (got, mgr.released, mgr.closed)


# The pre-merge round after the re-audit (REVIEW_FULL_OPERATION_ROUND2.md §2, G1–G6), host side:
# one section per item, each failing before its fix. Agent F's scenario tests and the missing
# tests of G5 are in tests/test_full_operation_fixes.py; the arbiter's tests (G1's other half, G2)
# are in the evaluation repository.

# ----- G3: the cancel's bound covers the probe and a first load; past it, say so and release later


class _Backend:
    def submit(self, fn: Any) -> Any:
        import concurrent.futures  # pylint: disable=import-outside-toplevel

        fut: Any = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001  pylint: disable=broad-exception-caught
            fut.set_exception(e)
        return fut

    def close(self) -> None:
        pass


def _real(sm: Any, lease: str) -> Any:
    """A real session (agent F's scale model) whose try0/nitpick probe takes 1 s."""
    import time  # pylint: disable=import-outside-toplevel
    import uuid  # pylint: disable=import-outside-toplevel

    from server.app.sessions.session_class import MemoryAwareSession  # pylint: disable=import-outside-toplevel

    s = MemoryAwareSession(
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(),
        task_group="default",
    )
    s.acquire_lease(lease)
    s.fill_queries.fill_probe_at_command = lambda *a, **k: (  # type: ignore[method-assign]
        time.sleep(1.0)
        or {
            "ok": True,
            "subgoals": 1,
            "goal": "A",
            "shape": "atom",
            "split": 1,
            "try0": "",
        }
    )
    s.fill_queries.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True,
        "subgoals": 1,
        "results": ["No proof found"],
    }
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s


def test_g3_a_probe_past_the_cancel_wait_is_said_and_its_helper_released_later(monkeypatch) -> None:
    """Agent F's scale model (re-audit N1): the wait scaled to 0.3 s against a 1 s probe, as
    210 s against 225 s for try0_s 30, nitpick_s 60. First the real bound itself."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.api.v1.routes.fill import fill_cancel  # pylint: disable=import-outside-toplevel
    from server.app.core.budgets import fill_probe_wait_s  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.gateway.backend_waits import report_call_wait_s, reset_wait_s  # pylint: disable=import-outside-toplevel
    from server.app.sessions.session_manager import SessionManager  # pylint: disable=import-outside-toplevel
    from tests.fill.test_fill_job import _cmd  # pylint: disable=import-outside-toplevel

    problems = []
    bound = fill_stages.job_wait_s(
        SimpleNamespace(timeout_s=30, try0_s=30, nitpick_s=60, load_timeout=120.0)
    )
    if bound < fill_probe_wait_s(30, 60):
        problems.append(f"the bound {bound} s is below the probe's {fill_probe_wait_s(30, 60)} s")
    if bound < reset_wait_s() + report_call_wait_s(120.0):
        problems.append(f"the bound {bound} s is below a first load with its reset")

    monkeypatch.setattr(fill_stages, "job_wait_s", lambda job: 0.3)

    async def go() -> Any:
        sm = SessionManager()
        sm.memory_management_enabled = False
        primary, helper = _real(sm, "lease-p"), _real(sm, "lease-h")

        async def one_helper(manager: Any, job: Any, session: Any, n: int) -> list:
            return [(helper, "lease-h")]

        monkeypatch.setattr(fill_stages, "acquire_siblings", one_helper)
        cmds = [
            _cmd(0, "lemma", 1),
            _cmd(1, "sorry", 1, col=12),
            _cmd(2, "lemma", 2),
            _cmd(3, "sorry", 2, col=12),
        ]
        sm.fill.start_fill(
            primary,
            text="lemma a: A sorry\nlemma b: B sorry\n",
            commands=cmds,
            timeout_s=30,
            max_total_s=600,
            provers="",
            try0_s=30,
            nitpick_s=60,
            parallel=2,
        )
        await asyncio.sleep(0.2)
        assert primary.in_use and helper.in_use  # both probes run
        answer = await fill_cancel(session=primary, session_manager=sm)
        await asyncio.sleep(1.5)  # every probe has ended now
        return answer, helper.leased, helper.in_use

    answer, leased, in_use = asyncio.run(go())
    said = {k: answer.get(k) for k in ("cancelled", "status", "state", "retry")}
    if (said["state"], said["retry"]) != ("unknown", "check_state") or "still" not in str(
        answer.get("note")
    ):
        problems.append(f"the cancel answered as if the session were free: {said}")
    if leased or in_use:
        problems.append(f"the helper stayed leased (leased={leased}, in_use={in_use})")
    assert not problems, problems
