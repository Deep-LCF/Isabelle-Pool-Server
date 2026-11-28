"""Per-session memory attribution + prover death (plan §2.B part 2, review B2).

No Isabelle: a fake threaded backend answers the JVM reads (``ml_pid``, ``ml_heap``); /proc is a
fake tree. Covers: prover_alive, expiry fields, discard_dead + sweep sampling, listing fields. (The
overlay probe's tests went with the probe: the memory round, sub-decision ④;
``tests/test_memory_round_heap.py`` covers the reads.)
"""

from __future__ import annotations

from types import SimpleNamespace

import concurrent.futures
import threading
import time
import uuid

import pytest

from server.app.core import metrics
from server.app.core import procfs
from tests.fakes.processes import Proc, install
from server.app.smallstep.session import SessionStatus
from server.app.sessions.session_manager import SessionManager
from server.app.sessions.session_class import MemoryAwareSession
from server.app.memory.session_memory import (
    ProverMemory,
    expiry_fields,
    memory_fields,
    refresh_memory,
    prover_dead,
)

HEAP = ("age_ms=0\nsize_heap=521142272\nsize_heap_free_last_GC=519615088\n"
        "size_heap_free_last_full_GC=0\nfull_GCs=0")


def _stats(s, pid="4242"):
    """The session's prover pid and heap figures, as Heap_Watch gives them."""
    s.prover.record_pid(pid)
    s.prover.record_heap(HEAP)


class _Raw:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def ml_heap(self):
        return ""

    def ml_pid(self):
        return ""

    def exit(self):
        return None


class _Backend:
    """ThreadedBackend stand-in: runs jobs inline, returns concurrent futures."""

    def __init__(self, answers=()):
        self.raw = _Raw(answers)

    def submit(self, fn):
        fut = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001
            fut.set_exception(e)
        return fut

    def close(self):
        return None


def _session(answers=()):
    return MemoryAwareSession(
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(answers),
        task_group="default",
    )


# ------------------------------------------------------------ records


def test_helpers_read_the_sessions_prover_memory():
    """The module helpers read the session's own prover memory (``session.prover``): a closed
    session reads nothing, a prover whose pid is not known is not dead, and its listing has no
    figures."""
    s = SimpleNamespace(status=SessionStatus.CLOSED)
    s.prover = ProverMemory(s)
    assert refresh_memory(s) is False
    assert prover_dead(s) is False
    assert memory_fields(s)["rss_mb"] is None


def test_prover_alive_uses_proc(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    (root / "4242").mkdir(parents=True)
    (root / "4242" / "stat").write_text(_full_stat(4242, 1000))
    monkeypatch.setattr(procfs, "PROC_ROOT", str(root))
    s = _session()
    assert s.prover.prover_alive() is None and prover_dead(s) is False  # pid unknown
    _stats(s)
    assert s.prover.prover_alive() is True and prover_dead(s) is False
    (root / "4242" / "stat").unlink()
    (root / "4242").rmdir()
    assert s.prover.prover_alive() is False and prover_dead(s) is True


def test_expiry_fields():
    class _S:
        last_activity = 1000.0
        leased = False

    f = expiry_fields(_S(), now=1100.0, idle_timeout=1800, max_lease_age=7200)
    assert f == {
        "idle_s": 100.0,
        "idle_expires_at": 2800.0,
        "lease_expires_at": None,
        "expires_in_s": 1700.0,
    }
    _S.leased = True
    f = expiry_fields(_S(), now=1100.0, idle_timeout=1800, max_lease_age=7200)
    assert f["lease_expires_at"] == 8200.0 and f["expires_in_s"] == 7100.0
    assert f["idle_expires_at"] is None  # the idle timeout does not apply while leased


def _full_stat(pid: int, starttime: int) -> str:
    """A 52-field /proc/<pid>/stat line (start time is field 22)."""
    fields = [str(pid), "(poly)", "S", "1", "1", "1", "0", "-1", "4194560"] + ["0"] * 12
    fields.append(str(starttime))  # field 22
    fields += ["0"] * 30
    return " ".join(fields) + "\n"


def test_start_time_guard_detects_pid_reuse(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    d = root / "4242"
    d.mkdir(parents=True)
    (d / "stat").write_text(_full_stat(4242, 1000))
    monkeypatch.setattr(procfs, "PROC_ROOT", str(root))
    install(monkeypatch, {4242: Proc(1, "poly", rss=100 * 1024)})  # the pid is listed
    s = _session()
    _stats(s)  # pid 4242, start time 1000 recorded
    assert s.prover.ml_starttime == 1000 and s.prover.prover_alive() is True
    (d / "stat").write_text(_full_stat(4242, 5000))  # same pid, a NEW process
    assert s.prover.prover_alive() is False and prover_dead(s) is True
    sm = _manager_with([s])
    assert sm.memory_policy.sample_sessions_rss(now=1.0) == {"sampled": 0, "dead": 1}
    assert s.session_id not in sm._lru


def test_check_prover_dead_uses_phase_when_pid_unknown():
    s = _session()
    assert (
        s.prover.check_prover_dead() is False
    )  # fake backend has no session_phase -> can't tell
    s.backend.raw.session_phase = lambda: "Terminated(Process_Result(137))"
    assert s.prover.check_prover_dead() is True and s.prover.ml_phase.startswith("Terminated")
    s.backend.raw.session_phase = lambda: "Ready"
    assert s.prover.check_prover_dead() is False


def test_memory_fields_never_expose_pid():
    s = _session()
    _stats(s)
    s.prover.set_rss(850 * 1024**2, now=5.0)
    fields = s.prover.memory_fields()
    assert fields["rss_mb"] == 850.0 and fields["heap_mb"] == 497.0
    assert "pid" not in repr(fields) and "ml_pid" not in fields


# ------------------------------------------------- manager: discard + sampling


def _manager_with(sessions):
    sm = SessionManager()
    sm.memory_management_enabled = False
    with sm._lock:
        for s in sessions:
            sm._lru[s.session_id] = s
    return sm


def _counter(metric, label):
    return metric.labels(label)._value.get()


def test_discard_dead_removes_session_and_counts():
    alive, dead = _session(), _session()
    sm = _manager_with([alive, dead])
    before = (
        _counter(metrics.sessions_evicted, "prover_died"),
        _counter(metrics.memory_failures, "prover_died"),
    )
    assert sm.discard_dead(dead.session_id) is True
    assert sm.discard_dead(dead.session_id) is False  # already gone
    ids = {e["session_id"] for e in sm.list_sessions()}
    assert ids == {str(alive.session_id)}
    assert sm.get_lru_info()["active_sessions"] == 1
    assert dead.status == SessionStatus.CLOSED
    after = (
        _counter(metrics.sessions_evicted, "prover_died"),
        _counter(metrics.memory_failures, "prover_died"),
    )
    assert after == (before[0] + 1, before[1] + 1)


def test_sweep_sampling_sets_rss_and_discards_dead(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    for pid in (100, 200):
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "stat").write_text(_full_stat(pid, 1))
    monkeypatch.setattr(procfs, "PROC_ROOT", str(root))
    install(monkeypatch, {100: Proc(1, "poly", rss=1000 * 1024),
                          200: Proc(1, "poly", rss=2000 * 1024)})
    a, b, gone, unknown = _session(), _session(), _session(), _session()
    _stats(a, "100")
    _stats(b, "200")
    b.acquire_lease("L")
    _stats(gone, "300")  # not in /proc: died
    sm = _manager_with([a, b, gone, unknown])
    out = sm.memory_policy.sample_sessions_rss(now=9.0)
    assert out == {"sampled": 2, "dead": 1}
    assert a.prover.rss_bytes == 1000 * 1024 and b.prover.rss_bytes == 2000 * 1024
    assert gone.session_id not in sm._lru and unknown.session_id in sm._lru
    info = sm.get_lru_info()
    assert info["sessions_rss_leased_mb"] == round(2000 / 1024, 1)
    assert info["sessions_rss_unleased_mb"] == round(1000 / 1024, 1)
    assert info["sessions_rss_mb"] == round(3000 / 1024, 1)


def test_listing_carries_expiry_and_memory_fields():
    s = _session()
    _stats(s)
    s.prover.set_rss(10 * 1024**2)
    sm = _manager_with([s])
    sm.idle_timeout, sm.max_lease_age = 100.0, 200.0
    (entry,) = sm.list_sessions()
    assert entry["rss_mb"] == 10.0 and entry["heap_mb"] == 497.0
    assert entry["lease_expires_at"] is None
    assert 0 <= entry["expires_in_s"] <= 100.0
    assert "lease_id" not in entry and "ml_pid" not in entry
