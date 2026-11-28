"""SRV-34 (PENDING §2 6b; owner 2026-11-16: "Fix it now"): the memory sweep leaves a session
alone while an operation runs on it. A reset (a document load) starts a new prover, so the
old pid is gone mid-operation; the sweep used to take that for a dead prover and close the
session under the in-flight request, which then hung. No Isabelle: /proc and the process table
are faked."""

from __future__ import annotations

from server.app.core import procfs
from tests.psutil_fake import install

from tests.test_session_memory import _manager_with, _session, _stats


def test_the_sweep_skips_a_session_in_use_and_still_discards_an_idle_dead_one(tmp_path, monkeypatch):
    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc"))  # no pid exists
    install(monkeypatch, {})
    busy, idle = _session(), _session()
    _stats(busy, "300")
    _stats(idle, "400")
    sm = _manager_with([busy, idle])
    busy._acquire_request()  # pylint: disable=protected-access  # an operation runs (mid-reset)
    try:
        out = sm.memory_policy.sample_sessions_rss(now=1.0)
    finally:
        busy._release_request()  # pylint: disable=protected-access
    assert busy.session_id in sm._lru  # pylint: disable=protected-access
    assert idle.session_id not in sm._lru  # pylint: disable=protected-access
    assert out["dead"] == 1


def test_idle_only_refuses_a_session_that_became_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc"))
    s = _session()
    sm = _manager_with([s])
    s._acquire_request()  # pylint: disable=protected-access  # a request began after the check
    try:
        assert sm.discard_dead(s.session_id, idle_only=True) is False
        assert s.session_id in sm._lru  # pylint: disable=protected-access
        assert sm.discard_dead(s.session_id) is True  # the request path's own discard still works
    finally:
        s._release_request()  # pylint: disable=protected-access
