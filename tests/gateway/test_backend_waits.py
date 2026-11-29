"""Every backend call waits as long as its JVM budget and a grace (``gateway/backend_waits.py``): the
wait table is tied to the backend protocol, each read waits for its budget and the snapshots, a job
whose wait expired before it started never runs, and the Py4J read timeout covers every configured
wait."""

from __future__ import annotations

import ast
import concurrent.futures
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Set

import py4j.protocol
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from server.app.api.v1.deps import get_heap_pool, get_session_manager
from server.app.api.v1.schemas.execution_models import (
    ChunkVerifyRequest,
    CommandRequest,
    DocumentLoadRequest,
)
from server.app.api.v1.schemas.fill_models import FillSorriesRequest
from server.app.core import budgets
from server.app.core.config import Repl, Timeouts
from server.app.errors import BackendTimeout
from server.app.gateway import backend_waits
from server.app.gateway import backend_waits as bw
from server.app.gateway.threaded_backend import ThreadedBackend
from server.app.main import app
from server.app.memory import session_memory
from server.app.sessions.session_class import MemoryAwareSession
from server.app.smallstep import import_coverage
from tests.gateway.test_backend_protocol import PROTOCOL_FILE, protocol_methods
from tests.memory.test_memory_api import LEASE, SID, _Backend, _HeapPool, _Manager, _session

# REPL-11, D12 widened: one wait rule for every backend call; jobs whose wait expired before
# they started are cancelled and never run.


def test_the_registry_names_every_call_and_marks_the_header_site() -> None:
    for name in (
        "verify_chunk",
        "step",
        "reset",
        "open_subgoals_after_step",
        "uncovered_imports",
        "session_phase",
        "exit",
        "get_proof_state",
        "memory_read",
        "sledgehammer",
        "local_facts",
        "global_facts",
        "header_imports",
    ):
        assert name in bw.WAITS, name
    assert "NO JVM BUDGET" in bw.WAITS["header_imports"]
    assert bw.jvm_budgets_s()["header_imports"] is None
    assert bw.jvm_budgets_s()["local_facts"] == Repl.LOCAL_FACTS_TIMEOUT_S
    assert bw.jvm_budgets_s()["global_facts"] == Repl.GLOBAL_FACTS_TIMEOUT_MIN * 60


def test_the_waits() -> None:
    assert bw.reset_wait_s() == Timeouts.SESSION_CREATE + Timeouts.BACKEND_GRACE_S
    assert bw.probe_wait_s() == (
        Repl.SUBGOALS_TIMEOUT_S
        + 2 * bw.SNAPSHOT_WAIT_S  # IR-33
        + Timeouts.BACKEND_GRACE_S
    )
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


# IR-32 (round 3 review; SRV-30 reopened; fix round V10): the wait table is tied to the code
# and to the backend Protocol (IR-54: every Protocol method has a row or a NOT_CALLED entry).
# Every backend method the server calls (read from the source:
# any ``….raw.<method>`` attribute) has a row of ``WAITS`` through ``ROW_OF_METHOD``; every
# mapped method is a method of the Protocol; every row has a budget. Before, five calls had no
# row and the coverage test compared the table with itself.

SERVER = Path(__file__).resolve().parents[2] / "server" / "app"


def _is_raw(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "raw"


def _called_backend_methods() -> Set[str]:
    """``….raw.<m>`` attributes, and ``<alias>.<m>`` where ``alias = ….raw`` in the same
    function (a file can also name an unrelated variable ``raw``)."""
    called: Set[str] = set()
    for path in SERVER.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and _is_raw(node.value):
                called.add(node.attr)
        for fn in (
            n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ):
            aliases = {
                t.id
                for n in ast.walk(fn)
                if isinstance(n, ast.Assign) and _is_raw(n.value)
                for t in n.targets
                if isinstance(t, ast.Name)
            }
            called |= {
                n.attr
                for n in ast.walk(fn)
                if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name)
                and n.value.id in aliases
            }
    return called


def test_every_called_backend_method_has_a_row() -> None:
    called = _called_backend_methods()
    assert called, "the scan found no backend call"
    missing = sorted(called - set(bw.ROW_OF_METHOD))
    assert not missing, f"backend calls without a WAITS row: {missing}"


def test_every_mapped_method_is_a_protocol_method_with_a_row_and_a_budget() -> None:
    protocol = set(protocol_methods(PROTOCOL_FILE.read_text(encoding="utf-8"), "ReplBackend"))
    assert not sorted(set(bw.ROW_OF_METHOD) - protocol), sorted(set(bw.ROW_OF_METHOD) - protocol)
    assert set(bw.ROW_OF_METHOD.values()) <= set(bw.WAITS)
    assert set(bw.BUDGET_OF.values()) <= set(bw.jvm_budgets_s())


def test_every_protocol_method_has_a_row_or_is_marked_not_called() -> None:
    """IR-54: the scan misses some spellings of a call, so the Protocol itself is the list:
    each method has a WAITS row or a NOT_CALLED entry with its reason, never both."""
    protocol = set(protocol_methods(PROTOCOL_FILE.read_text(encoding="utf-8"), "ReplBackend"))
    rows, not_called = set(bw.ROW_OF_METHOD), set(bw.NOT_CALLED)
    assert not rows & not_called, sorted(rows & not_called)
    assert protocol == rows | not_called, (
        sorted(protocol - rows - not_called),
        sorted((rows | not_called) - protocol),
    )
    assert not not_called & _called_backend_methods()  # marked "not called", yet called
    assert all(why.strip() for why in bw.NOT_CALLED.values())


def test_sledgehammer_and_the_fill_probe_have_budgets_of_their_own() -> None:
    budgets = bw.jvm_budgets_s()  # before: both read the request cap's report-call budget
    assert bw.BUDGET_OF["sledgehammer"] == "sledgehammer" and bw.BUDGET_OF["fill"] == "fill_probe"
    assert budgets["sledgehammer"] == 300 + 150  # Timeouts.SLEDGEHAMMER_MAX_S + its grace
    assert budgets["fill_probe"] == 60 * 4 + 120 + 45
    assert bw.derived_read_timeout_s() > max(b for b in budgets.values() if b is not None)


# IR-33 (round 3 review; fix round V9): every read's Python wait now covers the JVM's two
# fixed snapshot waits before its budget starts, and an explicit timeout can lengthen a read's
# wait but never shorten it below the budget wait (`get_proof_state`'s 30 s undercut it).

REPO = Path(__file__).resolve().parents[2]


def test_the_snapshot_wait_mirrors_the_scala_constant() -> None:
    scala = (REPO / "server/repl/src/main/scala/repl/document/document_utils.scala").read_text()
    ms = int(re.search(r"UNBUDGETED_SNAPSHOT_MS = (\d+)L", scala).group(1))  # type: ignore[union-attr]
    assert bw.SNAPSHOT_WAIT_S == ms / 1000


def test_a_read_waits_for_its_budget_and_two_snapshots() -> None:
    budget = bw.jvm_budgets_s()["subgoals"] or bw.probe_budget_s()
    assert bw.budget_wait_s("subgoals") >= budget + 2 * bw.SNAPSHOT_WAIT_S
    assert bw.probe_wait_s() >= bw.probe_budget_s() + 2 * bw.SNAPSHOT_WAIT_S


def test_an_explicit_timeout_is_a_floor() -> None:
    wait = bw.budget_wait_s("subgoals")
    assert bw.read_wait_s(None, "subgoals") == wait
    assert bw.read_wait_s(30.0, "subgoals") == max(30.0, wait)
    assert bw.read_wait_s(wait + 100, "subgoals") == wait + 100


def test_no_getter_lets_a_smaller_timeout_undercut_its_budget() -> None:
    src = (REPO / "server/app/smallstep/session.py").read_text()
    assert "timeout or budget_wait_s" not in src


# SRV-30 (round 3, U10; IR-11): the derived Py4J read timeout covers every configured wait.
# Before, `jvm_budgets_s` missed ISABELLE_TIMEOUT_COMMAND (Pydantic does not apply `le=` to a
# default), the checkpoint waits and the proof-state wait, and the invariant test checked the
# same dict it derived from.

ROOT = Path(__file__).resolve().parents[2]


def test_every_wait_has_a_budget_entry() -> None:
    budgets = bw.jvm_budgets_s()
    assert set(bw.BUDGET_OF) == set(bw.WAITS), sorted(set(bw.WAITS) ^ set(bw.BUDGET_OF))
    assert set(bw.BUDGET_OF.values()) <= set(budgets), sorted(
        set(bw.BUDGET_OF.values()) - set(budgets)
    )


# test_the_missing_waits_are_covered was tautological (round 3 review IR-32: the derived read
# timeout is the maximum of the same table plus a margin); the coverage is checked against
# the code and the Protocol in tests/test_backend_waits_protocol.py.


def test_a_command_default_above_the_cap_is_clamped_and_covered() -> None:
    code = (
        "from server.app.core.config import Timeouts\n"
        "from server.app.gateway import backend_waits as bw\n"
        "assert Timeouts.COMMAND_DEFAULT_CONFIGURED == 7200.0\n"
        "assert Timeouts.COMMAND_DEFAULT == Timeouts.REQUEST_CAP_S == 3600.0\n"
        "assert bw.jvm_budgets_s()['command_default'] + Timeouts.BACKEND_GRACE_S"
        " < bw.derived_read_timeout_s()\n"
        "bw.effective_read_timeout_s()\n"
    )
    env = {
        **os.environ,
        "ISABELLE_TIMEOUT_COMMAND": "7200",
        "ISABELLE_REQUEST_TIMEOUT_CAP": "3600",
        "PYTHONPATH": str(ROOT),
    }
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "ISABELLE_TIMEOUT_COMMAND=7200 is above" in proc.stderr + proc.stdout


# SRV-31 (round 3, U12 (a)-(c); IR-13a-c). No Isabelle: fakes only.
#
# (a) A phase read that times out is abandoned and counted; while every worker holds one (a
#     hung JVM) the death check answers "unknown" at once instead of queueing behind them.
# (b) The document route and the fill POST read their report inside the operation, not after
#     the lock is released (another request could have replaced it meanwhile).
# (c) Every read getter waits on the backend with a bound: its JVM budget plus the grace.


def test_a_phase_read_that_times_out_is_abandoned_and_the_cap_answers_at_once() -> None:
    gate = threading.Event()
    before = dict(session_memory.PHASE_READS)
    try:
        for _ in range(4):  # a hung JVM: every worker held
            assert session_memory.read_phase(lambda: gate.wait(30) and "Ready", 0.05) is None
        assert session_memory.PHASE_READS["abandoned"] == before["abandoned"] + 4
        t0 = time.monotonic()
        assert session_memory.read_phase(lambda: "Ready", 5.0) is None  # unknown, no queueing
        assert time.monotonic() - t0 < 0.5
    finally:
        gate.set()
    deadline = time.monotonic() + 5
    while session_memory.PHASE_READS["in_flight"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert session_memory.read_phase(lambda: "Ready", 5.0) == "Ready"


GETTERS = [
    ("open_subgoals", (), "subgoals"),
    ("local_facts", (), "local_facts"),
    ("global_facts", (5,), "global_facts"),
    ("in_proof", (), "subgoals"),
    ("get_source", (), "subgoals"),
    ("command_at_line", (1,), "subgoals"),
    ("goals_at_line", (1,), "subgoals"),
    ("hover_at", (1, 1), "subgoals"),
    ("definition_at", (1, 1), "subgoals"),
    ("save_state", (), "checkpoint_save"),
    ("restore_state", (1,), "checkpoint_restore"),
    ("rollback", (), "rollback"),
]


@pytest.mark.parametrize("name,args,budget", GETTERS, ids=[g[0] for g in GETTERS])
def test_every_read_getter_waits_with_a_bound(name: str, args: Any, budget: str) -> None:
    sess, seen = _session(), []  # type: ignore[var-annotated]

    def record(fn: Any, timeout: Any = None, reads: bool = False) -> Any:
        seen.append(timeout)
        return (
            "{}"
            if name in ("command_at_line", "goals_at_line", "hover_at", "definition_at")
            else []
        )

    sess._call_backend = record  # type: ignore[method-assign]  # pylint: disable=protected-access
    getattr(sess, name)(*args)
    assert seen == [backend_waits.budget_wait_s(budget)], (name, seen)


def test_current_thy_waits_with_a_bound() -> None:
    sess, seen = _session(), []  # type: ignore[var-annotated]
    sess._call_backend = lambda fn, timeout=None, reads=False: seen.append(timeout) or "T"  # type: ignore[method-assign]  # pylint: disable=protected-access
    assert sess.current_thy == "T" and seen == [backend_waits.budget_wait_s("subgoals")]


# Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), waits and snapshots:
#
# - IR-52: a lookup that met an outdated snapshot reached the client as 500 on six routes
#   (reviewer L's ``l1``); it is now 409 ``snapshot_outdated`` with ``Retry-After``.

SCALA = ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala"


def _scala_outdated_text() -> str:
    m = re.search(
        r'val OUTDATED_SNAPSHOT =\s*((?:"[^"]*"\s*\+?\s*)+)', SCALA.read_text(encoding="utf-8")
    )
    assert m, "Document_Utils.OUTDATED_SNAPSHOT not found"
    return "".join(re.findall(r'"([^"]*)"', m.group(1)))


def test_the_marker_is_scalas_text() -> None:
    assert backend_waits.OUTDATED_MARKER in _scala_outdated_text()


class _JavaError(py4j.protocol.Py4JJavaError):
    """A Py4JJavaError as Py4J raises it for a Scala `error(...)` (no gateway here)."""

    def __init__(self, msg: str) -> None:  # pylint: disable=super-init-not-called
        Exception.__init__(self, msg)
        self._msg = msg

    def __str__(self) -> str:
        return f"An error occurred while calling o1.hover_at.\n: isabelle.ERROR: {self._msg}"


ROUTES = [
    ("GET", "command_at_line?line=1", None, "command_at_line"),
    ("GET", "goals?line=1", None, "goals_at_line"),
    ("GET", "hover?line=1&col=1", None, "hover_at"),
    ("GET", "definition?line=1&col=1", None, "definition_at"),
    ("POST", "sledgehammer_at", {"line": 1, "timeout_s": 5}, "sledgehammer_at"),
    ("POST", "sledgehammer", {"timeout_s": 5}, "sledgehammer"),
]


@pytest.fixture
def client() -> Any:
    backend = _Backend()

    def outdated(*_a: Any, **_k: Any) -> Any:
        raise _JavaError(_scala_outdated_text())

    for _m, _u, _b, name in ROUTES:
        setattr(backend.raw, name, outdated)
    s = MemoryAwareSession(
        session_id=uuid.UUID(SID),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=backend,
        task_group="default",
    )
    s.entered_thy = "T"
    s.prover.mem_sampled_at = float("inf")
    app.dependency_overrides[get_session_manager] = lambda: _Manager(s)
    app.dependency_overrides[get_heap_pool] = lambda: _HeapPool()
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("method,tail,body,_name", ROUTES, ids=[r[3] for r in ROUTES])
def test_ir52_an_outdated_snapshot_is_a_retry(
    client: Any, method: str, tail: str, body: Any, _name: str
) -> None:
    r = client.request(method, f"/api/v1/sessions/{SID}/{tail}", headers=LEASE, json=body)
    assert r.status_code == 409, r.text[:300]
    assert r.json()["error"] == "snapshot_outdated" and r.headers["Retry-After"] == "1"


# REPL-23 (decision D11, with A4): a Py4J network error poisons the session (refused,
# discarded, error_kind session_poisoned, next call 404); request timeouts are capped; the
# Py4J read timeout is derived from the CONFIGURED budgets and outlasts every one of them.


def test_the_invariant_every_budget_plus_grace_is_below_the_read_timeout() -> None:
    read = bw.derived_read_timeout_s()
    for name, budget in bw.jvm_budgets_s().items():
        if budget is not None:
            assert budget + Timeouts.BACKEND_GRACE_S < read, name
    assert bw.WATCHDOG_MARGIN_S >= 600  # covers the rows with no JVM budget (header, reset)
    assert (
        read
        == Timeouts.REQUEST_CAP_S + 2 * Repl.SUBGOALS_TIMEOUT_S + Timeouts.BACKEND_GRACE_S + 600
    )


def test_the_invariant_follows_a_configured_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Timeouts, "SESSION_CREATE", 7200.0, raising=False)
    read = bw.derived_read_timeout_s()
    assert read == 7200.0 + Timeouts.BACKEND_GRACE_S + bw.WATCHDOG_MARGIN_S
    assert 7200.0 + Timeouts.BACKEND_GRACE_S < read


def test_a_low_configured_read_timeout_is_raised_with_a_warning(monkeypatch, caplog) -> None:
    monkeypatch.setattr(Repl, "PY4J_READ_TIMEOUT", 5.0, raising=False)
    with caplog.at_level(logging.WARNING):
        assert bw.effective_read_timeout_s() == bw.derived_read_timeout_s()
    assert "below the derived" in caplog.text


def test_request_timeouts_are_capped() -> None:
    over = Timeouts.REQUEST_CAP_S + 1
    for build in (
        lambda: CommandRequest(command="by simp", timeout=over),
        lambda: DocumentLoadRequest(text="theory T imports Main begin", timeout=over),
        lambda: ChunkVerifyRequest(chunk="lemma x: True by simp", timeout=over),
        lambda: FillSorriesRequest(text="theory T imports Main begin", load_timeout=over),
    ):
        with pytest.raises(ValidationError):
            build()
    CommandRequest(command="by simp", timeout=Timeouts.REQUEST_CAP_S)  # the cap itself is fine
