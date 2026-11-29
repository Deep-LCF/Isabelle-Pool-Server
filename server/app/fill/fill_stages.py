"""The staged fill: what happens to ONE ``sorry`` of a fill job.

Most leaves a sledgehammer closes are ``simp``/``linarith``/``blast``-class, each bought with a
30 s hammer; a failed leaf says nothing but ``none``; the one-liner rarely brings back a
structured Isar proof; and a false leaf looks like a hard one. The stages below answer each of
these in turn, cheapest first:

  probe   ``fill_probe_at_command``: the goal text, its shape, and a try0 pass
          (Isabelle's cheap closers, ``try0_s`` each). A try0 command closes
          every remaining goal, so it is the whole replacement -- no hammer.
          When try0 fails and ``nitpick_s`` > 0, nitpick runs on the subgoal:
          a ``genuine`` counterexample makes the target ``false`` and no
          hammer time is spent on it.
  hammer  sledgehammer per subgoal (``timeout_s`` each).
  isar    when the hammer found a proof the one-liner could not reconstruct
          (``needs_isar_retry``), one more run with ``isar_proofs = true``;
          a structured proof is accepted verbatim for a one-subgoal target.
  split   when everything failed and the goal's conclusion has a splittable
          shape (conjunction, universal, implication, equivalence, bounded
          universal), the sorry becomes ``apply (intro conjI impI allI ballI
          iffI)`` + K x ``subgoal sorry`` + ``done``; the job's second pass
          (``fill_sorries.FillJobs._run_split_pass``) attacks the K leaves.
          A split whose leaves all fail is reverted to the single sorry; one
          with some proved leaves is kept, so the model gets the finer
          skeleton and the verdict per leaf.

Everything here is pure or takes the pool's job registry (``FillJobs``) and the session as
parameters, so it is unit-testable with the fakes of tests/fill/test_fill_routes.py. The split
skeleton's helpers and the closing of a split row live in fill_splits.py.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple

from server.app.core.logging import get_logger
from server.app.errors import (
    PROVER_ENDED,
    BackendRunningTimeout,
    Retry,
    SessionPoisoned,
    State,
    StrictRefused,
)
from server.app.memory.timeout_facts import timeout_facts
from server.app.memory import memory_error, prover_records
from server.app.smallstep import session_ops
from server.app.fill import fill_memory
from server.app.sorry_check import fill_checks
from server.app.strict import strict_steps
from server.app.gateway.backend_waits import (
    POISONED_TEXT,
    discard_if_poisoned,
    fill_check_wait_s,
    probe_wait_s,
    read_wait_s,
    report_call_wait_s,
    reraise_poisoned,
    reset_wait_s,
)
from server.app.fill.fill_splits import (
    OUTCOME_FALSE,
    OUTCOME_SPLIT,
    STAGE_HAMMER,
    STAGE_ISAR,
    STAGE_SPLIT,
    STAGE_TRY0,
    close_split,
    finish_split,
    group_leaves,
    leaf_methods_by_split,
    mark_split,
    skeleton_spans,
    split_leaves,
    unsplit,
)
from server.app.fill.fill_cuts import cut_by, cut_why, past_deadline
from server.app.fill.fill_model import OUTCOME_PARTIAL, OUTCOME_SKIPPED, StepResult
from server.app.fill.fill_patch import build_patch, extract_targets, replacement_for
from server.app.fill.fill_ends import CheckCause
from server.app.memory.memory_hooks import run_with_memory_hooks
from server.app.core.budgets import fill_check_s, fill_probe_wait_s, http_wait_at_s
from server.app.automation.sledgehammer_results import SH_ERROR, SH_PROVED
from server.app.smallstep.unicode_normaliser import ascii_output

if TYPE_CHECKING:
    from server.app.fill.fill_sorries import FillJobs

logger = get_logger(__name__)


_RECONSTRUCTION_FAILED_RE = re.compile(
    r"reconstruction failed|preplay|could not be reconstructed|found a proof", re.I
)
_TRY_THIS_RE = re.compile(r"Try this:")


# ------------------------------------------------------------ pure helpers


def needs_isar_retry(lines: List[str]) -> bool:
    """A prover found a proof but no ``Try this:`` one-liner survived preplay:
    the only case where asking for a structured Isar proof can add anything.
    (A plain "No proof found" / "Timed out" is not retried.)"""
    rows = [str(l) for l in lines or []]
    if any(_TRY_THIS_RE.search(r) for r in rows):
        return False
    return any(_RECONSTRUCTION_FAILED_RE.search(r) for r in rows)


def nitpick_verdict(raw: Optional[str]) -> Tuple[str, str]:
    """``(outcome, text)`` from the probe's ``nitpick`` field: outcome is one
    of genuine / quasi_genuine / potential / none / unknown / error / '' ."""
    if not raw:
        return "", ""
    head, _, text = str(raw).partition(":")
    return head.strip(), text.strip()


# ------------------------------------------------------------- the stages

#: A target whose probe or step met an outdated snapshot: not tried.
OUTDATED_REASON = (
    "the document was still being updated (outdated snapshot); this sorry was "
    "not tried, retry the job"
)


async def probe_target(jobs: "FillJobs", job: Any, result: Any, session: Any) -> Dict[str, Any]:
    """Stage 1 on one target: the backend probe in the session's worker thread.
    Records goal / shape / split / nitpick on the result and returns the raw
    probe dict (``{}`` when probing is off or the backend declined)."""
    if (job.try0_s <= 0 and job.nitpick_s <= 0 and not job.split) or past_deadline(job):
        return {}  # past max_total_s: the hammer step says why it did not run
    t0 = time.time()

    def call() -> Any:  # a try0 proof is checked in the same operation
        return fill_checks.with_try0_check(
            session,
            result.target.host_index,
            session.fill_queries.fill_probe_at_command(
                result.target.host_index, 1, job.try0_s, job.nitpick_s
            ),
            job.timeout_s,
            try0_text,
        )

    watch = fill_memory.Watch(session)
    try:
        fut = await session_ops.start_op(  # one operation per session
            session,
            watch.op(lambda: run_with_memory_hooks(call, session, jobs.host), living=True),
            probe_wait_s() + job.try0_s + job.nitpick_s,
            check=deadline_check(job),
        )  # refused past the budget
        try:
            reply, override = await asyncio.shield(fut)
        except asyncio.CancelledError:  # the job was cancelled: a try0 proof still counts
            from server.app.fill.fill_results import late_probe  # noqa: PLC0415  (cycle)

            fut.add_done_callback(lambda f: late_probe(job, result, f))
            raise
    except PastDeadline:  # the lock wait used the rest: the hammer step says why it did not run
        return {}
    except PROVER_ENDED as exc:  # judged by the hooks; the discard ended the job
        fill_memory.met_end(job, session, exc)
        return _probe_not_run(result, fill_memory.ended_text(exc, "the probe"))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill probe failed index=%s: %s", result.target.index, exc)
        return _probe_not_run(result, str(exc))
    result.probe_ms = int((time.time() - t0) * 1000)
    if not override and watch.living is not None:  # Poly/ML's line: the row's memory error
        result.probe_store_line = watch.living.splitlines()[0][:300]
        _probe_not_run(result, f"its prover ran out of memory (Poly/ML: {result.probe_store_line})")
        return reply if isinstance(reply, dict) else {}  # a try0 proof Isabelle checked stands
    if not override and isinstance(reply, dict) and reply.get("outdated"):
        return reply  # run_target skips the target with OUTDATED_REASON
    if override or not isinstance(reply, dict) or not reply.get("ok"):
        why = override or str((reply or {}).get("error") or "no answer")
        return _probe_not_run(
            result, f"{why}; {prover_records.UNREAD_STORE}" if watch.unread else why
        )
    return read_probe(result, reply)


def read_probe(result: Any, reply: Dict[str, Any]) -> Dict[str, Any]:
    """Record what a probe saw on the row: goal, shape, split count, nitpick, subgoals."""
    result.goal = str(ascii_output(str(reply.get("goal") or "")))[:400]
    result.shape = str(reply.get("shape") or "atom")
    result.split_k = int(reply.get("split") or 1)
    verdict, text = nitpick_verdict(reply.get("nitpick"))
    if verdict:
        result.nitpick = verdict
        result.nitpick_text = str(ascii_output(text))
    if result.subgoals < 0:
        result.subgoals = int(reply.get("subgoals", -1))
    return reply


def try0_text(command: str) -> str:
    """The replacement a try0 command becomes (and the text its check replays)."""
    return str(ascii_output(str(command or ""))).strip()


def apply_try0(result: Any, reply: Dict[str, Any]) -> bool:
    """A try0 command closes every remaining goal of the host: it is the replacement, once its
    check finds that its own theorem rests on no sorry (refused, the next stages run and the
    row's reason says why). Returns True when the target is settled here."""
    cmd = try0_text(str(reply.get("try0") or ""))
    if not cmd:
        return False
    check = reply.get("check") if reply.get("check_text") == cmd else None
    why = fill_checks.judge(result, check, cmd, "try0")
    if why is not None:
        result.reason = why
        return False
    result.outcome, result.replacement, result.stage = SH_PROVED, cmd, STAGE_TRY0
    fill_checks.mark_proved(result)
    return True


def apply_nitpick(result: Any) -> bool:
    """A genuine (or quasi-genuine) counterexample settles the target as
    ``false``: the statement, not the proof, is wrong, and no hammer time is
    spent on it. ``potential`` is recorded as a hint only."""
    if result.nitpick in ("genuine", "quasi_genuine"):
        result.outcome, result.stage = OUTCOME_FALSE, "nitpick"
        result.reason = f"nitpick: {result.nitpick} counterexample" + (
            f" -- {result.nitpick_text}" if result.nitpick_text else ""
        )
        return True
    return False


# ------------------------------------------------------ the target runner


async def run_target(
    jobs: "FillJobs", job: Any, result: Any, session: Any, slots: Any, *, allow_split: bool = True
) -> None:
    """All stages for one target, in order: probe (try0, nitpick) -> hammer
    per subgoal (-> isar retry) -> split marking. ``jobs._run_step`` is the
    existing slot-bounded sledgehammer step."""
    reply = await probe_target(jobs, job, result, session)
    if job.cancelled:  # a try0 proof or a counterexample the probe found still counts, whoever
        if reply and not reply.get("outdated") and not apply_try0(result, reply):  # stops
            apply_nitpick(result)  # the job (a cancel, or the server's stop seen by this loop)
        return
    if reply.get("outdated"):  # not tried; a later job sees the settled document
        result.reason = OUTDATED_REASON
        return
    if reply and apply_try0(result, reply):
        return
    if result.probe_store_line:  # the probe's prover ran out of memory: this row's
        result.outcome, result.cut_by = SH_ERROR, CheckCause.MEMORY_ERROR  # error (it lives)
        result.reason = (
            f"the try0 and nitpick probe ran out of memory (Poly/ML: "
            f"{result.probe_store_line}); only this sorry was affected"
        )
        return
    if reply and apply_nitpick(result):
        return
    subgoal, methods, cut, cut_word = 1, [], None, None
    while True:
        if job.cancelled:
            return
        step = await jobs._run_step(job, result.target, subgoal, session, slots)  # noqa: SLF001
        if result.subgoals < 0:
            result.subgoals = step.subgoals
        memory = step.cut_by is CheckCause.MEMORY_ERROR  # its prover ran out: no more work on it
        if step.outcome != SH_PROVED and job.isar and not memory and needs_isar_retry(step.lines):
            # a prover found a proof the one-liner could not reconstruct: ask
            # once for a structured Isar proof (sledgehammer isar_proofs = true)
            retry = await jobs._run_step(job, result.target, subgoal, session, slots, isar=True)  # noqa: SLF001
            if retry.outcome == SH_PROVED:
                step = retry
                result.stage = STAGE_ISAR
            elif retry.cut_by is CheckCause.MEMORY_ERROR:  # the retry's own memory error
                step, memory = retry, True  # the row says it, and is not split
            elif retry.outcome == OUTCOME_SKIPPED and retry.reason:  # it never ran
                cut, cut_word = (
                    (
                        "a prover found a proof that did not reconstruct; the isar retry was not "
                        f"tried ({retry.reason})"
                    ),
                    retry.cut_by,
                )
        result.per_subgoal.append(step)
        if step.outcome != SH_PROVED:
            for i in range(subgoal + 1, max(result.subgoals, 0) + 1):
                result.per_subgoal.append(StepResult(i, OUTCOME_SKIPPED))
            result.outcome = step.outcome if subgoal == 1 else OUTCOME_PARTIAL
            if step.reason or cut:
                result.reason = cut or step.reason
            result.cut_by = cut_word if cut else step.cut_by  # the end that cut its work
            fill_checks.keep_rests_note(result)  # a refused proof stays named
            if (
                result.outcome not in (OUTCOME_PARTIAL, OUTCOME_SKIPPED)
                and allow_split  # never a
                and job.split
                and result.stage != STAGE_ISAR
                and cut is None  # skipped target,
                and not memory
            ):  # one whose isar retry was cut, nor a memory error
                mark_split(result)
            if result.stage is None:
                result.stage = STAGE_HAMMER
            return
        methods.append(step.method or "")
        if subgoal >= max(result.subgoals, 1):
            break
        subgoal += 1
    rep = replacement_for(max(result.subgoals, 1), methods)
    if rep is not None:
        base = job.text if allow_split else (job.pass2_text or job.text)  # a leaf: pass 2's
        _text, bad = build_patch(base, [result.target], {result.target.index: rep})
        if bad:
            rep = None
    last = result.per_subgoal[-1].checked if result.per_subgoal else None
    if rep is None:
        result.outcome, result.reason = OUTCOME_PARTIAL, "unpatchable"
    elif fill_checks.accept(
        result,
        rep,
        last,  # checked as this exact text
        "the isar retry" if result.stage == STAGE_ISAR else "sledgehammer",
    ):
        result.outcome, result.replacement = SH_PROVED, rep
    if result.stage is None:
        result.stage = STAGE_HAMMER


async def run_pass(
    jobs: "FillJobs",
    job: Any,
    results: List[Any],
    sessions: List[Any],
    slots: Any,
    *,
    allow_split: bool,
) -> None:
    """One pass over ``results`` with one worker per session (the primary and
    any siblings): targets are taken from a queue in document order, so a
    pass with one session is a sequential loop."""
    queue: "asyncio.Queue[Any]" = asyncio.Queue()
    for r in results:
        queue.put_nowait(r)

    async def worker(sess: Any) -> None:
        while not job.cancelled and time.time() - job.created_at <= job.max_total_s:
            try:
                r = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            if results is job.results:  # an index into the job's targets, never a leaf's
                job.current = max(job.current, results.index(r))
            await run_target(jobs, job, r, sess, slots, allow_split=allow_split)

    tasks = [asyncio.ensure_future(worker(s)) for s in sessions]
    try:
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:  # one worker failed, or the pass was cancelled: stop the others
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for t in done:
        exc = None if t.cancelled() else t.exception()
        if exc is not None:
            raise exc


async def acquire_siblings(
    jobs: "FillJobs", job: Any, session: Any, n_commands: int
) -> List[Tuple[Any, str]]:
    """Up to ``job.parallel - 1`` extra sessions with the same imports, each
    holding the job's text so command indices agree with the primary; a
    sibling whose load does not reproduce the command count is dropped.
    Bounded by the sledgehammer slots: a worker beyond the slot capacity
    would only wait. Returns ``[(session, lease_id)]``. Nothing starts after ``max_total_s``,
    and a helper's load gets only the time that is left: a helper acquired
    once the budget is spent goes back unloaded."""
    want = max(0, int(job.parallel) - 1)
    want = min(want, max(0, jobs.host.slots.max_slots - 1))
    out: List[Tuple[Any, str]] = []
    try:
        for _ in range(want):
            if past_deadline(job):
                break
            try:
                sib, _reused, lease = await jobs.host.acquire_session(
                    theories=list(getattr(session, "theories", None) or []),
                    field=getattr(session, "field", None),
                    reuse_dirty=False,
                )
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.info("fill: no sibling session (%s); continuing with %d", exc, 1 + len(out))
                break
            out.append((sib, lease))  # ours from here on: a cancel releases it too
            budget = min(job.load_timeout, job.created_at + job.max_total_s - time.time())

            def load(s: Any = sib, t: float = budget) -> Any:
                out, poisoned = run_with_memory_hooks(
                    lambda: s.load_document(job.text, None, None, t, True), s, jobs.host
                )
                if poisoned:
                    raise SessionPoisoned(POISONED_TEXT)  # the hooks discarded it
                return out

            try:
                if budget <= 0:
                    raise RuntimeError("max_total_s ran out before its load")
                await session_ops.run_op(sib, load, report_call_wait_s(budget))
                report = (getattr(sib, "last_chunk_report", None) or {}).get("report") or {}
                if len(report.get("commands") or []) != n_commands:
                    raise RuntimeError("sibling command count differs")
            except PROVER_ENDED as exc:  # its prover ended: the hooks discarded it; the job
                logger.info("fill: sibling %s lost (%s)", sib.session_id, exc)  # goes on without
                out.pop()  # it, and its end words stay the job's own
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.info("fill: sibling %s unusable (%s)", getattr(sib, "session_id", "?"), exc)
                out.pop()
                # a poisoned sibling leaves the pool instead of returning to it
                if not await asyncio.to_thread(
                    discard_if_poisoned, exc, sib, jobs.host, "fill sibling"
                ):
                    await release_siblings(jobs, [(sib, lease)], job_wait_s(job))
    except asyncio.CancelledError:
        await release_siblings(jobs, out, job_wait_s(job))
        raise
    return out


def job_wait_s(job: Any) -> float:
    """The longest one operation of this job may hold a session, which bounds a cancel's wait for
    it and a helper's release: a sledgehammer step, the try0/nitpick probe, a reload, or a first
    load, which resets the session, enters the theory, loads and seals (each counts, so a long
    ``try0_s`` or ``nitpick_s`` stays within the bound). It is reached only by an operation that
    hangs; a free session ends the wait."""
    first_load = (
        reset_wait_s()
        + report_call_wait_s(job.load_timeout)
        + 2 * read_wait_s(job.load_timeout, "enter_thy")
    )
    check = fill_check_wait_s(fill_check_s(job.timeout_s))  # a found proof's check, same operation
    return max(
        http_wait_at_s(job.timeout_s) + check,
        fill_probe_wait_s(job.try0_s, job.nitpick_s) + check,
        first_load,
    )


#: Helpers waiting for their operation to end before their release (strong references).
_LATE_RELEASES: Set["asyncio.Task[None]"] = set()


def _release_helper(jobs: "FillJobs", sib: Any, lease: str) -> None:
    try:
        jobs.host.release_session(sib.session_id, lease)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill: helper %s not released (%s)", getattr(sib, "session_id", "?"), exc)


async def _release_when_free(jobs: "FillJobs", sib: Any, lease: str) -> None:
    async with session_ops.op_lock(sib):  # the operation's thread has ended
        pass
    _release_helper(jobs, sib, lease)  # no await in between: nothing else takes the session


async def release_siblings(
    jobs: "FillJobs", siblings: List[Tuple[Any, str]], wait_s: float
) -> None:
    """Hand a parallel job's helper sessions back once each one's operation has ended (at most
    ``wait_s`` each: a release that meets a running step fails, and the helper would stay leased
    until ISABELLE_MAX_LEASE_AGE). A helper whose operation outlasts the wait is released later,
    by a task that waits for its lock; it is never closed, since a close refuses a busy session
    too."""
    for sib, lease in siblings:
        if await session_ops.wait_free(sib, wait_s):
            _release_helper(jobs, sib, lease)
            continue
        task = asyncio.ensure_future(_release_when_free(jobs, sib, lease))
        _LATE_RELEASES.add(task)
        task.add_done_callback(_LATE_RELEASES.discard)


def new_leaf_targets(commands: List[Dict[str, Any]]) -> List[Any]:
    """The second pass's targets: the sorries whose host is a ``subgoal``
    command, i.e. the leaves the split skeletons introduced."""
    return [t for t in extract_targets(commands) if t.host_kind == "subgoal"]


def stage_counts(results: List[Any]) -> Dict[str, int]:
    """How many targets each stage settled (proved by try0 / sledgehammer /
    isar, split with leaves proved, found false) and how many stay open."""
    c: Dict[str, int] = {}
    for r in results:
        settled = r.outcome in (SH_PROVED, OUTCOME_SPLIT, OUTCOME_FALSE)
        key = (r.stage or "open") if settled else "open"
        c[key] = c.get(key, 0) + 1
    return c


async def run_split_pass(
    jobs: "FillJobs", job: Any, session: Any, slots: Any, result_cls: Any
) -> None:
    """Load the submitted text with only the split skeletons in (every other target keeps its
    `sorry`, as in pass 1, so no leaf rests on another row's proof), attack the skeletons' leaves
    with try0 and the hammer (no further split), then close out each split target: kept with its
    proved leaves, or reverted. Nothing starts after ``max_total_s``: a split whose leaves were
    not tried is the hammer's verdict."""
    if past_deadline(job):
        _unsplit_all(job)
        return
    patched, bad = job.split_pass_text()
    watch = fill_memory.Watch(session)
    reload = reload_call(jobs, job, session, patched, watch)  # a memory error resets it

    job.split_started = True  # the status says pass 2 from here: the document changes
    try:
        fut = await session_ops.start_op(
            session, reload, report_call_wait_s(job.load_timeout), check=deadline_check(job)
        )  # once the session is ours
        _result, override = await asyncio.shield(fut)
    except PastDeadline:
        job.split_started = False  # nothing was loaded
        _unsplit_all(job)
        return
    except PROVER_ENDED as exc:  # judged by the hooks; the discard ended the job
        memory = fill_memory.met_end(job, session, exc)
        _end_split_pass(
            job,
            fill_memory.ended_text(exc, "the reload"),
            CheckCause.MEMORY_ERROR if memory else CheckCause.SESSION_LOST,
        )
        return
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)  # the job's handler discards the session
        why = (
            "; ".join(exc.findings)
            if isinstance(exc, StrictRefused)
            else f"the reload failed ({(str(exc).splitlines() or [type(exc).__name__])[0]})"
        )
        logger.warning("fill split pass: %s; splits reverted", why)
        _end_split_pass(job, why, CheckCause.LOAD_FAILED)
        return
    report = (getattr(session, "last_chunk_report", None) or {}).get("report") or {}
    if override or watch.living is not None or report.get("timed_out"):  # the pass ends
        if watch.living is not None:
            why = (
                f"the reload ran out of memory ({watch.living.splitlines()[0][:300]}); the "
                "document was reset"
            )
        elif override:
            why = f"the reload lost the session ({override})"
        else:  # its leaves would come from a report whose edit the backend discarded
            why = f"the reload timed out (load_timeout {job.load_timeout:g} s)"
        why = f"{why}; {prover_records.UNREAD_STORE}" if watch.unread else why
        facts: Dict[str, Any] = {"memory_record": "unreadable"} if watch.unread else {}
        if report.get("timed_out") and watch.living is None and not override:
            facts.update(await timeout_facts(jobs.host, session, Retry.LARGER_TIMEOUT.value))
        _end_split_pass(
            job,
            why,
            CheckCause.MEMORY_ERROR
            if watch.living is not None
            else CheckCause.SESSION_LOST
            if override
            else CheckCause.LOAD_FAILED,
            facts,
        )
        return
    job.document_text = patched
    spans = skeleton_spans(job, bad)  # each split's own leaves, by line
    leaves = split_leaves(new_leaf_targets(report.get("commands") or []), spans)
    job.leaf_results = [result_cls(target=t) for t in leaves]
    job.pass2_text = patched  # leaf patches are located here; job.text stays the submitted
    splits = [r for r in job.results if r.stage == STAGE_SPLIT]
    job.leaves_by_split = group_leaves(splits, job.leaf_results, spans)  # reported per split
    await run_pass(jobs, job, job.leaf_results, [session], slots, allow_split=False)
    grouped, cut = leaf_methods_by_split(splits, job.leaf_results, spans), cut_why(job)
    for r in splits:  # not one leaf tried: the hammer's verdict; some: says why
        close_split(
            r,
            job.leaves_by_split.get(r.target.index, []),
            grouped.get(r.target.index, []),
            cut,
            cut_by(job),
        )
    job.splits_closed = True


def reload_call(
    jobs: "FillJobs", job: Any, session: Any, text: str, watch: Optional[fill_memory.Watch] = None
) -> Callable[[], Any]:
    """The operation that loads ``text`` in the job's own session: the split pass's reload and the
    final check's load. In the strict mode the load is checked as the fill input was: a door
    finding, an oracle, a failed proof, a check that could not run or a timeout resets the document
    and raises ``StrictRefused`` saying so; a timed-out load is discarded, never kept.
    ``watch``: a load that ran out of memory (its prover alive) resets the document and says so in
    ``watch.living`` (``load_undone``), read before the strict check (a starved load's walk cannot
    run, and the memory error would read as a strict finding). A prover found dead is the hooks'
    (their judged answer)."""

    def load() -> Any:
        began = time.time()
        try:
            out = run_with_memory_hooks(
                lambda: session.load_document(text, None, None, job.load_timeout, True),
                session,
                jobs.host,
            )
        except BackendRunningTimeout as exc:  # strict: discarded, never kept unchecked
            strict_steps.ran_unchecked(session, exc)
        rep = (getattr(session, "last_chunk_report", None) or {}).get("report") or {}
        if watch is not None:
            got = memory_error.load_undone(session, out, rep, since=began)
            watch.unread = watch.unread or got.unread
            if got.line is not None:  # reset: no strict walk on it; the caller reads it
                watch.living = got.line
                return out
        if out[1] is None and strict_steps.strict():  # checked as the fill input was
            try:
                v = strict_steps.check_document(
                    session,
                    ok=bool(getattr(out[0], "success", False)),
                    timed_out=bool(rep.get("timed_out")),
                )
            except StrictRefused as exc:  # a door finding: refused, and the document reset
                raise StrictRefused(
                    [
                        f"the strict check refused the reload ({'; '.join(exc.findings)}); "
                        "the document was reset"
                    ],
                    State.RESET,
                ) from None
            if v.error:  # an oracle, a failed proof, a check that could not run or a timeout:
                raise StrictRefused([v.error], State.RESET)  # each reset the document, and says so
        return out

    return load


def _end_split_pass(
    job: Any, why: str, by: CheckCause, facts: Optional[Dict[str, Any]] = None
) -> None:
    """The split reload failed or lost its session: the document is reset or not known, every
    split reverts with its leaves never tried (``by`` cut them: the rows' ``cut_by``), and the
    job ends ``error`` saying why. ``split_end`` says the same as fields, with ``facts``
    (a timed-out reload's memory facts, an unread memory record)."""
    job.split_end = {"cause": by.value, "reason": why, **(facts or {})}
    job.document_text = None
    for r in job.results:
        if r.stage == STAGE_SPLIT:
            finish_split(r, [], why)
            r.cut_by = by
    job.error, job.splits_closed = f"split pass: {why}; the splits were reverted", True


def _unsplit_all(job: Any) -> None:
    for r in job.results:
        if r.stage == STAGE_SPLIT:
            unsplit(r)
    job.splits_closed = True


class PastDeadline(Exception):
    """``max_total_s`` ran out while an operation of the job waited for its session."""


def deadline_check(job: Any) -> Callable[[], None]:
    """``session_ops.start_op``'s ``check``: refuse to start once ``max_total_s`` has run out (the
    probe and the reload, as ``take_slot`` does for a step)."""

    def check() -> None:
        if past_deadline(job):
            raise PastDeadline()

    return check


def _probe_not_run(result: Any, why: str) -> Dict[str, Any]:
    """The try0/nitpick probe gave no answer: the row says so, so a missing try0 or nitpick
    verdict is not read as "none"."""
    result.nitpick, result.nitpick_text = (
        "not_run",
        f"the try0 and nitpick probe did not run ({why})",
    )
    return {}


def lost_session_text(job: Any, session: Any, what: str, gateway_end: bool = False) -> str:
    """Why a fill job stopped when a session under it was discarded:
    ``what`` ended it (the judge's why, or the state that became unknown); ``gateway_end``: the
    gateway's end, which ended every session on it, the job's own one too."""
    if str(getattr(session, "session_id", "")) == str(job.session_id):
        return (
            f"the job's session was discarded: {what}; the results so far are kept, the rest "
            "was not tried: open a new session to fill the rest"
        )
    if gateway_end:
        return (
            f"a helper session (parallel > 1) was discarded: {what}; the rest was not tried: "
            "open a new session to fill the rest"
        )
    return (
        f"a helper session (parallel > 1) was discarded: {what}; your own session is intact; "
        "the rest was not tried: submit again (parallel=1 uses no helpers)"
    )
