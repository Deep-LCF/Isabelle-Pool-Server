"""Fifth fix round C1 (FILLEND6-2, owner Q8-1 (a)): the reaper closes a session only if it still
holds the lease the reaper judged idle, or is still unleased and idle, read under the pool's lock;
otherwise it skips the session this sweep, and its record is bound to the judged lease only.

The first test is the reviewer's scratch test ``r6audit_FILLEND/t10_only.py`` (and
``test_r6_fillend.py::test_t10_…``) with its assertions inverted: lease A's release and lease B's
acquire land between the reaper's judgment and its close (the order a queued close thread sees)."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, List, Optional

from server.app.sessions.session_class import MemoryAwareSession

from tests.fill import test_fill_routes as tfr


TERMINAL = ("done", "cancelled", "error")


async def _until(pred: Any, limit: float = 10.0) -> None:
    end = time.monotonic() + limit
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


def _reap_with_done_job(monkeypatch: Any, between: Any) -> Any:
    """The reviewer's setup: a real manager, lease-1's job done, the lease idle; ``between`` runs
    after the reaper's judgment and before the real close."""
    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access
    real_close = sm.close_session

    def queued_close(sid: Any, **kw: Any) -> Any:
        between(sm, sess)
        return real_close(sid, **kw)

    async def go() -> Any:
        job = sm.fill.start_fill(
            sess,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
        )
        await _until(lambda: job.status in TERMINAL)
        sm.max_lease_age = 0.0
        sess.last_activity = 0.0
        monkeypatch.setattr(sm, "close_session", queued_close)
        return await sm.sweep.cleanup_once()

    return sm, sess, asyncio.run(go())


def test_c1_t10_inverted_a_lease_taken_over_before_the_close_keeps_its_session(
    monkeypatch: Any,
) -> None:
    def a_releases_b_acquires(sm: Any, sess: Any) -> None:
        sm.release_session(sess.session_id, "lease-1")
        sess.acquire_lease("lease-B")

    sm, sess, closed = _reap_with_done_job(monkeypatch, a_releases_b_acquires)
    assert sess.session_id in sm._lru  # pylint: disable=protected-access  # B's session stays
    assert closed == []
    assert sess.lease_id == "lease-B" and not sess._closed  # pylint: disable=protected-access
    b = sm.missing(sess.session_id, "lease-B").extra()
    assert "fill_job" not in b  # A's work never reaches B


def test_c1_control_the_judged_lease_still_held_is_closed_and_its_record_is_its_own(
    monkeypatch: Any,
) -> None:
    sm, sess, closed = _reap_with_done_job(monkeypatch, lambda sm, sess: None)
    assert closed == [sess.session_id]
    assert sess.session_id not in sm._lru  # pylint: disable=protected-access
    a = sm.missing(sess.session_id, "lease-1").extra()
    assert a["fill_job"]["patched_text"]  # the reaped job's last state, for lease-1 only
    assert "fill_job" not in sm.missing(sess.session_id, "lease-B").extra()


def _session(sid: str) -> MemoryAwareSession:
    return MemoryAwareSession(
        session_id=uuid.UUID(sid),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=tfr._Backend(),
        task_group="default",
    )  # pylint: disable=protected-access


def test_c1_an_unleased_session_acquired_before_the_close_is_skipped(monkeypatch: Any) -> None:
    sm, _ = tfr._real_manager_with_job()  # pylint: disable=protected-access
    with sm._lock:  # pylint: disable=protected-access
        sm._lru.clear()  # pylint: disable=protected-access
    free = _session("00000000-0000-0000-0000-0000000000f1")
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[free.session_id] = free  # pylint: disable=protected-access
    real_close = sm.close_session

    def queued_close(sid: Any, **kw: Any) -> Any:
        free.acquire_lease("lease-B")  # B takes it between the judgment and the close
        return real_close(sid, **kw)

    async def go() -> Any:
        sm.idle_timeout = 0.0
        free.last_activity = 0.0
        monkeypatch.setattr(sm, "close_session", queued_close)
        return await sm.sweep.cleanup_once()

    assert asyncio.run(go()) == []
    assert free.session_id in sm._lru and free.lease_id == "lease-B"  # pylint: disable=protected-access


def test_c1_a_later_session_of_the_sweep_is_judged_again_before_its_job_is_cancelled(
    monkeypatch: Any,
) -> None:
    """The sweep closes its sessions one after another; while the first close runs, the second
    session's lease A2 is released and B2 acquires it. The second is skipped: B2's fill job (if
    any) is not cancelled, its session not closed."""
    sm, _ = tfr._real_manager_with_job()  # pylint: disable=protected-access
    with sm._lock:  # pylint: disable=protected-access
        sm._lru.clear()  # pylint: disable=protected-access
    one, two = (
        _session("00000000-0000-0000-0000-0000000000a1"),
        _session("00000000-0000-0000-0000-0000000000a2"),
    )
    one.acquire_lease("lease-A1")
    two.acquire_lease("lease-A2")
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[one.session_id] = one  # pylint: disable=protected-access
        sm._lru[two.session_id] = two  # pylint: disable=protected-access
    real_close, real_cancel = sm.close_session, sm.fill.cancel_job
    cancelled: List[Any] = []

    def queued_close(sid: Any, **kw: Any) -> Any:
        if sid == one.session_id:
            sm.release_session(two.session_id, "lease-A2")
            two.acquire_lease("lease-B2")
        return real_close(sid, **kw)

    async def recording_cancel(sid: Any, *a: Any, **k: Any) -> Any:
        cancelled.append(sid)
        return await real_cancel(sid, *a, **k)

    async def go() -> Any:
        sm.max_lease_age = 0.0
        one.last_activity = two.last_activity = 0.0
        monkeypatch.setattr(sm, "close_session", queued_close)
        monkeypatch.setattr(sm.fill, "cancel_job", recording_cancel)
        return await sm.sweep.cleanup_once()

    assert asyncio.run(go()) == [one.session_id]
    assert two.session_id not in cancelled
    assert two.session_id in sm._lru and two.lease_id == "lease-B2"  # pylint: disable=protected-access


# The seventh round, item 7 (MEM8-1, MEM8-2; owner D1, 2026-11-24): eviction at critical.
#
# - The sweep's relief (L2) at critical closes idle sessions with no lease one at a time, with a
#   reading after each, while the tier is critical, whatever the plan says (L2a: the idle sessions'
#   counted memory cannot end the pressure; L2b: the idle sessions have no RSS reading).
# - The host-floor rule stays as the owner stated it (measured memory only).
#
# (The create's counted plan and its unknown path, C1 and decision 3 (b), went with the size
# estimates: the memory round, sub-decision ③; a create now runs the same relief.)
#
# The reviewer's scratch tests (``SP/rv8_tests/test_mem8_scratch.py``), which asserted the
# behaviour before the replacement round and failed on ``ca3927d``, are kept as they stood.

# --- item 9, END8-3 (owner D5): every call under a lease counts as use for the reaper ------------


def _leased_session_with_old_activity() -> Any:
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415
    from tests.fill import test_fill_isolation as tir  # noqa: PLC0415

    sm = SessionManager()
    s = tir._session(sm)  # pylint: disable=protected-access
    s.acquire_lease("L1")
    s.last_activity = time.time() - 7000
    return sm, s


def test_a_read_under_a_lease_moves_the_activity_time_the_reaper_reads() -> None:
    """Any call under the lease (here: its lease check, as every session route does) moves the
    session's activity time, so a holder that only reads (goals, hover, source, facts), rolls back
    or deletes a fill job keeps its session; the reaper's "no use for ISABELLE_MAX_LEASE_AGE"
    counts it (one place: deps)."""
    from server.app.api.v1 import deps  # noqa: PLC0415

    sm, s = _leased_session_with_old_activity()
    assert deps.leased_session(str(s.session_id), "L1", sm) is s
    assert time.time() - s.last_activity < 60


def test_a_call_with_a_wrong_lease_moves_nothing() -> None:
    from server.app.api.v1 import deps  # noqa: PLC0415

    sm, s = _leased_session_with_old_activity()
    old = s.last_activity
    try:
        deps.leased_session(str(s.session_id), "not-the-lease", sm)
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    else:
        raise AssertionError("a wrong lease was accepted")
    assert s.last_activity == old


# Fourth fix round, Part B (memory; the reviewer's MEM re-audit of the third fix round,
# 2026-11-23). Unit-level fakes only: no server, no Isabelle. Each test starts from the reviewer's
# scratch test for its finding (``r5audit_MEM/snap2/tests/test_mem5_scratch.py``), inverted.

# ---- C1, the reaper's 404 (the FILL helper's residue, in the sweep's files) --------------------


def test_c1_the_reapers_404_carries_the_jobs_last_state_for_its_lease():
    """A reaped lease's fill job ends with stopped_by "reap"; the holder's next call meets the 404
    session_gone, which carries that job's last state for its lease only (J11b), as a discard's
    404 does (the brief's C1: the fields on the 404 record too)."""
    from tests.fill import test_fill_routes as tfr  # noqa: PLC0415

    sm, sess = tfr._real_manager_with_job()  # pylint: disable=protected-access

    async def go() -> None:
        sm.fill.start_fill(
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

    asyncio.run(go())
    gone = sm.missing(sess.session_id, "lease-1").extra()
    assert gone.get("fill_job", {}).get("stopped_by") == "reap", gone
    # the reap lands during the first step, with nothing to check: not_needed (fifth round RV6-2)
    assert (
        gone["fill_job"]["final_check"]["status"],
        gone["fill_job"]["final_check"]["cause"],
    ) == ("not_needed", None)
    assert "fill_job" not in sm.missing(sess.session_id).extra()  # another caller: none (J11b)
