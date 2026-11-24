"""The server-side ``fill_sorries`` job (plan 2026-10-18 §1.2, §1.3; owner decision D-A).

An agent submits a proof that still contains ``sorry``s; the server locates every
``sorry`` command in the chunk report, and a per-session asyncio task runs
sledgehammer on the goal BEFORE each one — hosted by command index (stage 1a),
sequentially, one subgoal at a time, under the tier-aware sledgehammer slots
(parked, not refused, at ``critical``). The job state lives on the manager keyed
by session id (one job per session), is polled through the routes, and is
cancelled whenever the session is closed, released or discarded (review B2).
The result carries the submitted text with every fully solved ``sorry`` replaced
by its method (D-C; patch rule per review B5/B6).

Pure helpers (``extract_targets``, ``build_patch``, ``eta``) are kept free of
asyncio so they can be unit-tested directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from server.app.core import metrics
from server.app.core.logging import get_logger
from server.app.errors import SessionBusyError
from server.app.services.atp_attribution import AtpAttributionMixin
from server.app.services import (backend_waits, fill_checks, fill_ends, fill_final, fill_memory,
                                 fill_results, fill_splits, fill_stages, memory_suspension, session_ops)
from server.app.services.fill_ends import CheckCause, StoppedBy
from server.app.services.sledgehammer_budget import http_wait_at_s
from server.app.services.memory_hooks import run_with_memory_hooks
from server.app.services.sledgehammer_slots import SlotWaitExpired
from server.app.services.success_checker import (
    SH_ERROR,
    SH_PROVED,
    classify_sledgehammer,
)
from server.app.services.unicode_normaliser import ascii_output

logger = get_logger(__name__)

STEP_OVERHEAD_S = 30.0  # the Scala overlay budget beyond timeout_s: the true wall bound of a step (review S1)
TYPICAL_STEP_S = 6.0  # measured: proved steps answer in 2–6 s (research §2)

OUTCOME_SKIPPED = "skipped"
OUTCOME_PENDING = "pending"  # a status snapshot only: not reached yet while the job runs
OUTCOME_PARTIAL = "partial"


# ------------------------------------------------------- targets and patch
# (fill_patch.py since the second fix round, the targets since the third: this module sat at
# its 600-line cap)
from server.app.services.fill_patch import (  # noqa: E402,F401  (re-exported: their old home)
    SorryTarget, _locate_sorry, _split_method, build_patch, extract_targets, replacement_for)


# ------------------------------------------------------------------- job


@dataclass
class StepResult:
    """One sledgehammer run on one subgoal."""

    subgoal: int
    outcome: str
    method: Optional[str] = None
    ms: int = 0
    lines: List[str] = field(default_factory=list)
    subgoals: int = -1  # the host goal's subgoal count as the backend reported it
    reason: Optional[str] = None  # for a skipped step: why (e.g. max_total_s while parked)
    checked: Optional[str] = None  # the whole replacement its check accepted (FILL2-10)


@dataclass
class TargetResult:
    """The outcome for one `sorry`: its subgoal steps and the replacement text."""

    target: SorryTarget
    subgoals: int = -1
    outcome: str = OUTCOME_SKIPPED
    per_subgoal: List[StepResult] = field(default_factory=list)
    replacement: Optional[str] = None
    reason: Optional[str] = None
    # staged fill (2026-11-10): which stage settled it and what the probe saw
    stage: Optional[str] = None       # try0 | sledgehammer | isar | split | nitpick
    goal: str = ""                    # the subgoal, one line, for the model's verdict
    shape: str = "atom"
    split_k: int = 1
    split_proved: int = 0
    nitpick: str = ""                 # genuine | quasi_genuine | potential | none | unknown | error
    nitpick_text: str = ""
    probe_ms: int = 0
    depends_on: List[int] = field(default_factory=list)  # FILL2-10 (fill_checks): the job's proofs it uses
    rests_on: List[str] = field(default_factory=list)  # lemmas with sorry its found proofs used
    proves: List[Tuple[str, str]] = field(default_factory=list)  # (key, name) its statement stores
    confirmed: Optional[bool] = None  # the final check's verdict on its proof (fill_final, A2)
    lemma_rests_on: List[str] = field(default_factory=list)  # its host already rested on (A3)
    may_links: List[Tuple[str, str]] = field(default_factory=list)  # (assumption, via): may_rest_on (r5 A2)
    candidate: Any = None  # fill_checks.Candidate: a proof the final check may use (A4)
    pending: bool = False  # a candidate in patched_text until the final check confirms it
    before_final: Any = None  # (outcome, reason, stage, depends_on) before it was put in

    def to_dict(self, running: bool = False) -> Dict[str, Any]:
        """The §3.2 row for this target. While the job runs, a target it has not
        reached is `pending`; `skipped` is final and carries its reason."""
        untried = running and self.outcome == OUTCOME_SKIPPED and self.reason is None
        return {
            "index": self.target.index,
            "node_line": self.target.node_line,
            "line": self.target.line,
            "host_kind": self.target.host_kind,
            "subgoals": self.subgoals,
            "outcome": OUTCOME_PENDING if untried else self.outcome,
            "method": self.replacement,
            "reason": self.reason,
            "stage": self.stage,
            "goal": self.goal,
            "shape": self.shape,
            "split": {"k": self.split_k, "proved": self.split_proved} if self.stage == fill_splits.STAGE_SPLIT else None,
            "nitpick": self.nitpick or None,
            "probe_ms": self.probe_ms, **fill_checks.row_fields(self),
            "per_subgoal": [
                {"i": s.subgoal, "outcome": s.outcome, "method": s.method, "ms": s.ms}
                for s in self.per_subgoal
            ],
        }


@dataclass
class FillJob:  # pylint: disable=too-many-instance-attributes
    """The per-session job: inputs, targets, progress and results (plan §1.2)."""

    session_id: str
    text: str
    timeout_s: int
    max_total_s: float
    provers: str
    targets: List[SorryTarget]
    try0_s: int = 5            # staged fill (2026-11-10): cheap closers before the hammer; 0 = off
    nitpick_s: int = 10        # counterexample search when try0 fails; 0 = off
    isar: bool = True          # structured retry when a found proof did not reconstruct
    split: bool = True         # intro-split a failed splittable goal; second pass on the leaves
    parallel: int = 1          # sessions working the targets (bounded by the sledgehammer slots)
    load_timeout: float = 120.0
    n_commands: int = -1  # the first load's command count (a helper's load must match it)
    leaf_results: List["TargetResult"] = field(default_factory=list)   # the split pass's targets
    leaves_by_split: Dict[int, List["TargetResult"]] = field(default_factory=dict)  # J4
    pass2_text: Optional[str] = None  # the split pass's text; ``text`` stays the submitted (J3)
    pass2_waits: List[int] = field(default_factory=list)  # its proofs awaiting the check (FILL5-1)
    splits_closed: bool = False  # the split pass closed its rows; else the job's end does (FILL-1)
    split_started: bool = False  # the split pass's reload began: the document is not the text
    stopping: bool = False  # a stop waits for its steps: the status stays until they left (A4)
    results: List[TargetResult] = field(default_factory=list)
    status: str = "queued"  # queued | running | done | cancelled | error
    current: int = 0  # index into targets of the step in progress
    cancelled: bool = False
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    parked_since: Optional[float] = None
    parked_reason: Optional[str] = None
    queue_position: int = -1
    error: Optional[str] = None
    peak_rss_bytes: int = 0
    task: Optional["asyncio.Task[None]"] = None
    inflight: Optional["asyncio.Future[Any]"] = None  # the step running in the executor
    session: Any = None  # the job's own session: cancel_job waits until it is free (F11)
    final_check: Optional[Dict[str, Any]] = None  # fill_final's answer (A2)
    final_phase: bool = False  # the final check runs (fill_final)
    final_loaded: bool = False  # its load began: the document is not the text (pass 2, MCP-4)
    ending: bool = False  # someone closes the job (its own end, or a cancel): others wait (C2)
    ended: Optional["asyncio.Event"] = None  # set once the status is terminal
    document_text: Optional[str] = None  # what the session's document holds (None: reset, unknown)
    helper_lost: bool = False  # only a helper session was lost: the final check still runs (A4)
    first_load_s: float = 0.0  # the POST's load of the text: the final check's typical load (A4)
    stopped_by: Optional[StoppedBy] = None  # who stopped it (fill_ends, C1); None: it ended by itself

    def __post_init__(self) -> None:
        self.results = [TargetResult(target=t) for t in self.targets]

    # --- derived -----------------------------------------------------------
    def remaining_steps(self) -> int:
        """Sledgehammer steps still to run (one per unresolved subgoal, and per untried leaf)."""
        return fill_results.remaining_steps(self)

    def elapsed_s(self) -> float:
        """Wall time since submission, parking included (plan review S7)."""
        end = self.finished_at or time.time()
        return round(end - self.created_at, 1)

    def eta(self, queue_wait_s: float) -> Optional[Dict[str, float]]:
        """Deterministic estimate (plan §1.2): worst = remaining × (timeout + 5)
        + queue wait; typical = remaining × 6 + queue wait; each plus the final check still to
        run (``fill_final.eta_s``, FILL4-4). None while parked."""
        if self.status in ("done", "cancelled", "error") or self.is_stopping():
            return {"worst": 0.0, "typical": 0.0}  # a stopping job starts no step (Q7)
        if self.parked_reason:
            return None
        rem, (check_worst, check_typical) = self.remaining_steps(), fill_final.eta_s(self)
        return {
            "worst": round(rem * (self.timeout_s + STEP_OVERHEAD_S) + queue_wait_s + check_worst, 1),
            "typical": round(rem * TYPICAL_STEP_S + queue_wait_s + check_typical, 1),
        }

    def is_stopping(self) -> bool:
        """A cancel or a stop by the server waits for the job's last step (helpers' too): no
        step starts, and the status turns terminal once they left (owner Q7, C2)."""
        return self.status in ("queued", "running") and (self.stopping or self.cancelled)

    def stage_counts(self) -> Dict[str, int]:
        return fill_stages.stage_counts(self.results)

    def patched_text(self) -> Tuple[str, List[int]]:
        """The submitted text with every fully solved `sorry` replaced."""
        reps = {r.target.index: r.replacement for r in self.results if r.replacement}
        return build_patch(self.text, self.targets, reps)

    def to_dict(
        self, queue_wait_s: float = 0.0, extra: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """The §3.2 status body (``fill_results``)."""
        return fill_results.status_body(self, queue_wait_s, extra)


def _classify_step(reply: Dict[str, Any]) -> StepResult:
    """One ``sledgehammer_at_command`` reply → outcome/method (classifier of 1a)."""
    lines = [str(l) for l in (reply.get("results") or [])]
    error = str(reply.get("error")) if reply.get("error") else None
    outcome, method = classify_sledgehammer(lines, error=error)
    return StepResult(0, outcome, ascii_output(method), lines=lines or ([error] if error else []),
                      reason=error if outcome == SH_ERROR else None)  # the row says why (G30)


def _ended(job: FillJob) -> None:
    """The status is terminal: the time, the metric, and every caller waiting for the end (C2)."""
    job.finished_at = time.time()
    metrics.fill_jobs_total.labels(job.status).inc()
    if job.ended is None:
        job.ended = asyncio.Event()
    job.ended.set()


def _cancelled(job: FillJob) -> bool:
    """The job's task was cancelled (J1). True when nobody closes the job (``cancel_job_nowait``: a
    discard, also the job's own discard of a poisoned session, FILL6-3; or a bare task cancel): the
    task ends it (A1), and the stop is ``session_lost`` (C1). Else the closer's rows say why."""
    job.cancelled = True
    outside = not job.ending
    if outside:
        fill_ends.mark_stopped(job, StoppedBy.SESSION_LOST)
    else:
        fill_stages.close_rows(job)
    return outside


async def wait_ended(job: FillJob) -> None:
    """Wait for a job's end (a second cancel, a release or a close during a stop; C2), bounded by
    the longest a step of the job and its final check may take."""
    if job.ended is None:
        job.ended = asyncio.Event()
    bound = fill_stages.job_wait_s(job) + fill_final.wait_s(job, len(fill_checks.rows(job))) + 5.0
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(job.ended.wait(), bound)


class FillJobMixin(AtpAttributionMixin):
    """Manager-side job registry: one ``FillJob`` per session id (the ATP
    attribution tracker comes from ``AtpAttributionMixin``, §1.6)."""

    _fill_jobs: Dict[str, FillJob]

    def _jobs(self) -> Dict[str, FillJob]:
        """The registry (created lazily: the mixin has no __init__)."""
        if not hasattr(self, "_fill_jobs"):
            self._fill_jobs = {}
        return self._fill_jobs

    def fill_job(self, session_id: Any) -> Optional[FillJob]:
        """The session's job (any status) or None."""
        return self._jobs().get(str(session_id))

    def start_fill(  # pylint: disable=too-many-arguments
        self,
        session: Any,
        *,
        text: str,
        commands: List[Dict[str, Any]],
        timeout_s: int,
        max_total_s: float,
        provers: str,
        try0_s: int = 5,
        nitpick_s: int = 10,
        isar: bool = True,
        split: bool = True,
        parallel: int = 1,
        load_timeout: float = 120.0,
        first_load_s: float = 0.0,
    ) -> FillJob:
        """Register and start the job (raises ValueError if one is in flight)."""
        sid = str(session.session_id)
        old = self._jobs().get(sid)
        if old is not None and old.status in ("queued", "running"):
            raise ValueError("fill_in_flight")
        job = FillJob(
            session_id=sid, session=session,
            text=text,
            timeout_s=int(timeout_s),
            max_total_s=float(max_total_s),
            provers=provers,
            targets=extract_targets(commands),
            try0_s=int(try0_s), nitpick_s=int(nitpick_s), isar=bool(isar), split=bool(split),
            parallel=max(1, int(parallel)), load_timeout=float(load_timeout),
            first_load_s=float(first_load_s),
        )
        job.n_commands, job.document_text = len(commands or []), text
        job.ended = asyncio.Event()
        self._jobs()[sid] = job
        job.task = asyncio.get_running_loop().create_task(self._run_fill(job, session))
        session_ops.mark_fill_job(session, job.task)  # a 409 on the session names it (IR-31)
        return job

    async def cancel_job(self, session_id: Any, session: Any = None, why: Optional[str] = None,
                         final: bool = False, stopped_by: Optional[StoppedBy] = None) -> bool:
        """Cancel (and await) the session's job, if any (review B2: before the backend is
        stopped), then wait until its last step has left the session, so every caller (the
        cancel, release and both closes) may release or close it at once. A step runs in a
        worker thread and cannot be interrupted; the try0 probe and the split reload never set
        ``inflight``, so the wait is on the session's lock, bounded by the longest wait a step
        of this job has (audit F11). A call that meets a job someone already closes (a first
        cancel, a stop by the server, or the job's own end: its helpers' release and its final
        check) waits for that end as the first does, and answers then (owner Q7, C2). Returns True
        when the call cancelled the job, or waited for its end. ``stopped_by`` names this end
        (C1): a DELETE (``final``) is ``cancel``; any other caller names its own, else ``release``."""
        job = self._jobs().get(str(session_id))
        if job is None or job.status not in ("queued", "running"):
            return False
        if job.ending:  # someone closes it: wait as it does (FILL3-2)
            await wait_ended(job)
            return True
        job.ending = True  # this call closes it (set before any await)
        fill_ends.mark_stopped(job, stopped_by or (StoppedBy.CANCEL if final else StoppedBy.RELEASE))
        job.cancelled, job.stopping = True, True  # terminal only once its steps left (A4)
        job.error = why or job.error  # a stop by the server, not the caller, ends "error" (G19)
        if job.task is not None and not job.task.done():
            job.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job.task
        wait_s = fill_stages.job_wait_s(job)
        if job.inflight is not None and not job.inflight.done():  # a helper's step (parallel)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait({job.inflight}, timeout=wait_s)
        sess = session if session is not None else job.session
        if sess is not None:
            await session_ops.wait_free(sess, wait_s)
        job.inflight = None
        await asyncio.sleep(0)  # let the slot's done-callback run (review S2)
        by = job.stopped_by or StoppedBy.CANCEL
        if final and (by is StoppedBy.CANCEL or job.helper_lost):  # a DELETE: the final check (A2)
            await fill_final.run(self, job, sess)  # of patched_text, as the job's own end runs it
        else:  # the server's stop, a release, a close, the reap: no load now (fill_final's docstring)
            fill_final.skip(job, why or (f"the job stopped ({job.error})" if job.error
                                         else fill_ends.STOP_REASONS[by]),
                            fill_ends.check_cause(by) or CheckCause.SESSION_LOST)
        job.stopping = False  # every row's reason, then the status: one that never ran too (A6)
        fill_stages.close_rows(job)
        _ended(job)
        return True

    def forget_job(self, session_id: Any) -> None:
        """Drop the session's registry entry (the session is gone — review S4).
        A still-running task keeps its own reference and finishes on its own."""
        self._jobs().pop(str(session_id), None)

    def cancel_job_nowait(self, session_id: Any) -> None:
        """Thread-safe flag + task cancel for sync close paths (discard_dead). The task then ends
        the job as ``_end_fill`` does, with no final check (third fix round A1)."""
        job = self._jobs().get(str(session_id))
        if job is None or job.status not in ("queued", "running"):
            return
        job.cancelled = True
        fill_ends.mark_stopped(job, StoppedBy.SESSION_LOST)  # a discard, or a session end (C1)
        job.error = job.error or "its session ended (the server discarded or closed it)"
        if job.task is not None and not job.task.done():
            loop = getattr(job.task, "get_loop", lambda: None)()
            if loop is not None:
                loop.call_soon_threadsafe(job.task.cancel)

    def queue_wait_s(self, job: FillJob) -> float:
        """Estimated wait behind the waiters ahead of the job's step."""
        slots = getattr(self, "slots", None)
        if slots is None:
            return 0.0
        cap = max(1, slots.capacity_now())
        ahead = job.queue_position if job.queue_position > 0 else 0
        return float(round(ahead * (job.timeout_s + STEP_OVERHEAD_S) / cap, 1))

    def fill_status(self, session_id: Any) -> Optional[Dict[str, Any]]:
        """The §3.2 body for the session's job, or None without one."""
        job = self.fill_job(session_id)
        if job is None:
            return None
        extra = getattr(self, "slots", None)
        return job.to_dict(
            self.queue_wait_s(job), extra.snapshot() if extra is not None else None
        )
    # --------------------------------------------------------------- runner
    async def _run_fill(self, job: FillJob, session: Any) -> None:
        session_ops.no_request()  # the job's operations are its own, helpers included (ISO-2)
        job.status, job.started_at = "running", time.time()
        slots = getattr(self, "slots", None)
        siblings: List[Tuple[Any, str]] = []
        failed: Optional[str] = None
        mine = outside = False
        try:
            if job.parallel > 1:
                siblings = await fill_stages.acquire_siblings(
                    self, job, session, getattr(job, "n_commands", -1))
            sessions = [session] + [s for s, _ in siblings]
            job.parallel = len(sessions)  # report the parallelism that actually ran (D5)
            await fill_stages.run_pass(self, job, job.results, sessions, slots, allow_split=True)
            if not job.cancelled and any(r.stage == fill_splits.STAGE_SPLIT for r in job.results):
                await self._run_split_pass(job, session, slots)
        except asyncio.CancelledError:  # a cancel closes the job; every untried row says why (J1)
            outside = _cancelled(job)
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.exception("fill job failed session=%s", job.session_id)
            try:
                await asyncio.to_thread(backend_waits.discard_if_poisoned, exc, session, self, "fill job")
            except asyncio.CancelledError:  # its own discard cancelled it on this await (FILL6-3)
                outside = _cancelled(job)
                raise
            failed = f"{type(exc).__name__}: {backend_waits.java_error_line(exc)}"
        finally:  # each helper once its own step has ended (audit F5), before any status (C2)
            mine = not job.ending  # nobody closes it yet: its own end (set before any await)
            if mine:
                job.ending = True
                job.stopping = job.cancelled or failed is not None  # a stop shows `stopping` (Q7)
            try:
                await fill_stages.release_siblings(self, siblings, fill_stages.job_wait_s(job))
            except asyncio.CancelledError:  # a discard during its own end (FILL5-6): close it
                if mine:  # here, as for an outside cancel, or its waiters wait their whole bound
                    job.cancelled, job.parked_reason, job.queue_position = True, None, -1
                    fill_ends.mark_stopped(job, StoppedBy.SESSION_LOST)
                    self._close_job(job, None, "the job stopped ({})")
                raise
            job.parked_reason, job.queue_position = None, -1
            if mine and outside:  # the same end as _end_fill's, with no load (FILL4-1, FILL4-5)
                self._close_job(job, None, "the job stopped ({})")
        if mine:
            await self._end_fill(job, session, failed)

    async def _end_fill(self, job: FillJob, session: Any, failed: Optional[str]) -> None:
        """The job's own end, once its steps and helpers have left: the final check of
        patched_text (A2), every row's reason, then the status (IR-61, G19, G30; C2). A cancel
        from outside during the check (a discard) ends it the same way, with no check (A1)."""
        if failed is None and (not job.cancelled or job.helper_lost):  # own session intact (A4)
            try:
                await fill_final.run(self, job, session)
            except asyncio.CancelledError:
                job.cancelled = True
                self._close_job(job, None, "the job stopped during its final check ({})")
                raise
        self._close_job(job, failed, "the job failed ({})" if failed else "the job stopped ({})")

    def _close_job(self, job: FillJob, failed: Optional[str], end: str) -> None:
        """The end with no await: the rows the final check did not settle (``fill_final.skip``,
        no load), every row's reason, then the status and ``ended``."""
        if failed is not None:
            job.error = failed
        if job.final_check is None:  # no check ran: say which end (A1) and why (C1)
            fill_final.skip(job, end.format(failed or job.error or "cancelled"),
                            CheckCause.JOB_ERROR if failed is not None else
                            fill_ends.check_cause(job.stopped_by) or CheckCause.SESSION_LOST)
        job.stopping = False
        if failed is not None:
            job.status = "error"
            fill_stages.close_rows(job, f"not tried: the job failed ({failed})")
        else:
            fill_stages.close_rows(job)
        _ended(job)

    async def _run_split_pass(self, job: FillJob, session: Any, slots: Any) -> None:
        """Second pass (2026-11-10): the split skeletons' leaves (fill_stages)."""
        await fill_stages.run_split_pass(self, job, session, slots, TargetResult)

    async def _run_step(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
        self,
        job: FillJob,
        target: SorryTarget,
        subgoal: int,
        session: Any,
        slots: Any,
        isar: bool = False,
    ) -> StepResult:
        def on_wait(position: int, reason: Optional[str]) -> None:
            job.queue_position = position
            if reason and not job.parked_reason:
                job.parked_reason, job.parked_since = reason, time.time()
            elif not reason:
                job.parked_reason = None

        took: List[bool] = []
        if fill_stages.past_deadline(job):  # no step starts after max_total_s (J12)
            return StepResult(subgoal, OUTCOME_SKIPPED, reason="max_total_s ran out before this step")

        async def take_slot() -> None:  # FILL-4: only once the session's lock is ours
            if slots is not None:
                await slots.acquire(parkable=True, on_wait=on_wait,
                                    deadline=job.created_at + job.max_total_s)
                took.append(True)
                if fill_stages.past_deadline(job):  # the lock wait used the rest (J12)
                    took.clear()
                    await slots.release()
                    raise SlotWaitExpired(None)

        kw = fill_checks.keep_kw(job)  # FILL2-10: the other facts resting on sorry are `del:`

        def call() -> Any:  # a proof it finds is checked in the same operation (FILL2-10)
            reply = (session.sledgehammer_at_command(target.host_index, subgoal, job.timeout_s, 1,
                                                     job.provers, isar=True, **kw) if isar else
                     session.sledgehammer_at_command(target.host_index, subgoal, job.timeout_s, 1, job.provers, **kw))
            return fill_checks.with_step_check(session, job, target, subgoal, reply, replacement_for, _classify_step)

        t0 = time.time()
        watch = fill_memory.Watch(self, job, session, "a fill job's sledgehammer step")  # B1
        try:  # the lock, then the slot; both held until the thread ends (SRV-26, FILL-4)
            fut: "asyncio.Future[Any]" = await session_ops.start_op(
                session, watch.op(lambda: run_with_memory_hooks(call, session, watch)),
                http_wait_at_s(job.timeout_s), take_slot)
            watch.attach(fut)  # a dead prover's memory error: the server-wide part runs (B1)
        except (SlotWaitExpired, SessionBusyError) as exc:
            # nothing ran and no slot is held (review ed2d751 B1): only this step is skipped
            job.parked_reason, job.queue_position = None, -1
            parked = getattr(exc, "parked_reason", None)
            where = f"parked ({parked})" if parked else "queued"
            return StepResult(subgoal, OUTCOME_SKIPPED, reason=(
                "session busy: another operation held it" if isinstance(exc, SessionBusyError)
                else f"max_total_s while {where}"))
        except BaseException:  # the slot was taken but nothing started (executor shut down)
            if took and slots is not None:
                await slots.release()
            raise
        job.parked_reason, job.queue_position = None, -1
        try:
            job.inflight = fut
            async with self.track_sledgehammer(session):
                # shield: cancelling the job task must not cancel the executor
                # future (the thread keeps running) — cancel_job waits on it and
                # the slot is released only when it completes (reviews B2, S2)
                await asyncio.shield(fut)
            reply, override = fut.result()
            job.peak_rss_bytes = max(job.peak_rss_bytes,
                                     int(getattr(session, "sledgehammer_peak_bytes", 0) or 0))
        finally:
            if fut is not None and not fut.done():
                # cancelled while the worker still runs the overlay (reviews
                # ebffafe S2, 260d78d S3): the slot stays taken and the ATP
                # attribution stays on the session until that process ends
                def _done_later(_f: Any, s: Any = slots, sess: Any = session) -> None:
                    clear = getattr(sess, "clear_sledgehammer_rss", None)
                    if clear is not None:
                        clear()
                    if s is not None:
                        asyncio.get_running_loop().create_task(s.release())
                    fill_results.late_step(job, target, subgoal, isar, _f)  # its proof counts (J1)

                fut.add_done_callback(_done_later)
            elif slots is not None:
                await slots.release()
        job.inflight = None  # cleared only after a normal completion: cancel_job waits on it
        ms = int((time.time() - t0) * 1000)
        if override:  # the job stops with an error, not as cancelled: nobody cancelled it (G19)
            own = str(getattr(session, "session_id", "")) == str(job.session_id)
            job.helper_lost = not own and (not job.cancelled or job.helper_lost)  # only a helper (A4)
            job.cancelled, job.error = True, fill_stages.lost_session_text(job, session, override) + (
                f"; it ran out of memory first ({watch.line.splitlines()[0][:300]})"
                if watch.died and watch.line else "")
            fill_ends.mark_stopped(job, StoppedBy.MEMORY_ERROR if watch.died else StoppedBy.SESSION_LOST)
            what = ("session poisoned (state unknown; discarded)"
                    if override == backend_waits.ERROR_KIND_SESSION_POISONED else "prover died")
            return StepResult(subgoal, SH_ERROR, lines=[f"{what} ({override})"], ms=ms)
        if (reply or {}).get("outdated"):  # not tried: no verdict, no goal count (IR-53)
            return StepResult(subgoal, OUTCOME_SKIPPED, ms=ms, reason=fill_stages.OUTDATED_REASON)
        step = fill_checks.judge_step(job, target, _classify_step(reply or {}), reply, isar)
        said = memory_suspension.memory_line([step.reason, *step.lines], self)
        if step.outcome == SH_ERROR and said is not None:  # suspends only at critical (A1)
            await memory_suspension.on_memory_error(self, "a fill job's sledgehammer step ran out "
                                                    f"of memory ({memory_suspension.matched(said)})")
        step.subgoal, step.ms = subgoal, ms
        step.subgoals = int((reply or {}).get("subgoals", -1))
        metrics.fill_steps_total.labels(step.outcome).inc()
        return step
