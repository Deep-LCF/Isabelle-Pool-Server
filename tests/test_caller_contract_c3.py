"""The caller-reporting audit's round C3 (AUDIT.md): a fill job outlives its discarded session
(G18); a lost session ends the job as an error, not as a cancellation, and says whose session
it was (G19); every fill row has a reason (G30); a document load whose reset fails discards the
session and says so (G21)."""

from __future__ import annotations

import threading
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from server.app.errors import SessionGone, SessionPoisoned
from server.app.fill import fill_cuts
from server.app.fill import fill_sorries as fs
from server.app.fill import fill_stages as st
from server.app.memory.prover_records import ProverEndState
from server.app.sessions.session_manager import SessionManager
from tests.prover_fakes import prover_of
from tests.test_fill_stages import _job


class _Mgr(SessionManager):
    """The pool, whose fill job registry is this fake (``fill_status``, ``cancel_job_nowait``,
    ``forget_job``)."""

    def __init__(self, job_body: Dict[str, Any]) -> None:
        super().__init__()
        self.fill = self  # type: ignore[assignment]
        self.body = job_body
        self.cancelled: List[Any] = []

    def fill_status(self, sid: Any) -> Dict[str, Any]:
        return dict(self.body)

    def cancel_job_nowait(self, sid: Any) -> None:
        self.cancelled.append(sid)

    def forget_job(self, sid: Any) -> None:
        pass


def test_g18_a_discarded_session_s_404_carries_its_fill_job() -> None:
    sid = uuid.uuid4()
    mgr = _Mgr({"status": "running", "results": [{"outcome": "proved"}], "patched_text": "by simp"})
    held = SimpleNamespace(close=lambda: None, ml_pid=1, lease_id="L", session_id=sid,
                           prover_end_state=ProverEndState())
    held.prover = prover_of(held)  # its prover's memory (tests/prover_fakes.py)
    mgr._lru[sid] = held  # pylint: disable=protected-access
    assert mgr.discard_dead(sid, "prover_died") is True
    assert "fill_job" not in mgr.missing(sid).extra()  # another caller: no job (J11b)
    gone = mgr.missing(sid, "L")  # the lease that held the session
    assert isinstance(gone, SessionGone) and "prover process died" in str(gone)
    job = gone.extra()["fill_job"]
    assert job["status"] == "error" and "prover" in job["error"]
    assert job["results"] == [{"outcome": "proved"}] and job["patched_text"] == "by simp"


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
    assert all(r.reason == "cancelled before this sorry was tried" for r in job.results
               if r.outcome == "skipped")


def test_g30_a_backend_step_error_is_the_row_s_reason() -> None:
    step = fs._classify_step({"found": False, "error": "no command with index 9"})  # pylint: disable=protected-access
    assert step.outcome == "error" and step.reason == "no command with index 9"


def test_g30_a_probe_that_did_not_run_says_so() -> None:
    result = SimpleNamespace(nitpick="", nitpick_text="")
    assert st._probe_not_run(result, "timeout") == {}  # pylint: disable=protected-access
    assert result.nitpick == "not_run" and "did not run (timeout)" in result.nitpick_text


def test_g21_a_load_whose_reset_fails_discards_the_session() -> None:
    from tests.smallstep.test_document_sync import _DOC_V1, _make_session  # pylint: disable=import-outside-toplevel

    session = _make_session()
    session.backend_used = True  # a used backend: the load resets first

    def reset() -> None:
        raise RuntimeError("Session start failed for session='HOL'")

    session.backend.raw.reset = reset
    with pytest.raises(SessionPoisoned, match="the load's reset failed: Session start failed"):
        session.load_document(_DOC_V1, None, None, 30.0, False)
    assert getattr(session, "poisoned", False) is True
