"""Per-session memory attribution (plan §2.B, owner decision D2).

The numbers come from the session's own ML process: ``Backend_Probes.mem_stats``
(an overlay query registered in REPL.ML) returns the process id and the
Poly/ML runtime statistics; the server then reads the resident size of that
pid (plus its sledgehammer children) from ``/proc``. The cgroup stays the truth
for the container total — this is attribution, not admission.

``MemoryAwareSession`` is the session class the manager instantiates; it is a
plain ``_Isabelle_Session`` plus this mixin, kept in its own module because
``session.py`` sits at the source-size gate. Helpers at module level are no-ops
for sessions without the mixin (test stubs).

Field semantics (plan-review 501a1ba S1/S2):
- a probe answer is a *fresh heap sample* only when it carries ``size_heap``;
  ``{}`` (no host command yet) and ``{pid}``-only answers (the cached pid) are
  "no new sample", never failures;
- ``heap_mb`` is ``size_heap``, the dynamic heap the runtime has reserved; the
  mmapped heap image lives outside it, so RSS stays the attribution figure and
  no "live data" is derived from the heap keys.
"""

from __future__ import annotations

import concurrent.futures
import json
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol

from server.app.core.config import Memory, Repl, Timeouts
from server.app.core.logging import get_logger
from server.app.smallstep.internal_models import SessionStatus
from server.app.services.memory_monitor import proc_matches, read_starttime
from server.app.smallstep.session import _Isabelle_Session
from server.app.gateway.threaded_backend import T, ThreadedBackend
from server.app.services import memory_gc, oom_ranking
from server.app.gateway import backend_waits
from server.app.core import budgets
from server.app.core import process_tree

logger = get_logger(__name__)



class StoreLine(str):
    """One of Poly/ML's out-of-store lines, with its own time (``at``, epoch s; None when the
    JVM's entry carried none); the safety net records it (second fix round F4, NET3-4)."""

    at: Optional[float] = None

    @classmethod
    def parse(cls, entry: str) -> "StoreLine":
        """``"<epoch ms>\t<line>"`` as Repl_Session.store_lines_since gives it."""
        ms, tab, text = entry.partition("\t")
        line = cls(text if tab else entry)
        if tab:
            try:
                line.at = int(ms) / 1000.0
            except ValueError:
                pass
        return line

class _CallBackend(Protocol):  # pylint: disable=too-few-public-methods
    """The type of ``_Isabelle_Session._call_backend``: the result type of ``fn``. A class
    annotation, never a stub ``def``: a stub would shadow the real method in the MRO."""

    def __call__(self, fn: Callable[[], T], timeout: Optional[float] = None) -> T: ...


# Death checks read Isabelle's session phase on their own Py4J connection, off the
# session's worker (a field read, instant even on a corpse), bounded by this pool's future.
_PHASE_READS = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="phase-read")
_PHASE_CAP = 4  # reads in flight at most: one per worker
STORE_READ_S = 5.0  # the bound on reading the out-of-store lines (round 2 fixes F2)
_phase_lock = threading.Lock()
PHASE_READS = {"in_flight": 0, "abandoned": 0}  # counted (SRV-31)


def read_phase(fn: Callable[[], Any], timeout: float) -> Optional[str]:
    """Isabelle's session phase, read off the worker and bounded (SRV-31, IR-13a). A read
    that times out is abandoned (cancelled if still queued) and counted; while every worker
    holds an abandoned read (a hung JVM) the check answers None at once, "unknown", instead
    of queueing behind them and pinning the pool."""
    with _phase_lock:
        if PHASE_READS["in_flight"] >= _PHASE_CAP:
            return None
        PHASE_READS["in_flight"] += 1

    def _done(_f: Any) -> None:
        with _phase_lock:
            PHASE_READS["in_flight"] -= 1

    fut = _PHASE_READS.submit(fn)
    fut.add_done_callback(_done)
    try:
        return str(fut.result(timeout=timeout))
    except concurrent.futures.TimeoutError:
        fut.cancel()
        with _phase_lock:
            PHASE_READS["abandoned"] += 1
        logger.warning("session phase read abandoned after %.1f s (%d so far)",
                       timeout, PHASE_READS["abandoned"])
        return None
    except Exception:  # pylint: disable=broad-exception-caught
        return None

HEAP_KEY = "size_heap"
_MB = 1024.0 * 1024.0


def _mb(value: Optional[int]) -> Optional[float]:
    return None if value is None else round(value / _MB, 1)


class SessionMemoryMixin:  # pylint: disable=too-many-instance-attributes
    """Memory facts of one session; see the module docstring."""

    # provided by _Isabelle_Session
    session_id: Any
    status: Any
    backend: ThreadedBackend
    _call_backend: _CallBackend

    ml_pid: Optional[int]
    ml_starttime: Optional[int]  # /proc start time of ml_pid: guards against pid reuse
    ml_heap: Dict[str, int]
    ml_phase: Optional[str]
    rss_bytes: Optional[int]
    rss_sampled_at: float
    mem_sampled_at: float
    mem_probe_error: Optional[str]
    sledgehammer_rss_bytes: int
    sledgehammer_peak_bytes: int
    sledgehammer_shared_with: int
    sledgehammer_sampled_at: float

    def _init_memory(self) -> None:
        self.ml_pid = None
        self.ml_starttime = None
        self.ml_heap = {}
        self.ml_phase = None
        self.rss_bytes = None
        self.rss_sampled_at = 0.0
        self.heap_sampled_at = 0.0  # the last probe that read a heap (a failed one keeps it)
        self.mem_sampled_at = 0.0
        self.mem_probe_error = None
        self.sledgehammer_rss_bytes = 0
        self.sledgehammer_peak_bytes = 0
        self.sledgehammer_shared_with = 0
        self.sledgehammer_sampled_at = 0.0

    @property
    def heap_bytes(self) -> Optional[int]:
        """Poly/ML ``size_heap`` of the last fresh sample (reserved dynamic heap)."""
        return self.ml_heap.get(HEAP_KEY)

    @property
    def rss_mb(self) -> Optional[float]:
        """Resident size of the ML process (+ children) at the last sweep."""
        return _mb(self.rss_bytes)

    @property
    def heap_mb(self) -> Optional[float]:
        """``size_heap`` of the last fresh sample, in MB."""
        return _mb(self.heap_bytes)

    def record_mem_stats(
        self, facts: Mapping[str, str], now: Optional[float] = None
    ) -> bool:
        """Store a probe answer. Returns True for a fresh heap sample."""
        now = time.time() if now is None else now
        pid = str(facts.get("pid", "") or "")
        if pid.isdigit() and int(pid) != self.ml_pid:
            self.ml_pid = int(pid)
            self.ml_starttime = read_starttime(self.ml_pid)
            oom_ranking.rank_session(self)  # its prover is first seen (L10, F3)
        self.mem_sampled_at = now
        if "error" in facts:
            self.mem_probe_error = str(facts["error"])[:200]
            return False
        if HEAP_KEY not in facts:
            return False
        heap: Dict[str, int] = {}
        for key, value in facts.items():
            if key == "pid":
                continue
            try:
                heap[str(key)] = int(float(value))  # "now" is a float string
            except (TypeError, ValueError):
                continue
        self.ml_heap = heap
        self.heap_sampled_at = now  # the heap reading's own time (second fix round B6, MEM3-4)
        self.mem_probe_error = None
        # a fresh heap sample: the probe's overlay ran after any GC sent before it (the prover's
        # protocol loop runs one command at a time), so no GC of this prover is still running
        vars(self).pop(memory_gc.UNSETTLED, None)  # MEM8-3
        return True

    def maybe_probe_mem(
        self, now: Optional[float] = None, min_interval: Optional[float] = None
    ) -> bool:
        """Run the ML probe unless one ran within ``min_interval`` seconds.

        Request-path only (after a call that already paid an overlay); a probe
        submitted from the sweep would queue behind in-flight work on the
        session's single worker thread. A failed probe counts as a sample
        (``mem_sampled_at`` set) and is logged at WARNING without a traceback,
        so a distressed prover costs at most one short probe per interval.
        """
        now = time.time() if now is None else now
        interval = Memory.PROBE_MIN_INTERVAL_S if min_interval is None else min_interval
        if self.status == SessionStatus.CLOSED:
            return False
        if now - self.mem_sampled_at < interval:
            return False
        try:
            raw = self._call_backend(
                lambda: dict(self.backend.raw.mem_stats()),
                timeout=Repl.MEM_TIMEOUT_S + Timeouts.BACKEND_GRACE_S,
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            self.mem_sampled_at = now
            self.mem_probe_error = f"{type(exc).__name__}: {exc}"[:200]
            logger.warning(
                "memory probe failed session_id=%s: %s",
                self.session_id,
                self.mem_probe_error,
            )
            return False
        return self.record_mem_stats({str(k): str(v) for k, v in raw.items()}, now)

    def set_rss(self, rss_bytes: Optional[int], now: Optional[float] = None) -> None:
        """Record the sweep's RSS reading (bytes) for this session."""
        self.rss_bytes = rss_bytes
        self.rss_sampled_at = time.time() if now is None else now

    def forget_prover(self) -> None:
        """After a backend document reset the session has a NEW ML process:
        drop the pid so the next death check asks the session phase and the
        next probe records the new pid — a stale pid read as "prover died"
        and the reset session was discarded (memory-scaling smoke 2026-10-20)."""
        self.ml_pid = None
        self.ml_starttime = None
        self.mem_sampled_at = 0.0  # probe at the next call

    def note_sledgehammer_rss(
        self, rss_bytes: int, shared_with: int = 0, now: Optional[float] = None
    ) -> None:
        """A sample of the ATP processes while this session's sledgehammer runs
        (fill_sorries §1.6). With other steps in flight the children cannot be
        told apart, so the whole sum is attributed to each and ``shared_with``
        says how many other steps share it (review B4)."""
        self.sledgehammer_rss_bytes = int(rss_bytes)
        self.sledgehammer_peak_bytes = max(self.sledgehammer_peak_bytes, int(rss_bytes))
        self.sledgehammer_shared_with = int(shared_with)
        self.sledgehammer_sampled_at = time.time() if now is None else now

    def clear_sledgehammer_rss(self) -> None:
        """The step ended: nothing of the ATPs is attributed any more (peak stays)."""
        self.sledgehammer_rss_bytes = 0
        self.sledgehammer_shared_with = 0

    def prover_alive(self) -> Optional[bool]:
        """None until the pid is known; else whether THAT process still exists
        (pid present and, when recorded, the same start time — a reused pid
        after a prover death must not read as alive)."""
        if self.ml_pid is None:
            return None
        return proc_matches(self.ml_pid, self.ml_starttime)

    def check_prover_dead(self, timeout: float = 5.0) -> bool:
        """Request-path death check (plan-review f1fb31a B1): ``/proc`` + start
        time when the pid is known; otherwise Isabelle's ``Session.phase`` via
        the backend (a Scala-only read, instant on a corpse — `Terminated(...)`
        after a kill). False when nothing can be told."""
        alive = self.prover_alive()
        if alive is not None:
            return not alive
        # off the worker: the check must not wait behind the call it checks (D12)
        phase = read_phase(lambda: self.backend.raw.session_phase(), timeout)
        if phase is None:
            return False  # unknown (a timeout, or every worker held): never "dead" on a guess
        self.ml_phase = phase
        return phase.startswith("Terminated")

    def store_lines_since(self, since: float) -> List[str]:
        """Poly/ML's out-of-store lines on this prover's stderr at or after ``since`` (epoch s):
        "Run out of store …" / "Failed to recover …", oldest first (round 2 fixes F2). Read in
        the JVM, off the worker and bounded like the phase read, so it works while an
        operation runs and after the prover died; [] when none or unreadable."""
        got = read_phase(lambda: self.backend.raw.store_lines_since(int(since * 1000)),
                         STORE_READ_S)
        return [StoreLine.parse(ln) for ln in (got or "").splitlines() if ln.strip()]

    def memory_fields(self) -> Dict[str, Any]:
        """Listing / facts fields (never the pid: it is an internal handle)."""
        return {
            "rss_mb": self.rss_mb,
            "heap_mb": self.heap_mb,
            "mem_sampled_at": self.mem_sampled_at or None,
            "mem_probe_error": self.mem_probe_error,
            "last_gc_at": vars(self).get("last_gc_at"),  # the idle GC (round 2 fixes F1)
            "gc_freed_mb": vars(self).get("gc_freed_mb"),
            "sledgehammer_mb": (
                _mb(self.sledgehammer_rss_bytes) if self.sledgehammer_rss_bytes else 0.0
            ),
            "sledgehammer_peak_mb": _mb(self.sledgehammer_peak_bytes) or 0.0,
            "sledgehammer_shared_with": self.sledgehammer_shared_with,
        }


class SessionFillMixin:  # pylint: disable=too-few-public-methods
    """The backend call of the server-side ``fill_sorries`` job (plan 2026-10-18
    §1.1/§1.2): sledgehammer hosted on the command with a chunk-report INDEX —
    the command before a ``sorry`` — with ``max_proofs`` and an optional prover
    list. Lives here, not in session.py (at the size gate; plan review B1); same
    busy/activity accounting and worker timeout as ``sledgehammer_at``."""

    backend: ThreadedBackend
    _call_backend: _CallBackend
    _acquire_request: Callable[[], None]
    _release_request: Callable[[], None]
    update_activity: Callable[[], None]

    def sledgehammer_at_command(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        index: int,
        subgoal: int = 1,
        timeout_s: int = 30,
        max_proofs: int = 1,
        provers: str = "",
        http_timeout: Optional[float] = None,
        isar: bool = False,
    ) -> Dict[str, Any]:
        """``{found, subgoals, results}`` or ``{found: False, subgoals, error}``
        from the backend (JSON parsed); ``subgoals`` is the number of goals the
        ``sorry`` at that position would close (-1 when the op never ran).
        ``isar``: ask for a structured Isar proof (``isar_proofs = true``). Every fact that
        rests on sorry is left out of sledgehammer's facts (``del:``, FILL2-10)."""
        self.update_activity()
        self._acquire_request()
        try:
            logger.info(
                "running sledgehammer_at_command index=%s subgoal=%s timeout_s=%s max_proofs=%s isar=%s",
                index,
                subgoal,
                timeout_s,
                max_proofs,
                isar,
            )
            raw = self.backend.raw
            call = raw.sledgehammer_at_command_isar if isar else raw.sledgehammer_at_command
            result = self._call_backend(
                lambda: call(
                    int(index),
                    int(subgoal),
                    int(timeout_s),
                    int(max_proofs),
                    str(provers or ""),
                ),
                timeout=http_timeout or budgets.http_wait_at_s(timeout_s),
            )
            try:
                parsed = json.loads(result) if result else None
            except (ValueError, TypeError):
                parsed = None
            if not isinstance(parsed, dict):
                return {
                    "found": False,
                    "subgoals": -1,
                    "error": "unparseable backend reply",
                }
            parsed.setdefault("subgoals", -1)
            return parsed
        finally:
            self._release_request()

    def fill_probe_at_command(
        self, index: int, subgoal: int = 1, try0_s: int = 5, nitpick_s: int = 0,
        http_timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """The fill job's probe before the hammer (2026-11-10): ``{ok, subgoals,
        goal, shape, split, try0, nitpick}`` -- try0's closing command if one of
        the cheap methods proves the goal, the goal's top connective and how
        many leaves `intro conjI impI allI ballI iffI` would make of it, and
        nitpick's verdict when try0 failed and ``nitpick_s`` > 0."""
        self.update_activity()
        self._acquire_request()
        try:
            logger.info("running fill_probe_at_command index=%s subgoal=%s try0_s=%s nitpick_s=%s",
                        index, subgoal, try0_s, nitpick_s)
            result = self._call_backend(
                lambda: self.backend.raw.fill_probe_at_command(
                    int(index), int(subgoal), int(try0_s), int(nitpick_s)),
                timeout=http_timeout or budgets.fill_probe_wait_s(try0_s, nitpick_s),
            )
            try:
                parsed = json.loads(result) if result else None
            except (ValueError, TypeError):
                parsed = None
            if not isinstance(parsed, dict):
                return {"ok": False, "subgoals": -1, "error": "unparseable backend reply"}
            parsed.setdefault("subgoals", -1)
            return parsed
        finally:
            self._release_request()


    def fill_check_at_command(self, index: int, text: str, check_s: int = 10,
                              http_timeout: Optional[float] = None) -> Dict[str, Any]:
        """The fill job's check of a proof it found (design A, Q1): ``text`` replayed at the
        state of the command with report index ``index`` (the target's host), on a goal of its
        own, and Isabelle's oracles of the theorem it closes read. ``{checked, skip_proof,
        oracles, rests_on, error}`` (Scala ``Document_Utils.fill_check_at_command_json``; an
        unparseable reply is ``checked`` false with ``error``). Runs in the caller's operation,
        after the step that found the proof."""
        self.update_activity()
        self._acquire_request()
        try:
            logger.info("running fill_check_at_command index=%s check_s=%s", index, check_s)
            result = self._call_backend(
                lambda: self.backend.raw.fill_check_at_command(int(index), str(text), int(check_s)),
                timeout=http_timeout or backend_waits.fill_check_wait_s(check_s),
            )
            try:
                parsed = json.loads(result) if result else None
            except (ValueError, TypeError):
                parsed = None
            if not isinstance(parsed, dict):
                return {"checked": False, "skip_proof": False, "oracles": [], "rests_on": [],
                        "error": "unparseable backend reply"}
            return parsed
        finally:
            self._release_request()


    def fact_records(self, budget_s: float, http_timeout: Optional[float] = None) -> Dict[str, Any]:
        """Isabelle's record of every fact the theory stores (design A, Q3; the fill job's final
        check), read on the document's last command before the theory's ``end``: ``{ok: True,
        facts: [{fact, name, line, command, kind, oracles, rests_on, error}], statements: [{line,
        command, kind}]}`` or ``{ok: False, error}`` (Scala ``Document_Utils.fact_records_json``).
        Runs in the caller's operation; the JVM bounds the query by ``budget_s``."""
        self.update_activity()
        self._acquire_request()
        try:
            logger.info("running fact_records budget_s=%s", budget_s)
            result = self._call_backend(
                lambda: self.backend.raw.fact_records(int(budget_s * 1000)),
                timeout=http_timeout or budget_s + Timeouts.BACKEND_GRACE_S,
            )
            try:
                parsed = json.loads(result) if result else None
            except (ValueError, TypeError):
                parsed = None
            if not isinstance(parsed, dict):
                return {"ok": False, "error": "unparseable backend reply"}
            return parsed
        finally:
            self._release_request()

class MemoryAwareSession(SessionMemoryMixin, SessionFillMixin, _Isabelle_Session):
    """The session class the manager creates: a plain session + memory facts."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._init_memory()

    def close(self) -> None:
        """Close the backend (the JVM stops the prover); then, when the ML pid
        is known and THAT process still runs (the JVM-side stop failed or timed
        out), end its process tree from here: the whole ``bash -> poly`` group
        that ``bash_process`` started, SIGTERM then SIGKILL."""
        pid, starttime = self.ml_pid, self.ml_starttime
        try:
            super().close()
        finally:
            # the JVM's stop failed or timed out: the relief closes no second session (M2)
            self.close_failure: Optional[str] = getattr(self.backend, "close_failure", None)
            # running(): a zombie (ended, not yet collected by its parent) is
            # still listed in /proc but is not a prover left running.
            # Only with a known start time: a bare pid may have been reused by an
            # unrelated process since the prover ended.
            if (pid is not None and starttime is not None and proc_matches(pid, starttime)
                    and process_tree.running(pid)):
                ended = process_tree.kill_trees([process_tree.tree_root(pid)])
                logger.error(
                    "prover pid=%s still ran after the backend closed; ended %d process(es)",
                    pid, len(ended),
                )


def probe_memory(session: Any, now: Optional[float] = None) -> bool:
    """Request-path hook: probe if due. No-op for sessions without the mixin."""
    if isinstance(session, SessionMemoryMixin):
        return session.maybe_probe_mem(now)
    return False


def prover_dead(session: Any) -> bool:
    """Sweep-side signal: True only when the pid is known AND its process is gone."""
    return isinstance(session, SessionMemoryMixin) and session.prover_alive() is False


def check_prover_dead(session: Any) -> bool:
    """Request-path signal (may ask the backend for the session phase)."""
    return isinstance(session, SessionMemoryMixin) and session.check_prover_dead()


def expiry_fields(
    session: Any, now: float, idle_timeout: float, max_lease_age: float
) -> Dict[str, Any]:
    """When the server will reap the session if nothing touches it: idle
    sessions after ``idle_timeout``, leased ones after ``max_lease_age``
    (the abandoned-lease rule; the idle timeout does not apply to a leased
    session, so ``idle_expires_at`` is None then). ``expires_in_s`` is the
    authoritative figure. Absolute epoch seconds + seconds remaining."""
    last = float(session.last_activity)
    leased = bool(session.leased)
    idle_expires_at: Optional[float] = None if leased else last + idle_timeout
    lease_expires_at: Optional[float] = last + max_lease_age if leased else None
    applies: float = (
        lease_expires_at if lease_expires_at is not None else last + idle_timeout
    )
    return {
        "idle_s": round(max(0.0, now - last), 1),
        "idle_expires_at": idle_expires_at,
        "lease_expires_at": lease_expires_at,
        "expires_in_s": round(max(0.0, applies - now), 1),
    }


def memory_fields(session: Any) -> Dict[str, Any]:
    """Listing fields for any session object (None-filled without the mixin)."""
    if isinstance(session, SessionMemoryMixin):
        return session.memory_fields()
    return {
        "rss_mb": None,
        "heap_mb": None,
        "mem_sampled_at": None,
        "mem_probe_error": None,
        "sledgehammer_mb": None,
        "sledgehammer_peak_mb": None,
        "sledgehammer_shared_with": None,
    }
