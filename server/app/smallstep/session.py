from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

import py4j

from server.app.core import budgets
from server.app.core.config import Logging, RegularExp, Server, Timeouts
from server.app.core.logging import get_logger, logging_context
from server.app.errors import (
    HeaderUnreadable,
    Refused,
    Retry,
    SessionError,
    SessionLeaseError,
    SessionNotFound,
    State,
)
from server.app.gateway.backend_waits import (
    budget_wait_s,
    call_backend,
    java_error_line,
    probe_budget_ms,
    probe_wait_s,
    read_wait_s,
    report_call_wait_s,
    reraise_poisoned,
)
from server.app.gateway.repl_backend_gateway import EnvStateID, ReplResult
from server.app.gateway.threaded_backend import T, ThreadedBackend
from server.app.smallstep import clean_start, kept_runs
from server.app.smallstep.import_coverage import begun_with, header_failure
from server.app.smallstep.internal_models import (
    CheckPointInfo,
    CheckpointUnknown,
    ProofState,
    SessionExecutionError,
    SessionStatus,
    SmallStepExecuteResult,
)
from server.app.smallstep.success_checker import (
    get_error_message,
    get_output_message,
    is_syntax_successful,
    result_messages,
    step_flags,
)
from server.app.smallstep.theory_chunks import preview_text
from server.app.smallstep.theory_parsing import build_theory_header, read_header
from server.app.strict import strict_steps
from server.app.strict.diagnostic_guard import is_query_operation

logger = get_logger(__name__)


class _Isabelle_Session:
    def __init__(
        self,
        session_id: uuid.UUID,
        session_theories: List[str],
        session_field: str,
        backend,
        loaded_theories: Optional[List[str]] = None,
        dependency_key: Optional[str] = None,
        wrapper_theory: Optional[str] = None,
        task_group: Optional[str] = None,
    ):
        self.session_id = session_id
        self.theories = list(session_theories)
        self.loaded_theories = list(loaded_theories or session_theories)
        self.dependency_key = dependency_key
        self.wrapper_theory = wrapper_theory
        self.field = session_field
        self.created_at = time.time()
        self.last_activity = time.time()
        self.status = SessionStatus.ACTIVE
        self.poisoned = False  # a Py4J network error: refused and discarded
        self.background_since: Optional[float] = None  # a kept sync run
        self.fresh_reason: Optional[str] = None  # why the next load starts fresh
        self.backend: ThreadedBackend = backend

        self.command_history: List[Dict[str, Any]] = []
        self.checkpoints: Dict[int, float] = {}
        self.verified_theories: List[str] = []
        # Report of the most recent verify_chunk call (None until the first
        # one). Cleared by load_document; NOT by rollback/restore.
        self.last_chunk_report: Optional[Dict[str, Any]] = None
        # Full text of the most recent successful load_document (either path).
        # Gates the INCREMENTAL sync fast path: a load can diff against the
        # live node only if a previous full-file load established the base.
        self._loaded_text: Optional[str] = None
        # Free-form observability label (e.g. the file path a file-synced
        # client is mirroring). Set at creation; no pooling behavior change.
        self.label: Optional[str] = None
        # Task group (heap-pool tenancy): sessions may only use heaps
        # of their own group. Echoed in session info/listings.
        self.task_group: Optional[str] = task_group

        self._closed = False
        self.entered_thy = ""
        # A call that may change the document reached the backend since its prover started
        # (the creation or the last reset; backend_waits.call_backend): a load then resets.
        self.backend_used = False
        self._active_requests = 0
        self._active_requests_lock = threading.Lock()
        # an operation waits for a sledgehammer slot (session_ops.start_op; mid_operation)
        self.waiting_for_slot = False
        # a fill job runs on the session until its task ends (session_ops.mark_fill_job)
        self.fill_job_active = False
        self.fill_job_task: Optional["asyncio.Task[Any]"] = None

        # Exclusive-lease support: when a session is leased, only the
        # holder (identified by lease_id) may use it. The pool's lookup
        # (_find_and_lease_session_locked) skips leased sessions, so no two
        # workers can collide.
        self._leased = False
        self._lease_id: Optional[str] = None
        self._lease_lock = threading.Lock()
        with logging_context(session_id=self.session_id, field=self.field):
            logger.info(
                "session object initialized dependency_key=%s loaded_theories=%s",
                (self.dependency_key or "")[:12],
                self.loaded_theories,
            )

    def _call_backend(
        self, fn: Callable[[], T], timeout: Optional[float] = None, *, reads: bool = False
    ) -> T:
        """``reads``: the call only reads the document (backend_waits.call_backend)."""
        return call_backend(self.backend, self.session_id, fn, timeout, session=self, reads=reads)

    def backend_call(self, fn: Callable[[], T], timeout: Optional[float] = None) -> T:
        """One backend call as a request on this session: its activity time, its request count
        (``in_use``) while it runs, and the worker's bounded wait (``_call_backend``)."""
        self.update_activity()
        self._acquire_request()
        try:
            return self._call_backend(fn, timeout=timeout)
        finally:
            self._release_request()

    def update_activity(self) -> None:
        self.last_activity = time.time()

    def is_idle(self, timeout: float = Timeouts.IDLE_DEFAULT, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        return (now - self.last_activity) > timeout

    @property
    def in_use(self) -> bool:
        with self._active_requests_lock:
            return self._active_requests > 0

    @property
    def active_request_count(self) -> int:
        with self._active_requests_lock:
            return self._active_requests

    def _acquire_request(self) -> None:
        with self._active_requests_lock:
            self._active_requests += 1

    def _release_request(self) -> None:
        with self._active_requests_lock:
            self._active_requests = max(0, self._active_requests - 1)

    def in_use_changed(self) -> None:
        """An operation started or ended on the session (``session_ops``). The pool's session
        class ranks its prover for the OOM killer here (``MemoryAwareSession``)."""

    @property
    def leased(self) -> bool:
        with self._lease_lock:
            return self._leased

    @property
    def lease_id(self) -> Optional[str]:
        with self._lease_lock:
            return self._lease_id

    def try_acquire_lease(self, lease_id: str) -> bool:
        with self._lease_lock:
            if self._leased:
                return False
            self._leased = True
            self._lease_id = lease_id
        self.update_activity()
        return True

    def acquire_lease(self, lease_id: str) -> None:
        if not self.try_acquire_lease(lease_id):
            raise SessionLeaseError(
                f"Session {self.session_id} is already leased"  # never the holder's id
            )

    def require_lease(self, lease_id: Optional[str]) -> None:
        with self._lease_lock:
            if not self._leased or not self._lease_id:
                raise SessionLeaseError(
                    f"Session {self.session_id} is not leased (released, or its lease ended): "
                    "acquire a session",
                    retry=Retry.NEW_SESSION,
                )
            if not lease_id:
                raise SessionLeaseError(
                    "Missing lease token for leased session", retry=Retry.CHANGE_INPUT
                )
            if self._lease_id != lease_id:
                raise SessionLeaseError(f"Invalid lease token for session {self.session_id}")

    def release_lease(self) -> None:
        with self._lease_lock:
            self._leased = False
            self._lease_id = None
        self.update_activity()

    def step(
        self, command: str, timeout: Optional[float] = None, *, rollback_failed: bool = False
    ) -> ReplResult:
        """``rollback_failed``: the backend discards a failed step: the step route and the
        header step only, since a document keeps Isabelle's errors."""
        if not isinstance(command, str) or command.strip() == "":
            raise SessionError(error="empty command (nothing to run)", execution_time=0.0)
        logger.debug(
            "backend step submitted preview=%s",
            preview_text(command, Logging.COMMAND_PREVIEW_CHARS),
        )
        budget_s = (
            timeout if timeout is not None else Timeouts.COMMAND_DEFAULT
        )  # JVM-enforced; rolls back on expiry
        return self._call_backend(
            lambda: self.backend.raw.step(command, int(budget_s * 1000), rollback_failed),
            timeout=budget_s + Timeouts.BACKEND_GRACE_S,
        )

    def open_subgoals(self, timeout: Optional[float] = None) -> List[str]:
        subgoals = self._call_backend(
            lambda: list(self.backend.raw.open_subgoals()),
            timeout=read_wait_s(timeout, "subgoals"),
            reads=True,
        )
        return [s.strip() for s in subgoals]

    def local_facts(self, timeout: Optional[float] = None) -> List[str]:
        """Read-only probe: facts in the current local proof context (transient,
        leaves the document and rollback chain untouched)."""
        facts = self._call_backend(
            lambda: list(self.backend.raw.local_facts()),
            timeout=read_wait_s(timeout, "local_facts"),
            reads=True,
        )
        return [str(f) for f in facts]

    def global_facts(self, limit: int = 100, timeout: Optional[float] = None) -> List[str]:
        """Read-only probe: theory-level facts, sorted by name, capped at ``limit``
        (transient, leaves the document and rollback chain untouched)."""
        facts = self._call_backend(
            lambda: list(self.backend.raw.global_facts(limit)),
            timeout=read_wait_s(timeout, "global_facts"),
            reads=True,
        )
        return [str(f) for f in facts]

    def in_proof(self, timeout: Optional[float] = None) -> bool:
        """True while the toplevel is inside a proof block — including after a
        successful terminal `show` with `qed` still pending. This is the "proof
        not registered yet" signal; bare subgoal counting misses the
        discharged-but-unclosed state (batch builds reject it with
        "Goal present in this block")."""
        return bool(
            self._call_backend(
                lambda: self.backend.raw.in_proof(),
                timeout=read_wait_s(timeout, "subgoals"),
                reads=True,
            )
        )

    def proof_finished(self, timeout: Optional[float] = None) -> bool:
        return not self.in_proof(timeout=timeout)

    def get_source(self, timeout: Optional[float] = None) -> ReplResult:
        return self._call_backend(
            lambda: self.backend.raw.get_source(),
            timeout=read_wait_s(timeout, "subgoals"),
            reads=True,
        )

    def command_at_line(self, line: int, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Read-only jEdit-style query: the command containing the 1-based `line` of the
        current node (snapshot-based; no edits, no ML probes). Passes the backend's
        JSON through as a dict, tolerating junk."""
        result = self._call_backend(
            lambda: self.backend.raw.command_at_line(line),
            timeout=read_wait_s(timeout, "subgoals"),
            reads=True,
        )
        try:
            return (
                json.loads(result) if result else {"found": False, "error": "empty backend reply"}
            )
        except (ValueError, TypeError):
            return {"found": False, "error": "unparseable backend reply"}

    def goals_at_line(self, line: int, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Read-only jEdit-style query: rendered goal state before/after the command
        containing the 1-based `line` (snapshot-based; no edits, no ML probes).
        Goal lists are empty unless show_states is on. Passes the backend's JSON
        through as a dict, tolerating junk."""
        result = self._call_backend(
            lambda: self.backend.raw.goals_at_line(line),
            timeout=read_wait_s(timeout, "subgoals"),
            reads=True,
        )
        try:
            return (
                json.loads(result) if result else {"found": False, "error": "empty backend reply"}
            )
        except (ValueError, TypeError):
            return {"found": False, "error": "unparseable backend reply"}

    def hover_at(self, line: int, col: int, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Hover info at a 1-based line/col (snapshot + Rendering; no evaluation).
        Passes the backend's JSON through as a dict, tolerating junk."""
        result = self._call_backend(
            lambda: self.backend.raw.hover_at(line, col),
            timeout=read_wait_s(timeout, "subgoals"),
            reads=True,
        )
        try:
            return (
                json.loads(result) if result else {"found": False, "error": "empty backend reply"}
            )
        except (ValueError, TypeError):
            return {"found": False, "error": "unparseable backend reply"}

    def definition_at(self, line: int, col: int, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Go-to-definition at a 1-based line/col (snapshot markup; no evaluation).
        Passes the backend's JSON through as a dict, tolerating junk."""
        result = self._call_backend(
            lambda: self.backend.raw.definition_at(line, col),
            timeout=read_wait_s(timeout, "subgoals"),
            reads=True,
        )
        try:
            return (
                json.loads(result) if result else {"found": False, "error": "empty backend reply"}
            )
        except (ValueError, TypeError):
            return {"found": False, "error": "unparseable backend reply"}

    def sledgehammer_at(
        self,
        line: int,
        subgoal: int = 1,
        timeout_s: int = 30,
        http_timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Sledgehammer on the open goal at a 1-based line (overlay print op; no
        text edits). Returns the backend's JSON as a dict: {found, results} or
        {found: False, error}. Same busy/activity accounting as sledgehammer."""
        self.update_activity()
        self._acquire_request()
        try:
            logger.info(
                "running sledgehammer_at line=%s subgoal=%s timeout_s=%s",
                line,
                subgoal,
                timeout_s,
            )
            effective_http_timeout = http_timeout or budgets.http_wait_at_s(timeout_s)
            result = self._call_backend(
                lambda: self.backend.raw.sledgehammer_at(line, subgoal, timeout_s),
                timeout=effective_http_timeout,
                reads=True,
            )
            try:
                return (
                    json.loads(result)
                    if result
                    else {"found": False, "error": "empty backend reply"}
                )
            except (ValueError, TypeError):
                return {"found": False, "error": "unparseable backend reply"}
        finally:
            self._release_request()

    @property
    def current_thy(self) -> str:
        return self._call_backend(
            lambda: self.backend.raw.current_thy_name_string(),
            timeout=budget_wait_s("subgoals"),
            reads=True,
        )

    def save_state(self, timeout: Optional[float] = None) -> EnvStateID:
        return self._call_backend(
            lambda: self.backend.raw.save_state(), timeout=read_wait_s(timeout, "checkpoint_save")
        )

    def restore_state(self, state_id: int, timeout: Optional[float] = None) -> bool:
        return bool(
            self._call_backend(
                lambda: self.backend.raw.restore_state(state_id),
                timeout=read_wait_s(timeout, "checkpoint_restore"),
            )
        )

    def rollback(self, timeout: Optional[float] = None) -> ReplResult:
        logger.info("rolling back backend state")
        return self._call_backend(
            lambda: self.backend.raw.rollback(), timeout=read_wait_s(timeout, "rollback")
        )

    def sledgehammer(
        self,
        timeout_s: int = 30,
        http_timeout: Optional[float] = None,
    ) -> list:
        """Call Isabelle's sledgehammer via the dedicated ML channel.

        Returns a list of proof method strings (e.g. ['by (metis foo)',
        'by (simp add: bar)']).  Returns an empty list if no proof is found
        within timeout_s or if the session is not in a proof state.
        """
        # Busy/activity accounting: without this, in_use stays False during a
        # long sledgehammer, so release_session succeeds mid-run and the
        # session becomes eligible for idle/memory eviction with a job in
        # flight.
        self.update_activity()
        self._acquire_request()
        try:
            logger.info("running sledgehammer timeout_s=%s", timeout_s)
            effective_http_timeout = http_timeout or budgets.http_wait_tip_s(timeout_s)
            raw: "py4j.java_collections.JavaList[str]" = self._call_backend(
                lambda: self.backend.raw.sledgehammer(timeout_s),
                timeout=effective_http_timeout,
                reads=True,
            )
            return list(raw) if raw is not None else []
        finally:
            self._release_request()

    _build_theory_header = staticmethod(build_theory_header)  # theory_parsing.py

    def enter_thy(
        self, thy_name: str, timeout: Optional[float] = None, imports: Optional[List[str]] = None
    ) -> ReplResult:
        """Enter a theory node; with ``imports``, also begin it with a server-built header (rolled
        back if refused). A node that already holds text is refused first."""
        logger.info("entering theory theory_name=%s imports=%s", thy_name, imports)
        result = self._call_backend(
            lambda: self.backend.raw.enter_thy(thy_name), timeout=read_wait_s(timeout, "enter_thy")
        )
        if self._result_error(result):  # the backend refused the name: nothing was entered
            raise Refused(
                422,
                "invalid_theory_name",
                f"{self._result_error(result)}: a theory name is "
                "one Isabelle name (letters, digits, _ and '); nothing was entered",
                State.UNCHANGED,
                Retry.CHANGE_INPUT,
            )
        self.entered_thy = thy_name
        if imports:
            header = self._build_theory_header(thy_name, imports)
            if begun_with(self, thy_name, header, timeout):  # this very header: nothing to do
                return result
            hdr = self.step(header, timeout=timeout, rollback_failed=True)  # server text
            if not is_syntax_successful(hdr):
                raise header_failure(self._result_error(hdr), hdr)  # with its timed_out
        return result

    def _clear_records(self) -> None:
        """Clear the session's records of its document: what a reset leaves of them."""
        self.command_history.clear()
        self.checkpoints.clear()
        self.verified_theories.clear()
        self.entered_thy = ""
        self.last_chunk_report = None
        self._loaded_text = None

    def _reset_bookkeeping(self) -> None:
        """Clear all per-session Python-side bookkeeping after a backend reset; the reset also
        settles a new lease's owed reset (``clean_start.settled``), and its new prover is
        pristine (``backend_used``)."""
        self._clear_records()
        self.backend_used = False
        clean_start.settled(self)

    def _load_resets(self) -> bool:
        """Whether a whole-document load resets the backend first. It does not while the
        backend is pristine: no call that may change the document reached it since its prover
        started (the session's creation or the last reset), so it is the state a reset would
        give, the same initial theories, field and session directories (Scala
        ``Backend_Lifecycle.reset``), and the session's records are empty. Except when a new
        lease's clean start is owed (``clean_start``, its reset stays), or with the Scala session
        cache on (its reset hands back a cached prover, not a new one)."""
        return self.backend_used or clean_start.owed(self) or Server.ENABLE_CACHE

    @staticmethod
    def _ends_with_theory_end(text: str) -> bool:
        """True when the document's last non-empty line is theory `end`: the state queries
        are then skipped — a successful `end` means no proof is open (backend agrees)."""
        lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
        return bool(lines) and lines[-1] == "end"

    def _store_and_interpret_report(
        self, report_json: str, execution_time: float, start_time: float
    ) -> Tuple[Dict[str, Any], bool, Optional[str]]:
        """Parse a backend chunk-status report JSON (verify_chunk /
        step_chunk_report / sync_document share the shape), store it in
        ``last_chunk_report``, and derive (report, success, error_message)."""
        try:
            report = json.loads(report_json) if report_json else {}
        except (ValueError, TypeError):
            report = {"timed_out": False, "commands": [], "error": "unparseable backend report"}
        self.last_chunk_report = {
            "report": report,
            "execution_time": execution_time,
            "timestamp": start_time,
        }
        commands = report.get("commands", []) or []
        success = bool(report.get("success", False))
        error_message = report.get("error")
        if not error_message and not success:
            if report.get("timed_out"):
                stuck = next(
                    (c.get("line") for c in commands if c.get("status") == "running"), None
                )
                error_message = (
                    f"timed out (still running at line {stuck})" if stuck else "timed out"
                )
            else:
                for c in commands:
                    msg = next(
                        (
                            m.get("text")
                            for m in (c.get("messages") or [])
                            if m.get("sev") == "error"
                        ),
                        None,
                    )
                    if msg:
                        error_message = f"line {c.get('line')}: {msg}"
                        break
        return report, success, error_message

    def _step_with_report(self, text: str, timeout: float) -> Tuple[bool, Optional[str], str]:
        """Issue ``text`` as one edit and return (success, error, output) together
        with a per-command status report, WITHOUT rolling back ordinary failures
        (backend ``step_chunk_report``; the dual of verify_chunk's transactional
        semantics). The report is stored in ``last_chunk_report``. On budget
        timeout the backend discards the edit to cancel runaway commands."""
        budget_ms = int(max(0.0, timeout) * 1000)
        probe_state = not self._ends_with_theory_end(text)
        start_time = time.time()
        # The JVM bounds the work (budget + two probes); the wait outlasts it (backend_waits).
        report_json = self._call_backend(
            lambda: self.backend.raw.step_chunk_report(
                text, budget_ms, probe_state, probe_budget_ms()
            ),
            timeout=report_call_wait_s(timeout),
        )
        execution_time = time.time() - start_time
        _, success, error_message = self._store_and_interpret_report(
            report_json, execution_time, start_time
        )
        return success, error_message, ""

    def _sync_document(
        self, text: str, timeout: float
    ) -> Optional[Tuple[bool, Optional[str], str]]:
        """INCREMENTAL fast path of ``load_document``: the backend
        diffs ``text`` against the live node and submits ONE PIDE replace edit,
        so PIDE re-processes only from the first changed command onward
        (backend ``sync_document``).

        Returns (success, error, output) like ``_step_with_report``, or None
        when the backend's report carries the ``fallback`` marker
        (no begun theory / header changed) — the caller then uses the reset
        path. On success this updates ``last_chunk_report`` and
        ``_loaded_text``, and INVALIDATES all checkpoints: pre-replace
        checkpoints reconstruct text from the insert-only chain and are
        unsound after a replace edit. On budget timeout the backend does NOT
        discard the replace (no single insert to discard) — the partial state
        stays for inspection (LSP-style)."""
        budget_ms = int(max(0.0, timeout) * 1000)
        probe_state = not self._ends_with_theory_end(text)
        start_time = time.time()
        # The JVM bounds the work (budget + two probes); the wait outlasts it (backend_waits).
        report_json = self._call_backend(
            lambda: self.backend.raw.sync_document(text, budget_ms, probe_state, probe_budget_ms()),
            timeout=report_call_wait_s(timeout),
        )
        execution_time = time.time() - start_time
        try:
            report = json.loads(report_json) if report_json else {}
        except (ValueError, TypeError):
            report = {"timed_out": False, "commands": [], "error": "unparseable backend report"}
        if report.get("fallback"):
            logger.info(
                "document sync declined by backend, falling back to reset reason=%s",
                report.get("fallback"),
            )
            return None
        _, success, error_message = self._store_and_interpret_report(
            report_json, execution_time, start_time
        )
        self._loaded_text = text
        if self.checkpoints:
            logger.info(
                "document sync invalidating %s checkpoint(s) (unsound after a replace edit)",
                len(self.checkpoints),
            )
            self.checkpoints.clear()
        return success, error_message, ""

    def _sync_candidate(self, name: str, imports: Optional[List[str]], report: bool) -> bool:
        """True when ``load_document`` may attempt the incremental sync path:
        report mode on a full-file load (imports mode builds the header
        server-side and keeps the reset path), a previous full-file load left
        a base text, and the entered theory name is the load's ``name``."""
        if not report or imports is not None:
            return False
        if self._loaded_text is None or not self.entered_thy:
            return False
        return name == self.entered_thy

    def _document_theory_name(
        self, text: str, thy_name: Optional[str], imports: Optional[List[str]]
    ) -> Optional[str]:
        """The theory name of a document load: ``thy_name``, else (full-file mode) the
        header's name as Isabelle reads it (the gateway's stateless header read, through this
        session's backend). A header Isabelle cannot read raises ``HeaderUnreadable`` (422,
        nothing ran) with Isabelle's error."""
        if thy_name or imports:
            return thy_name or None
        answer = self._call_backend(
            lambda: self.backend.raw.read_theory_header(text),
            timeout=read_wait_s(None, "enter_thy"),
            reads=True,
        )
        try:
            return read_header(answer).name
        except HeaderUnreadable as exc:
            raise HeaderUnreadable(
                f"load_document: {exc}; nothing ran: send a text with a "
                "'theory ... imports ... begin' header, or pass thy_name"
            ) from None

    def load_document(
        self,
        text: str,
        thy_name: Optional[str] = None,
        imports: Optional[List[str]] = None,
        timeout: Optional[float] = Timeouts.COMMAND_DEFAULT,
        report: bool = False,
    ) -> SmallStepExecuteResult:
        """Replace the session's whole document with ``text`` (the file-sync primitive).

        Two paths. The RESET path (always used for a first load, for
        ``imports`` mode, and whenever the incremental path declines): resets
        the backend (the document model is append-only, so wholesale
        replacement = fresh Repl_Session), clears all bookkeeping, then
        re-enters the theory and issues ``text`` as a single edit. A backend that
        is pristine is not reset (``_load_resets``): it already is a fresh one. The
        INCREMENTAL path (``report=True`` full-file re-loads of the
        same theory): the backend diffs ``text`` against the live node and
        submits ONE PIDE replace edit, so PIDE re-processes only from the
        first changed command onward (``_sync_candidate`` /
        ``_sync_document``); a ``fallback`` marker in the backend's reply
        (header changed / no begun theory) drops back to the reset path.

        Two modes, mirroring ``enter_thy``: if ``imports`` is given the server
        builds the ``theory ... begin`` header and ``text`` is the body after
        ``begin``; otherwise ``text`` must be a full .thy source including its
        own header (the file-sync case), and ``thy_name`` defaults to the
        header's name.

        With ``report=True`` the text is issued via the backend's
        ``step_chunk_report`` (reset path) or ``sync_document`` (incremental
        path): a per-command status report (same shape as verify_chunk's) is
        produced and stored in ``last_chunk_report``, WITHOUT rolling back
        ordinary failures (LSP-style: broken state stays for inspection). On
        budget timeout the reset path still discards the edit to cancel
        runaway commands; the incremental path keeps the replace (no single
        insert to discard) and reports timed_out.
        """
        if timeout is None:  # a null budget means the default, before any backend call
            timeout = Timeouts.COMMAND_DEFAULT
        self.update_activity()
        self._acquire_request()
        start_time = time.time()
        try:
            with logging_context(session_id=self.session_id, field=self.field):
                logger.info(
                    "load_document started thy_name=%s imports=%s report=%s preview=%s",
                    thy_name,
                    imports,
                    report,
                    preview_text(text, Logging.COMMAND_PREVIEW_CHARS),
                )
                sync_used, flags = False, {}  # flags: the reset path's step (report=false)
                # The name first, before the reset (its read changes nothing): a nameless
                # text must not reset the session and only then fail, emptying it.
                name = self._document_theory_name(text, thy_name, imports)
                if not name:
                    raise SessionError(
                        error="load_document: could not determine theory name — pass thy_name, "
                        "or include a 'theory ... imports ... begin' header in text",
                        execution_time=time.time() - start_time,
                    )
                try:
                    if self._sync_candidate(name, imports, report):
                        sync_result = self._sync_document(text, timeout)
                        if sync_result is not None:
                            success, error_message, output = sync_result
                            sync_used = True
                            execution_time = time.time() - start_time
                    if not sync_used:
                        if self._load_resets():
                            strict_steps.reset_document(self, "the load's reset", unrun_safe=True)
                        else:  # the same prover: its memory facts stay
                            logger.info("load_document: the backend is pristine, so no reset")
                            self._clear_records()
                        self.enter_thy(name, timeout=timeout, imports=imports)
                        if report:
                            success, error_message, output = self._step_with_report(text, timeout)
                        else:
                            result = self.step(text, timeout=timeout)
                            success, flags = is_syntax_successful(result), step_flags(result)
                            error_message = self._result_error(result)
                            output = self._result_output(result)
                        execution_time = time.time() - start_time
                        self._loaded_text = text
                        self._call_backend(
                            lambda: self.backend.raw.seal_document_load(),
                            timeout=read_wait_s(timeout, "enter_thy"),
                        )
                except SessionError:  # typed, or the header's own: the route answers it
                    raise
                except Exception as e:
                    execution_time = time.time() - start_time
                    msg = f"{type(e).__name__}"
                    if str(e):
                        msg += f": {str(e)}"
                    logger.exception("load_document backend call failed: %s", msg)
                    raise SessionError(error=msg, execution_time=execution_time) from None

                kept_runs.note_load(
                    self, sync_used, (self.last_chunk_report or {}).get("report") or {}
                )
                if self.fresh_reason:  # the sweep stopped a kept run: say why this load is fresh
                    output, self.fresh_reason = (
                        f"{self.fresh_reason}; this load starts fresh\n{output}".strip(),
                        None,
                    )
                self.command_history.append(
                    {
                        "type": "document_sync" if sync_used else "document_load",
                        "command": preview_text(text, Logging.COMMAND_PREVIEW_CHARS),
                        "timestamp": start_time,
                        "success": success,
                        "subgoal_error": None,
                        "subgoals_count": 0,
                    }
                )
                logger.info(
                    "load_document finished theory=%s sync=%s success=%s execution_time=%s",
                    self.entered_thy,
                    sync_used,
                    success,
                    round(execution_time, 3),
                )
                return SmallStepExecuteResult(
                    success=success,
                    output=output,
                    error=error_message if not success else None,
                    subgoal_error=None,
                    subgoals=[],
                    execution_time=execution_time,
                    **flags,
                )
        finally:
            self._release_request()

    def _result_error(self, result: Optional[ReplResult]) -> Optional[str]:
        return get_error_message(result)

    def _result_output(self, result: Optional[ReplResult]) -> str:
        if result is None:
            return ""
        if hasattr(result, "total_output"):
            try:
                value = result.total_output()
                return value if isinstance(value, str) else str(value)
            except Exception:
                return str(result)
        return str(result)

    def execute_command(
        self, command: str, timeout: float = Timeouts.COMMAND_DEFAULT
    ) -> SmallStepExecuteResult:
        self.update_activity()
        self._acquire_request()
        start_time = time.time()

        try:
            with logging_context(session_id=self.session_id, field=self.field):
                logger.info(
                    "small-step command started timeout=%s preview=%s",
                    timeout,
                    preview_text(command, Logging.COMMAND_PREVIEW_CHARS),
                )
                try:
                    result = self.step(
                        command, timeout=timeout, rollback_failed=not Server.ALLOW_ML_COMMANDS
                    )
                    execution_time = time.time() - start_time
                except SessionError:
                    raise  # already typed (e.g. SessionNotFound) — keep its HTTP mapping
                except Exception as e:
                    execution_time = time.time() - start_time
                    msg = f"{type(e).__name__}"
                    if str(e):
                        msg += f": {str(e)}"
                    logger.exception("small-step backend call failed: %s", msg)
                    raise SessionError(error=msg, execution_time=execution_time) from None

                try:
                    success = is_syntax_successful(result)
                    error_message = self._result_error(result)
                    subgoal_error: Optional[str] = None
                    if (
                        command == "end"
                        or command == "end\n"
                        or RegularExp.THEORY_HEADER_RE.search(command)
                    ):
                        subgoals = []
                    else:
                        try:
                            subgoals = self.open_subgoals(timeout=probe_wait_s())
                        except Exception as exc:
                            reraise_poisoned(exc)  # state unknown: discarded, not an error
                            subgoals = []
                            subgoal_error = f"{exc.__class__.__name__}: {exc}"
                            logger.warning(
                                "open_subgoals failed after command execution; "
                                "command_success=%s error=%s",
                                success,
                                subgoal_error,
                            )

                    self.command_history.append(
                        {
                            "type": "small_step",
                            "command": command,
                            "timestamp": start_time,
                            "success": success,
                            "subgoal_error": subgoal_error,
                            "subgoals_count": len(subgoals),
                        }
                    )

                    logger.info(
                        "small-step command finished success=%s subgoals=%s subgoal_error=%s "
                        "execution_time=%s",
                        success,
                        len(subgoals),
                        bool(subgoal_error),
                        round(execution_time, 3),
                    )
                    return SmallStepExecuteResult(
                        success=success,
                        output=self._result_output(result),
                        error=error_message if not success else None,
                        subgoal_error=subgoal_error,
                        subgoals=subgoals,
                        execution_time=execution_time,
                        messages=result_messages(result),
                        **step_flags(result),  # what the step left
                    )

                except SessionNotFound:  # SessionPoisoned from the subgoal read: discarded
                    raise
                except Exception as e:
                    execution_time = time.time() - start_time
                    logger.exception("small-step result processing failed")
                    raise SessionError(error=str(e), execution_time=execution_time)
        finally:
            self._release_request()

    def run_diagnostic(
        self, command: str, timeout: float = Timeouts.COMMAND_DEFAULT
    ) -> SmallStepExecuteResult:
        """Run a single READ-ONLY diagnostic command (thm, term, find_theorems, print_*, ...),
        waiting at most `timeout`: `find_theorems` and `find_consts` as Isabelle's query
        operations of the same name (an overlay, no edit; ``diagnostic_guard.QUERY_OPERATIONS``),
        every other one TRANSIENTLY: the backend inserts it, reads its output, then discards the
        edit — script and rollback chain untouched. No subgoals, no command_history entry (a
        query, not a proof step). The router MUST have validated the command against
        strict.diagnostic_guard first."""
        self.update_activity()
        self._acquire_request()
        start_time = time.time()
        try:
            with logging_context(session_id=self.session_id, field=self.field):
                logger.info(
                    "diagnostic started timeout=%s preview=%s",
                    timeout,
                    preview_text(command, Logging.COMMAND_PREVIEW_CHARS),
                )
                try:
                    query = is_query_operation(command)
                    result = self._call_backend(  # the backend is read on its worker
                        lambda: (
                            self.backend.raw.find_query
                            if query
                            else self.backend.raw.probe_transient
                        )(command, int(timeout * 1000)),
                        timeout=timeout + Timeouts.BACKEND_GRACE_S,
                        reads=query,
                    )  # a find query is an overlay; any other one inserts
                    execution_time = time.time() - start_time
                except SessionError:
                    raise  # already typed (e.g. SessionNotFound) — keep its HTTP mapping
                except Exception as e:
                    execution_time = time.time() - start_time
                    msg = f"{type(e).__name__}"
                    if str(e):
                        msg += f": {str(e)}"
                    logger.exception("diagnostic backend call failed: %s", msg)
                    raise SessionError(error=msg, execution_time=execution_time) from None

                output = get_output_message(result)
                error_message = get_error_message(result)
                success = is_syntax_successful(result)
                logger.info(
                    "diagnostic finished success=%s has_output=%s execution_time=%s",
                    success,
                    bool(output),
                    round(execution_time, 3),
                )
                return SmallStepExecuteResult(
                    success=success,
                    output=output,
                    error=error_message if not success else None,
                    subgoal_error=None,
                    timed_out=step_flags(result)["timed_out"],
                    subgoals=[],
                    execution_time=execution_time,
                )
        finally:
            self._release_request()

    def verify_chunk(self, chunk: str, timeout: float = Timeouts.COMMAND_DEFAULT) -> Dict[str, Any]:
        """Verify a whole proof chunk in one shot under a SINGLE wall budget.

        The chunk is inserted as one PIDE edit and checked with per-session parallelism on;
        the backend returns a per-command status report (ok/failed/running/unprocessed) in
        source order. The wall budget is enforced inside the backend, so on expiry we get a
        PARTIAL report (naming the still-`running` line) rather than a timeout exception —
        only one timeout is ever surfaced. Returns {"report": <parsed>, "execution_time": s}.
        """
        self.update_activity()
        self._acquire_request()
        start_time = time.time()
        budget_ms = int(max(0.0, timeout) * 1000)
        try:
            with logging_context(session_id=self.session_id, field=self.field):
                logger.info(
                    "verify_chunk started budget_ms=%s preview=%s",
                    budget_ms,
                    preview_text(chunk, Logging.COMMAND_PREVIEW_CHARS),
                )
                try:
                    # The JVM bounds the work (budget + two probes); the wait outlasts it.
                    report_json = self._call_backend(
                        lambda: self.backend.raw.verify_chunk(chunk, budget_ms, probe_budget_ms()),
                        timeout=report_call_wait_s(timeout),
                    )
                    execution_time = time.time() - start_time
                except SessionError:
                    raise  # already typed (e.g. SessionNotFound) — keep its HTTP mapping
                except Exception as e:
                    execution_time = time.time() - start_time
                    msg = f"{type(e).__name__}"
                    if str(e):
                        msg += f": {str(e)}"
                    logger.exception("verify_chunk backend call failed: %s", msg)
                    raise SessionError(error=msg, execution_time=execution_time) from None

                try:
                    report = json.loads(report_json) if report_json else {}
                except (ValueError, TypeError):
                    report = {
                        "timed_out": False,
                        "commands": [],
                        "error": "unparseable backend report",
                    }
                # Retain the report of the MOST RECENT verify_chunk call
                # (success or failure) so it stays queryable after submission.
                self.last_chunk_report = {
                    "report": report,
                    "execution_time": execution_time,
                    "timestamp": start_time,
                }
                commands = report.get("commands", []) or []
                logger.info(
                    "verify_chunk finished commands=%s timed_out=%s execution_time=%s",
                    len(commands),
                    report.get("timed_out"),
                    round(execution_time, 3),
                )
                return {"report": report, "execution_time": execution_time}
        finally:
            self._release_request()

    def get_proof_state(
        self, timeout: float = Timeouts.PROOF_STATE
    ) -> ProofState | SessionExecutionError:
        self.update_activity()
        self._acquire_request()
        start_time = time.time()

        try:
            with logging_context(session_id=self.session_id, field=self.field):
                try:
                    subgoals = self.open_subgoals(timeout=timeout)
                    block_open = self.in_proof(timeout=timeout)
                    current_thy = self.current_thy
                    logger.debug(
                        "proof state fetched subgoals=%s block_open=%s current_theory=%s",
                        len(subgoals),
                        block_open,
                        current_thy,
                    )
                    return ProofState(
                        subgoals=subgoals,
                        proof_finished=not block_open,
                        pending_qed=block_open and not subgoals,
                        current_theory=current_thy,
                    )
                except Exception as e:
                    if isinstance(e, SessionError):  # poisoned, outdated (409), timeout (504)
                        raise
                    msg = f"{type(e).__name__}: {java_error_line(e)}"
                    logger.exception("failed to fetch proof state: %s", msg)
                    return SessionExecutionError(error=msg, execution_time=time.time() - start_time)
        finally:
            self._release_request()

    def save_checkpoint(
        self, timeout: float = Timeouts.CHECKPOINT_SAVE
    ) -> CheckPointInfo | SessionExecutionError:
        self.update_activity()
        self._acquire_request()
        start_time = time.time()

        try:
            with logging_context(session_id=self.session_id, field=self.field):
                try:
                    checkpoint_id = self.save_state(timeout=timeout)
                    timestamp = time.time()
                    self.checkpoints[checkpoint_id] = timestamp
                    logger.info("checkpoint saved checkpoint_id=%s", checkpoint_id)
                    return CheckPointInfo(checkpoint_id=checkpoint_id, timestamp=timestamp)
                except Exception as e:
                    if isinstance(e, SessionError):  # typed: its own answer
                        raise
                    logger.exception("failed to save checkpoint")
                    return SessionExecutionError(
                        error=str(e), execution_time=time.time() - start_time
                    )
        finally:
            self._release_request()

    def restore_checkpoint(
        self, checkpoint_id: int, timeout: float = Timeouts.CHECKPOINT_RESTORE
    ) -> bool | SessionExecutionError:
        self.update_activity()
        self._acquire_request()
        start_time = time.time()

        try:
            with logging_context(session_id=self.session_id, field=self.field):
                try:
                    if checkpoint_id not in self.checkpoints:
                        logger.warning("checkpoint not found checkpoint_id=%s", checkpoint_id)
                        return CheckpointUnknown(
                            error=f"checkpoint {checkpoint_id} is unknown: never saved here, "
                            "or dropped by a "
                            "document load or reset since; nothing was restored",
                            execution_time=time.time() - start_time,
                        )
                    if not self.restore_state(checkpoint_id, timeout=timeout):
                        # backend no longer holds it (document replace/reset): never report a
                        # restore that applied nothing
                        self.checkpoints.pop(checkpoint_id, None)
                        logger.warning(
                            "backend rejected checkpoint checkpoint_id=%s", checkpoint_id
                        )
                        return CheckpointUnknown(
                            error=f"Checkpoint {checkpoint_id} is unknown to the backend "
                            "(invalidated by a document replace or reset); nothing restored",
                            execution_time=time.time() - start_time,
                        )
                    logger.info("checkpoint restored checkpoint_id=%s", checkpoint_id)
                    return True
                except Exception as e:
                    reraise_poisoned(e)
                    logger.exception("failed to restore checkpoint checkpoint_id=%s", checkpoint_id)
                    return SessionExecutionError(
                        error=str(e), execution_time=time.time() - start_time
                    )
        finally:
            self._release_request()

    def close(self) -> None:
        if not self._closed:
            with logging_context(session_id=self.session_id, field=self.field):
                try:
                    logger.info("closing threaded backend")
                    self.backend.close()
                finally:
                    self._closed = True
                    self.status = SessionStatus.CLOSED
                    logger.info("session closed")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
