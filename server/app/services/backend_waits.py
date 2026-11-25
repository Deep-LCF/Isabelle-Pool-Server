"""Python waits on backend calls, derived from the call's JVM budgets (REPL-11; decision D1
R2 and D12, the narrow commit), and the one "state unknown -> discard" rule.

Every Python wait on a backend call must outlast the JVM's own budgets for that call, or
Python gives up first and reports an error for work the JVM then completes (REPL-11: a
verify_chunk kept a chunk and still answered with an error). The rule, one place:

    wait = request budget + the call's probe budgets + Timeouts.BACKEND_GRACE_S

Narrow commit: the three report calls, whose JVM work is the request budget plus at most
two post-report probes (``in_proof``, then ``open_subgoals``), each bounded by the probe
budget Python passes (``probe_budget_ms``). The widened commit (D12) adds the other calls.
"""

from __future__ import annotations

import concurrent.futures
from typing import Any, Callable, Dict, Optional

import py4j.protocol

from server.app.core.config import Repl, Timeouts
from server.app.core.logging import get_logger
from server.app.errors import (
    BackendError, BackendRunningTimeout, BackendTimeout, SessionGone, SessionPoisoned, SnapshotOutdated)
from server.app.services.threaded_backend import T, ThreadedBackend

logger = get_logger(__name__)

ERROR_KIND_PROBE_FAILED = "probe_failed"
ERROR_KIND_SESSION_POISONED = "session_poisoned"
POISONED_TEXT = (
    "the backend connection failed during a call, so this session's state is unknown; "
    "the session has been discarded, open a new one"
)
# Added to the derived Py4J read timeout while the header-import site has no JVM budget
# (D12, deferred): at least the 600 s creation watchdog (DECISIONS.md D11 note).
WATCHDOG_MARGIN_S = 600.0


def probe_budget_s() -> float:
    """The budget of one post-report probe (s): Repl.SUBGOALS_TIMEOUT_S."""
    return float(Repl.SUBGOALS_TIMEOUT_S)


def probe_budget_ms() -> int:
    """What Python passes to the report calls as ``probe_budget_ms``."""
    return int(probe_budget_s() * 1000)


def report_call_wait_s(timeout: float) -> float:
    """The wait for a report call: its budget, two probes with their snapshot waits (round 3
    review IR-57, as IR-33 for the reads), the grace."""
    return (max(0.0, timeout) + 2 * (probe_budget_s() + SNAPSHOT_WAITS_PER_READ * SNAPSHOT_WAIT_S)
            + Timeouts.BACKEND_GRACE_S)


def reset_wait_s() -> float:
    """A reset is a session start: the creation budget plus the grace."""
    return Timeouts.SESSION_CREATE + Timeouts.BACKEND_GRACE_S


#: The JVM's fixed wait for a snapshot that is not outdated, before any budget of a read starts
#: (Scala ``Document_Utils.UNBUDGETED_SNAPSHOT_MS``); a state probe can take two (the theory's
#: end, then the host), so every read's Python wait allows two (round 3 review IR-33).
SNAPSHOT_WAIT_S = 10.0
SNAPSHOT_WAITS_PER_READ = 2


def fill_check_wait_s(check_s: float) -> float:
    """The wait for one fill check (FILL2-10): its JVM budget (the replay's timeout and the
    margin, ``sledgehammer_budget.fill_check_budget_s``), the snapshot waits, the grace."""
    from server.app.services.sledgehammer_budget import fill_check_budget_s  # pylint: disable=import-outside-toplevel
    return (fill_check_budget_s(check_s) + SNAPSHOT_WAITS_PER_READ * SNAPSHOT_WAIT_S
            + Timeouts.BACKEND_GRACE_S)


def probe_wait_s() -> float:
    """One overlay probe outside a report (open_subgoals after a step)."""
    return probe_budget_s() + SNAPSHOT_WAITS_PER_READ * SNAPSHOT_WAIT_S + Timeouts.BACKEND_GRACE_S


# Every backend call, with the JVM budget its Python wait accounts for (the widened table,
# D12). "request" = the request's timeout, capped by D11 (S10). None = no JVM budget: the
# header-import site, deferred (D12), which S10's invariant test must see.
WAITS: Dict[str, str] = {
    "verify_chunk": "request + in_proof + open_subgoals (probe_budget_ms each)",
    "step_chunk_report": "request + in_proof + open_subgoals (probe_budget_ms each)",
    "sync_document": "request + in_proof + open_subgoals (probe_budget_ms each)",
    "step": "request (rolled back on expiry)",
    "probe_transient": "request (diagnostic)",
    "reset": "Timeouts.SESSION_CREATE (a session start)",
    "open_subgoals_after_step": "Repl.SUBGOALS_TIMEOUT_S",
    "uncovered_imports": "import_coverage.COVERAGE_TIMEOUT_S",
    "session_phase": "none: a field read off the worker, bounded by its own future",
    "exit": "Repl.BACKEND_EXIT_TIMEOUT (>= ISABELLE_REPL_SHUTDOWN_WAIT)",
    "get_proof_state": "Timeouts.PROOF_STATE",
    "save_state": "Timeouts.CHECKPOINT_SAVE (a checkpoint)",
    "restore_state": "Timeouts.CHECKPOINT_RESTORE (a checkpoint)",
    "command_default": "Timeouts.COMMAND_DEFAULT (a request with no timeout; clamped to the cap)",
    "mem_stats": "Repl.MEM_TIMEOUT_S + grace (no fix)",
    "sledgehammer": "sledgehammer_budget.py (timeout_s <= 300, under the request cap)",
    "fill": "sledgehammer_budget.py, session_memory.py (under the request cap)",
    "subgoals": "Repl.SUBGOALS_TIMEOUT_S (GET probe; the JVM budget bounds it)",
    "local_facts": "Repl.LOCAL_FACTS_TIMEOUT_S (GET probe; the JVM budget bounds it)",
    "global_facts": "Repl.GLOBAL_FACTS_TIMEOUT_MIN (GET probe; the JVM budget bounds it)",
    "header_imports": "NO JVM BUDGET (edit_utils.scala:158; deferred, D12)",
    "rollback": "Repl.SETTLE_TIMEOUT_S (the rollback's settle wait)",
    "strict_walk": "Repl.SUBGOALS_TIMEOUT_S (U16: strict_before / strict_after, one probe each)",
    # round 3 review IR-32: the calls that had no row
    "node_settled": "kept_runs.SETTLED_CHECK_MS (the kept-run sweep's settled check)",
    "sledgehammer_at_command": "Timeouts.SLEDGEHAMMER_MAX_S + grace (a fill step, Isar retry too)",
    "fill_probe_at_command": "sledgehammer_budget.fill_probe_wait_s at the request maxima",
    "fill_check_at_command": "sledgehammer_budget.fill_check_wait_s at the step maximum (FILL2-10)",
    "enter_thy": "none: bookkeeping and a perspective edit, no wait in the JVM",
    # round 2 fixes F2, F1
    "store_lines_since": "none: a list read in the JVM, off the worker, bounded as the phase read",
    "full_gc": "none: a protocol command sent (the GC runs in the prover); the sweep's op waits",
}

# Which budget of `jvm_budgets_s` covers each row of WAITS (SRV-30): the invariant test
# checks that every row has one, so the table and the budgets cannot drift apart.
BUDGET_OF: Dict[str, str] = {
    "verify_chunk": "report_call", "step_chunk_report": "report_call",
    "sync_document": "report_call", "step": "report_call", "probe_transient": "report_call",
    "reset": "reset_allowance", "open_subgoals_after_step": "subgoals",
    "uncovered_imports": "uncovered_imports", "session_phase": "session_phase",
    "exit": "exit", "get_proof_state": "proof_state", "save_state": "checkpoint_save",
    "restore_state": "checkpoint_restore", "command_default": "command_default",
    "mem_stats": "mem_stats", "sledgehammer": "sledgehammer", "fill": "fill_probe",
    "subgoals": "subgoals", "local_facts": "local_facts", "global_facts": "global_facts",
    "header_imports": "header_imports", "rollback": "rollback", "strict_walk": "subgoals",
    "node_settled": "node_settled", "sledgehammer_at_command": "sledgehammer",
    "fill_probe_at_command": "fill_probe", "enter_thy": "enter_thy",
    "store_lines_since": "session_phase", "full_gc": "session_phase",
    "fill_check_at_command": "fill_check",
}

# Every backend method the server calls (``….raw.<method>(``), with the row of WAITS that
# accounts for its wait (round 3 review IR-32). tests/test_backend_waits_protocol.py derives
# the called methods from the source and the Protocol's methods from the gateway file, so a
# new call without a row, or a row naming no Protocol method, fails it.
ROW_OF_METHOD: Dict[str, str] = {
    "verify_chunk": "verify_chunk", "step_chunk_report": "step_chunk_report",
    "sync_document": "sync_document", "step": "step", "probe_transient": "probe_transient",
    "reset": "reset", "open_subgoals": "subgoals", "in_proof": "subgoals",
    "get_source": "subgoals", "command_at_line": "subgoals", "goals_at_line": "subgoals",
    "hover_at": "subgoals", "definition_at": "subgoals", "current_thy_name_string": "subgoals",
    "local_facts": "local_facts", "global_facts": "global_facts",
    "session_phase": "session_phase", "mem_stats": "mem_stats", "save_state": "save_state",
    "restore_state": "restore_state", "rollback": "rollback", "uncovered_imports": "uncovered_imports",
    "sledgehammer": "sledgehammer", "sledgehammer_at": "sledgehammer",
    "sledgehammer_at_command": "sledgehammer_at_command",
    "sledgehammer_at_command_isar": "sledgehammer_at_command",
    "fill_probe_at_command": "fill_probe_at_command", "node_settled": "node_settled",
    "fill_check_at_command": "fill_check_at_command",
    "enter_thy": "enter_thy", "seal_document_load": "enter_thy",
    "strict_before": "strict_walk", "strict_after": "strict_walk",
    "fact_records": "strict_walk",  # design A, Q3: a walk of the theory on its last command
    "exit": "exit", "store_lines_since": "store_lines_since", "full_gc": "full_gc",
}

# The Protocol's methods the server never calls, each with why (round 3 review IR-54): with
# ROW_OF_METHOD they cover the Protocol, so a new method needs a row or an entry here, whatever
# spelling a call would use (the source scan above can be bypassed).
NOT_CALLED: Dict[str, str] = {
    "vectorise": "vectorised stepping, from the REPL prototype: no route",
    "scalarise": "vectorised stepping, from the REPL prototype: no route",
    "vector_step": "vectorised stepping, from the REPL prototype: no route",
    "get_proof_state": "the route reads open_subgoals (Session.get_proof_state)",
    "is_session_valid": "session health is session_phase and the dead-prover check",
    "recreate_session_if_needed": "a dead session is discarded, never recreated (B2)",
    "get_cache_stats": "the Scala session cache is off (REPL-6, D2/D4b)",
    "get_cache_status": "the Scala session cache is off (REPL-6, D2/D4b)",
}


def jvm_budgets_s() -> Dict[str, Optional[float]]:
    """The configured budgets (s) behind the rows above, read when called (an override
    counts). None = no JVM budget: the header-import site, the reset (C10) and the phase
    read, covered by the margin; the reset's Python allowance is SESSION_CREATE."""
    from server.app.services.import_coverage import COVERAGE_TIMEOUT_S  # pylint: disable=import-outside-toplevel
    from server.app.services.kept_runs import SETTLED_CHECK_MS  # pylint: disable=import-outside-toplevel
    from server.app.services.sledgehammer_budget import (  # pylint: disable=import-outside-toplevel
        fill_check_budget_s, fill_probe_wait_s, grace_s)

    return {
        "report_call": Timeouts.REQUEST_CAP_S + 2 * probe_budget_s(),
        "command_default": Timeouts.COMMAND_DEFAULT + 2 * probe_budget_s(),
        "reset": None,
        "reset_allowance": Timeouts.SESSION_CREATE,
        "subgoals": probe_budget_s(),
        "uncovered_imports": COVERAGE_TIMEOUT_S,
        "session_phase": None,
        "proof_state": Timeouts.PROOF_STATE,
        "checkpoint_save": Timeouts.CHECKPOINT_SAVE,
        "checkpoint_restore": Timeouts.CHECKPOINT_RESTORE,
        "local_facts": float(Repl.LOCAL_FACTS_TIMEOUT_S),
        "global_facts": float(Repl.GLOBAL_FACTS_TIMEOUT_MIN) * 60.0,
        "mem_stats": float(Repl.MEM_TIMEOUT_S),
        "sledgehammer": Timeouts.SLEDGEHAMMER_MAX_S + grace_s(Timeouts.SLEDGEHAMMER_MAX_S),
        "fill_probe": fill_probe_wait_s(Timeouts.FILL_TRY0_MAX_S, Timeouts.FILL_NITPICK_MAX_S),
        "fill_check": fill_check_budget_s(Timeouts.SLEDGEHAMMER_MAX_S),
        "node_settled": SETTLED_CHECK_MS / 1000.0,
        "enter_thy": None,
        "exit": Repl.BACKEND_EXIT_TIMEOUT,
        "header_imports": None,
        "rollback": float(Repl.SETTLE_TIMEOUT_S),
    }


def budget_wait_s(name: str) -> float:
    """A read call's Python wait: its JVM budget (``jvm_budgets_s``), the JVM's snapshot waits
    before that budget starts (IR-33) and the grace, so no getter waits on the backend
    without a bound (SRV-31, IR-13c) and none gives up while the JVM is still within its own."""
    budget = jvm_budgets_s()[name]
    return ((budget if budget is not None else probe_budget_s())
            + SNAPSHOT_WAITS_PER_READ * SNAPSHOT_WAIT_S + Timeouts.BACKEND_GRACE_S)


def read_wait_s(timeout: Optional[float], name: str) -> float:
    """A read's wait: an explicit ``timeout`` may lengthen it, never shorten it below the
    budget wait (IR-33: ``get_proof_state``'s 30 s undercut a larger budget)."""
    return max(timeout or 0.0, budget_wait_s(name))


def derived_read_timeout_s() -> float:
    """The Py4J read timeout D11 asks for, from the CONFIGURED budgets (review R2): the
    largest budget or allowance, plus the grace, plus the margin for the rows with no JVM
    budget. At the defaults 3600 + 2 x 20 + 10 + 600 = 4250 s."""
    largest = max(b for b in jvm_budgets_s().values() if b is not None)
    return largest + Timeouts.BACKEND_GRACE_S + WATCHDOG_MARGIN_S


def effective_read_timeout_s() -> float:
    """``ISABELLE_PY4J_READ_TIMEOUT``, raised to the derived value with a warning."""
    if Timeouts.COMMAND_DEFAULT_CONFIGURED > Timeouts.REQUEST_CAP_S:
        logger.warning("ISABELLE_TIMEOUT_COMMAND=%.0f is above ISABELLE_REQUEST_TIMEOUT_CAP=%.0f; "
                       "using %.0f (SRV-30)", Timeouts.COMMAND_DEFAULT_CONFIGURED,
                       Timeouts.REQUEST_CAP_S, Timeouts.COMMAND_DEFAULT)
    configured, derived = float(Repl.PY4J_READ_TIMEOUT), derived_read_timeout_s()
    if configured < derived:
        logger.warning("ISABELLE_PY4J_READ_TIMEOUT=%.0f is below the derived %.0f s "
                       "(REPL-23, D11); using %.0f", configured, derived, derived)
        return derived
    return configured


#: A phrase of Scala's ``Document_Utils.OUTDATED_SNAPSHOT`` (tests/test_w8_waits.py ties them).
OUTDATED_MARKER = "snapshot stayed outdated"
OUTDATED_TEXT = ("the document is still being updated, so nothing was read; retry (the answer "
                 "would have come from the previous version)")


def call_backend(backend: ThreadedBackend, session_id: Any, fn: Callable[[], T],
                 timeout: Optional[float] = None, session: Any = None) -> T:
    """Run ``fn`` on the session's worker and wait at most ``timeout`` (s). A Py4J network
    error poisons ``session`` (REPL-23): this and every later call is refused."""
    if session is not None and getattr(session, "poisoned", False):
        raise SessionPoisoned(POISONED_TEXT)
    fut: concurrent.futures.Future[T] = backend.submit(fn)
    try:
        return fut.result(timeout=timeout)
    except py4j.protocol.Py4JJavaError as e:
        if OUTDATED_MARKER in str(e):  # Scala's Document_Utils.OUTDATED_SNAPSHOT (IR-52)
            raise SnapshotOutdated(OUTDATED_TEXT) from None
        raise BackendError(f"the backend failed: {java_error_line(e)}") from None  # G25
    except py4j.protocol.Py4JNetworkError:
        if session is None:
            raise
        session.poisoned = True
        logger.error("Py4J network error on session %s: poisoned", session_id)
        raise SessionPoisoned(POISONED_TEXT) from None
    except TimeoutError:
        # A job that never started is cancelled (the worker skips it): retrying is safe.
        # One that is running goes on in the JVM: the session's state is unknown, but
        # the session is not poisoned (owner, 2026-11-15, O8).
        if fut.cancel():
            raise BackendTimeout(
                f"Backend call timed out after {timeout:.1f}s before it started; "
                "it was not run, so a retry is safe") from None
        raise BackendRunningTimeout(
            f"Backend call timed out after {timeout:.1f}s while running; it may still "
            "finish in the backend, so the session state is unknown. The session stays open "
            "and queues the next call behind this one: read GET …/source or …/state before "
            "repeating a call that changes the document (G35)") from None
    except RuntimeError as e:
        # A session looked up via get_session can be closed/evicted before the
        # operation reaches the worker; report that truthfully as a retryable 404.
        if "shutting down" in str(e) or "shut down before job executed" in str(e):
            raise SessionGone(
                f"Session {session_id} was closed while the request was in flight; nothing "
                "ran: open a new session") from None
        raise


def java_error_line(exc: BaseException | str) -> str:
    """The line of a backend error that says what went wrong: Isabelle's ``*** <msg>`` line of
    a Py4J error (its first line names a Py4J object, the rest is the Java stack), else the
    first line (round 3 review IR-51; caller-reporting audit G25)."""
    text = str(exc)
    for line in text.splitlines():
        if line.startswith("*** "):
            return line[4:].strip()
    return (text.splitlines() or [type(exc).__name__])[0].strip()


def reraise_poisoned(exc: BaseException) -> None:
    """Let a poisoned session's error through a broad ``except`` that would turn it into
    an ordinary error (SRV-28): the app-level handler, or the caller without a request,
    discards the session."""
    if isinstance(exc, SessionPoisoned):
        raise exc


def discard_if_poisoned(exc: BaseException, session: Any, session_manager: Any, why: str) -> bool:
    """For callers without a request (the fill job, the sweep): discard ``session`` when
    ``exc`` poisoned it (SRV-28). Blocking (it closes the session): run it in a thread."""
    if not isinstance(exc, SessionPoisoned) or session is None:
        return False
    discard_state_unknown(session, session_manager, why)
    return True


def discard_state_unknown(session: Any, session_manager: Any, why: str) -> None:
    """The session's state is unknown (a failed rollback; later also a Py4J error, D11):
    discard it on the prover-died path, so the next call gets 404. The response carries
    error_kind ``session_poisoned`` (owner, 2026-11-15)."""
    logger.error("session state unknown session_id=%s (%s); discarding", session.session_id, why)
    try:
        session_manager.discard_dead(session.session_id, reason=ERROR_KIND_SESSION_POISONED)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("discard of session %s failed", session.session_id)
