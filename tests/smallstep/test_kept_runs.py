"""SRV-23 (S16): a run kept by an incremental `PUT …/document` is bounded and shown.

A sync that times out keeps its run (Bug 15's named exception). The session records when
(``background_since``); a settled load clears it; the sweep resets a session whose kept run
is older than ``Timeouts.KEEP_MAX_S`` and has no call in flight; the next load says why it
starts fresh. No Isabelle: the fake Py4J proxy of test_document_sync.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from server.app.core.config import Timeouts
from server.app.smallstep import kept_runs, session_ops
from server.app.memory.memory_policy import MemoryPolicy, session_facts_row
from tests.fakes.prover import prover_of
from server.app.sessions.session_manager import SessionManager

from tests.smallstep.test_document_sync import _DOC_V1, _DOC_V2, _SYNC_OK_REPORT, _make_session

_SYNC_TIMED_OUT = (
    '{"timed_out": true, "success": false, "proof_open": null, "pending_qed": false, '
    '"used_sorry": false, "elapsed_ms": 5000, "line_semantics": "absolute", '
    '"commands": [{"i": 3, "line": 3, "node_line": 3, "kind": "lemma", '
    '"status": "running", "messages": []}]}'
)


def _kept_session():
    s = _make_session()
    s.load_document(_DOC_V1, report=True)
    s.backend.raw.sync_reply = _SYNC_TIMED_OUT
    s.load_document(_DOC_V2, report=True, timeout=5)
    return s


def test_a_timed_out_sync_sets_background_since_and_a_settled_load_clears_it():
    s = _make_session()
    s.load_document(_DOC_V1, report=True)
    assert s.background_since is None
    s.backend.raw.sync_reply = _SYNC_TIMED_OUT
    before = time.time()
    s.load_document(_DOC_V2, report=True, timeout=5)
    assert s.background_since is not None and s.background_since >= before
    first = s.background_since
    s.load_document(_DOC_V1, report=True, timeout=5)  # still running: the first start stays
    assert s.background_since == first
    s.backend.raw.sync_reply = _SYNC_OK_REPORT
    s.load_document(_DOC_V2, report=True)
    assert s.background_since is None


def test_a_timed_out_reset_load_keeps_nothing():
    s = _make_session()  # first load: reset path, the insert is discarded on timeout
    kept_runs.note_load(s, sync_used=False, report={"timed_out": True})
    assert s.background_since is None


def test_overdue_needs_the_bound_and_no_call_in_flight(monkeypatch):
    monkeypatch.setattr(Timeouts, "KEEP_MAX_S", 20.0)
    s = _kept_session()
    t0 = s.background_since
    assert not kept_runs.overdue(s, t0 + 19)
    assert kept_runs.overdue(s, t0 + 20)
    s._acquire_request()
    try:
        assert not kept_runs.overdue(s, t0 + 60)
    finally:
        s._release_request()
    assert s.background_since == t0


def test_the_sweep_skips_a_session_whose_lock_is_held(monkeypatch):
    """SRV-26: the operation lock, not a claim inside stop_kept_run, keeps the reset away
    from a running operation; the sweep leaves a busy session for its next pass."""
    monkeypatch.setattr(Timeouts, "KEEP_MAX_S", 20.0)
    s = _kept_session()
    s.update_activity()
    s.background_since = time.time() - 21
    mgr = _manager_with(s)
    resets = s.backend.raw.reset_calls

    async def go():
        lock = session_ops.op_lock(s)
        await lock.acquire()
        try:
            await mgr.sweep.cleanup_once()
        finally:
            lock.release()

    asyncio.run(go())
    assert s.background_since is not None and s.backend.raw.reset_calls == resets


def test_stop_resets_and_the_next_load_says_why(monkeypatch):
    monkeypatch.setattr(Timeouts, "KEEP_MAX_S", 20.0)
    s = _kept_session()
    resets = s.backend.raw.reset_calls
    assert kept_runs.stop_kept_run(s) is True
    assert s.backend.raw.reset_calls == resets + 1
    assert s.background_since is None and not s.in_use
    assert s._loaded_text is None and s.last_chunk_report is None
    assert kept_runs.stop_kept_run(s) is False  # nothing left to stop
    result = s.load_document(_DOC_V1, report=True)
    assert "ISABELLE_KEEP_MAX_S" in result.output and "starts fresh" in result.output
    assert s.command_history[-1]["type"] == "document_load"  # the reset path, not a sync
    assert s.fresh_reason is None
    again = s.load_document(_DOC_V1, report=True)
    assert "ISABELLE_KEEP_MAX_S" not in (again.output or "")


def _manager_with(session):
    session.prover = prover_of(session)  # a pool's session carries its prover's memory (none)
    mgr = SessionManager()
    mgr._lru = {session.session_id: session}
    mgr.idle_timeout = 3600.0
    mgr.max_lease_age = 3600.0
    mgr.memory_management_enabled = False
    mgr.gateway = None
    return mgr


def test_a_kept_run_that_finished_by_itself_is_not_reset():
    """SRV-29 (round 3, U8): the marker is cleared only by a later load, and an unchanged
    file is never reloaded, so the sweep asks the node first."""
    s = _kept_session()
    resets = s.backend.raw.reset_calls
    s.backend.raw.settled = True
    assert kept_runs.stop_kept_run(s) is False
    assert s.background_since is None and s.backend.raw.reset_calls == resets
    assert getattr(s, "fresh_reason", None) is None


def test_a_kept_run_still_running_is_reset():
    s = _kept_session()
    resets = s.backend.raw.reset_calls
    s.backend.raw.settled = False
    assert kept_runs.stop_kept_run(s) is True
    assert s.background_since is None and s.backend.raw.reset_calls == resets + 1


def test_the_sweep_stops_an_overdue_run_and_only_that(monkeypatch):
    monkeypatch.setattr(Timeouts, "KEEP_MAX_S", 20.0)
    s = _kept_session()
    s.update_activity()  # not idle: the idle reaper leaves it alone
    mgr = _manager_with(s)
    resets = s.backend.raw.reset_calls
    asyncio.run(mgr.sweep.cleanup_once())  # inside the bound
    assert s.background_since is not None and s.backend.raw.reset_calls == resets
    s.background_since = time.time() - 21
    asyncio.run(mgr.sweep.cleanup_once())
    assert s.background_since is None and s.backend.raw.reset_calls == resets + 1
    assert s.session_id in mgr._lru  # reset, not closed


def test_a_leased_session_is_stopped_too(monkeypatch):
    monkeypatch.setattr(Timeouts, "KEEP_MAX_S", 20.0)
    s = _kept_session()
    s.update_activity()
    assert s.try_acquire_lease("L1")
    s.background_since = time.time() - 21
    asyncio.run(_manager_with(s).sweep.cleanup_once())
    assert s.background_since is None and s.leased


def test_background_since_shows_in_the_listing_and_the_facts():
    s = _kept_session()
    mgr = _manager_with(s)
    (entry,) = mgr.list_sessions()
    assert entry["background_since"] == s.background_since
    assert session_facts_row(s, time.time())["background_since"] == s.background_since


def test_the_bound_defaults_to_the_request_cap():
    """In a child process: reloading config here would leave other modules on the old class."""

    def bound(**env: str) -> str:
        child = {k: v for k, v in os.environ.items() if not k.startswith("ISABELLE_")}
        out = subprocess.run(
            [
                sys.executable,
                "-c",
                "from server.app.core.config import Timeouts as T; "
                "print(T.KEEP_MAX_S, T.REQUEST_CAP_S)",
            ],
            cwd=Path(__file__).resolve().parents[2],
            env={**child, **env},
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.split()[-2:]

    assert bound() == ["3600.0", "3600.0"]
    assert bound(ISABELLE_KEEP_MAX_S="0", ISABELLE_REQUEST_TIMEOUT_CAP="900") == ["900.0", "900.0"]
    assert bound(ISABELLE_KEEP_MAX_S="20")[0] == "20.0"


@pytest.fixture(autouse=True)
def _no_rss_scan(monkeypatch):
    monkeypatch.setattr(MemoryPolicy, "sample_sessions_rss", lambda self: None, raising=False)
