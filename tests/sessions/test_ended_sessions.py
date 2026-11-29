"""A session the server ended answers 404 ``session_gone`` with when and why
(``SessionManager.missing``): the record is bounded, a bad session id is a plain 404, a creation
that failed says nothing was created, and a gateway restart's 404 carries the fill job for the lease
that held it."""

from __future__ import annotations

import asyncio
import threading
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from server.app.errors import (
    GatewayUnavailable,
    PoolExhausted,
    Retry,
    SessionError,
    SessionGone,
    SessionNotFound,
    SessionPoisoned,
    SessionStartError,
    State,
)
from server.app.memory.prover_records import ProverEndState
from server.app.sessions.session_manager import SessionManager

from tests.fill import test_fill_routes as tfr
from tests.fakes.prover import prover_of


# The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
# failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
# (G27), a load's rejected header says the document was reset (G13), a timeout must be positive
# (G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
# has its state and retry (outcomes.py).


def _mgr() -> Any:
    return SessionManager()


def test_g22_an_ended_session_says_when_and_why() -> None:
    m, sid = _mgr(), uuid.uuid4()
    m._lru[sid] = object()  # pylint: disable=protected-access
    m.pop_ended_locked(sid, "it was idle for over 1800 s")
    gone = m.missing(sid)
    assert isinstance(gone, SessionGone) and gone.state is State.DISCARDED
    assert gone.retry is Retry.NEW_SESSION and "idle for over 1800 s" in str(gone)
    other = m.missing(uuid.uuid4())
    assert type(other) is SessionNotFound and other.retry is Retry.NEVER  # pylint: disable=unidiomatic-typecheck


def test_g22_the_record_is_bounded() -> None:
    m = _mgr()
    m.ENDED_KEEP = 3
    ids = [uuid.uuid4() for _ in range(5)]
    for sid in ids:
        m.note_ended(sid, "x")
    assert type(m.missing(ids[0])) is SessionNotFound and isinstance(
        m.missing(ids[-1]), SessionGone
    )  # pylint: disable=unidiomatic-typecheck


def test_g27_a_bad_session_id_is_a_404() -> None:
    m = _mgr()
    with pytest.raises(SessionNotFound, match="is not a session id"):
        m._normalize_session_id("abc")  # pylint: disable=protected-access


def test_g23_g24_a_creation_failure_says_nothing_was_created() -> None:
    m = _mgr()
    for keep in (PoolExhausted("full"), GatewayUnavailable("down")):
        assert m.start_failed("w", keep) is keep  # 503 with Retry-After stays
    bad = m.start_failed("w", RuntimeError("initial theory Foo did not load: Bad theory import"))
    assert isinstance(bad, SessionStartError) and bad.retry is Retry.CHANGE_INPUT
    assert "nothing was created" in str(bad) and bad.state is State.UNCHANGED
    assert m.start_failed("w", RuntimeError("socket closed")).retry is Retry.SAFE


# Fifth fix round C1 (FILLEND6-2, owner Q8-1 (a)): the reaper closes a session only if it still
# holds the lease the reaper judged idle, or is still unleased and idle, read under the pool's lock;
# otherwise it skips the session this sweep, and its record is bound to the judged lease only.
#
# The first test is the reviewer's scratch test ``r6audit_FILLEND/t10_only.py`` (and
# ``test_r6_fillend.py::test_t10_…``) with its assertions inverted: lease A's release and lease B's
# acquire land between the reaper's judgment and its close (the order a queued close thread sees).


def test_c4_fillend6_5_t9_inverted_a_gateway_restarts_404_carries_the_job_for_its_lease() -> None:
    """The reviewer's T9 inverted: a gateway restart ends every session; the holder's 404 carries
    its fill job's last state (no final check ran: ``session_lost``), and only the holder's."""
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access

    async def go() -> Any:
        job = sm.fill.start_fill(
            sess,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
        await asyncio.sleep(0.05)
        sm.gateway = None
        sm.gateway_life.recover_locked()  # pylint: disable=protected-access
        await asyncio.sleep(0.5)
        return job

    asyncio.run(go())
    own = sm.missing(sess.session_id, "lease-1").extra()
    record = own["fill_job"]
    assert record["status"] == "error" and record["stopped_by"] == "session_lost"
    assert "gateway" in record["error"]
    assert "fill_job" not in sm.missing(sess.session_id, "lease-other").extra()


# The caller-reporting audit's round C3 (AUDIT.md): a fill job outlives its discarded session
# (G18); a lost session ends the job as an error, not as a cancellation, and says whose session
# it was (G19); every fill row has a reason (G30); a document load whose reset fails discards the
# session and says so (G21).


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
    held = SimpleNamespace(
        close=lambda: None,
        ml_pid=1,
        lease_id="L",
        session_id=sid,
        prover_end_state=ProverEndState(),
    )
    held.prover = prover_of(held)  # its prover's memory (tests/fakes/prover.py)
    mgr._lru[sid] = held  # pylint: disable=protected-access
    assert mgr.discard_dead(sid, "prover_died") is True
    assert "fill_job" not in mgr.missing(sid).extra()  # another caller: no job (J11b)
    gone = mgr.missing(sid, "L")  # the lease that held the session
    assert isinstance(gone, SessionGone) and "prover process died" in str(gone)
    job = gone.extra()["fill_job"]
    assert job["status"] == "error" and "prover" in job["error"]
    assert job["results"] == [{"outcome": "proved"}] and job["patched_text"] == "by simp"
