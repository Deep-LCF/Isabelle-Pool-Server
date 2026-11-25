"""REPL-11, D12 widened: one wait rule for every backend call; jobs whose wait expired before
they started are cancelled and never run."""

from __future__ import annotations

import concurrent.futures
import threading
import time
from types import SimpleNamespace

import pytest

from server.app.core import budgets
from server.app.core.config import Repl, Timeouts
from server.app.errors import BackendTimeout
from server.app.gateway import backend_waits as bw
from server.app.smallstep import import_coverage
from server.app.gateway.threaded_backend import ThreadedBackend


def test_the_registry_names_every_call_and_marks_the_header_site() -> None:
    for name in ("verify_chunk", "step", "reset", "open_subgoals_after_step", "uncovered_imports",
                 "session_phase", "exit", "get_proof_state", "memory_read", "sledgehammer",
                 "local_facts", "global_facts", "header_imports"):
        assert name in bw.WAITS, name
    assert "NO JVM BUDGET" in bw.WAITS["header_imports"]
    assert bw.jvm_budgets_s()["header_imports"] is None
    assert bw.jvm_budgets_s()["local_facts"] == Repl.LOCAL_FACTS_TIMEOUT_S
    assert bw.jvm_budgets_s()["global_facts"] == Repl.GLOBAL_FACTS_TIMEOUT_MIN * 60


def test_the_waits() -> None:
    assert bw.reset_wait_s() == Timeouts.SESSION_CREATE + Timeouts.BACKEND_GRACE_S
    assert bw.probe_wait_s() == (Repl.SUBGOALS_TIMEOUT_S + 2 * bw.SNAPSHOT_WAIT_S  # IR-33
                                 + Timeouts.BACKEND_GRACE_S)
    assert Repl.BACKEND_EXIT_TIMEOUT >= 120  # >= ISABELLE_REPL_SHUTDOWN_WAIT


def _blocked_backend():
    """A real ThreadedBackend whose worker is held inside a first job."""
    gate = threading.Event()
    be = ThreadedBackend(SimpleNamespace(exit=lambda: None), name="t")  # type: ignore[arg-type]
    be.submit(gate.wait)  # occupies the worker
    time.sleep(0.05)
    return be, gate


def test_a_job_that_never_started_is_cancelled_and_never_runs() -> None:
    be, gate = _blocked_backend()
    ran = []
    with pytest.raises(BackendTimeout, match="before it started.*retry is safe"):
        bw.call_backend(be, "s", lambda: ran.append(1), timeout=0.05)
    gate.set()
    time.sleep(0.2)
    assert ran == []  # the worker skipped the cancelled job
    assert bw.call_backend(be, "s", lambda: 7, timeout=2) == 7  # the session stays usable
    be.close()


def test_a_job_that_was_running_says_the_state_is_unknown() -> None:
    fut: concurrent.futures.Future = concurrent.futures.Future()
    fut.set_running_or_notify_cancel()  # started, never finishes
    backend = SimpleNamespace(submit=lambda fn: fut)
    with pytest.raises(BackendTimeout, match="while running.*state is unknown"):
        bw.call_backend(backend, "s", lambda: None, timeout=0.01)  # type: ignore[arg-type]


def test_the_import_check_fails_open_on_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    be, gate = _blocked_backend()
    monkeypatch.setattr(budgets, "COVERAGE_TIMEOUT_S", 0.01)
    monkeypatch.setattr(import_coverage.Timeouts, "BACKEND_GRACE_S", 0.01, raising=False)
    be._backend.uncovered_imports = lambda a, b: "HOL.Real"  # pylint: disable=protected-access
    session = SimpleNamespace(backend=be, theories=["Main"], session_id="s")
    assert import_coverage.uncovered_imports(session, ["HOL.Real"]) == []  # unjudged: proceed
    gate.set()
    be.close()


def test_close_skips_a_queued_job_whose_caller_gave_up() -> None:
    """A job cancelled before it started (D12) may still be queued at close(). Answering it
    raised InvalidStateError, so close() left before exit() and the prover kept running."""
    gate = threading.Event()
    exits = []
    be = ThreadedBackend(SimpleNamespace(exit=lambda: exits.append(1)), name="t")  # type: ignore[arg-type]
    be.submit(gate.wait)  # occupies the worker
    time.sleep(0.05)
    queued = be.submit(lambda: None)
    assert queued.cancel()  # the caller's wait expired before the job started
    threading.Timer(0.2, gate.set).start()
    be.close()  # must not raise
    assert exits == [1]
