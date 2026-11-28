"""A document reset gives the session a new ML process: the memory hook must
not read the stale pid as "prover died" and discard the session (seen live in
the memory-scaling smoke, 2026-10-20)."""

from __future__ import annotations

import uuid

import pytest

from server.app.errors import ProverEnded
from server.app.memory.memory_hooks import run_with_memory_hooks
from server.app.sessions.session_class import MemoryAwareSession


class _Raw:
    def session_phase(self):
        return "Ready"

    def ml_heap(self):
        return "age_ms=0\nsize_heap=1000"

    def ml_pid(self):
        return "4242"

    def exit(self):
        return None


class _Backend:
    def __init__(self):
        self.raw = _Raw()

    def submit(self, fn):
        import concurrent.futures

        fut = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001
            fut.set_exception(e)
        return fut

    def close(self):
        return None


class _Mgr:
    gateway = None  # the pool's gateway JVM: none in this fake

    def __init__(self):
        self.discarded = []

    def discard_dead(self, sid, reason="prover_died"):
        self.discarded.append(sid)
        return True


def _session():
    return MemoryAwareSession(
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(),
        task_group="default",
    )


def test_reset_forgets_the_old_pid_and_the_hook_keeps_the_session():
    s = _session()
    s.prover.ml_pid, s.prover.ml_starttime = (
        999_999_999,
        1,
    )  # a pid that does not exist: "dead" by /proc
    mgr = _Mgr()
    with pytest.raises(ProverEnded):  # "dead" by /proc: judged (its end unreadable) and discarded
        run_with_memory_hooks(lambda: "x", s, mgr)
    assert mgr.discarded == [s.session_id]  # the stale pid rule, unchanged
    s2 = _session()
    s2.prover.ml_pid, s2.prover.ml_starttime = 999_999_999, 1
    s2._reset_bookkeeping()  # what load_document's reset path calls
    assert s2.prover.ml_pid is None and s2.prover.mem_sampled_at == 0.0
    mgr2 = _Mgr()
    result, override = run_with_memory_hooks(lambda: "ok", s2, mgr2)
    assert result == "ok" and override is None and mgr2.discarded == []
    assert s2.prover.ml_pid == 4242  # the probe after the call recorded the NEW pid
