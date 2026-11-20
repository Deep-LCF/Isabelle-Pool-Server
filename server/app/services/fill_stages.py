"""The staged fill (2026-11-10): what happens to ONE ``sorry`` of a fill job.

Pass 1 of the nearAI_Isabelle IMO 2026 experiment (six problems, 1 393 sorries
tried) showed what the one-stage filler could and could not do: 73 % closed
overall, above 90 % on well-stated leaves, and of the leaves it closed most
were ``simp``/``linarith``/``blast``-class, each bought with a 30 s
sledgehammer; a failed leaf reported nothing but ``none``; no structured Isar
proof came back in 921 fills; and the model could not tell a false leaf from
a hard one. The stages below answer each of these in turn, cheapest first:

  probe   ``fill_probe_at_command``: the goal text, its shape, and a try0 pass
          (Isabelle's cheap closers, ``try0_s`` each). A try0 command closes
          every remaining goal, so it is the whole replacement -- no hammer.
          When try0 fails and ``nitpick_s`` > 0, nitpick runs on the subgoal:
          a ``genuine`` counterexample makes the target ``false`` and no
          hammer time is spent on it.
  hammer  sledgehammer per subgoal, as before (``timeout_s`` each).
  isar    when the hammer found a proof the one-liner could not reconstruct
          (``needs_isar_retry``), one more run with ``isar_proofs = true``;
          a structured proof is accepted verbatim for a one-subgoal target.
  split   when everything failed and the goal's conclusion has a splittable
          shape (conjunction, universal, implication, equivalence, bounded
          universal), the sorry becomes ``apply (intro conjI impI allI ballI
          iffI)`` + K x ``subgoal sorry`` + ``done``; the job's second pass
          (``fill_sorries.FillJobMixin._run_split_pass``) attacks the K leaves.
          A split whose leaves all fail is reverted to the single sorry; one
          with some proved leaves is kept, so the model gets the finer
          skeleton and the verdict per leaf.

Everything here is pure or takes the manager/session as parameters, so it is
unit-testable with the fakes of tests/test_fill_routes.py. The module exists
because fill_sorries.py sits at the repository's 600-line cap.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from server.app.core.logging import get_logger
from server.app.errors import BackendRunningTimeout, State, StrictRefused
from server.app.services import session_ops, strict_steps
from server.app.services.backend_waits import (
    discard_if_poisoned, probe_wait_s, read_wait_s, report_call_wait_s, reraise_poisoned, reset_wait_s)
from server.app.services.memory_hooks import run_with_memory_hooks
from server.app.services.sledgehammer_budget import fill_probe_wait_s, http_wait_at_s
from server.app.services.success_checker import SH_PROVED
from server.app.services.unicode_normaliser import ascii_output

logger = get_logger(__name__)

STAGE_TRY0 = "try0"
STAGE_HAMMER = "sledgehammer"
STAGE_ISAR = "isar"
STAGE_SPLIT = "split"
OUTCOME_FALSE = "false"           # nitpick found a genuine counterexample
OUTCOME_SPLIT = "split"           # replaced by a split skeleton with some leaves proved

SPLIT_SHAPES = ("conj", "all", "imp", "iff", "ball")
SPLIT_INTRO = "apply (intro conjI impI allI ballI iffI)"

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


def is_isar_proof(method: Optional[str]) -> bool:
    return bool(method) and str(method).lstrip().startswith("proof")


def nitpick_verdict(raw: Optional[str]) -> Tuple[str, str]:
    """``(outcome, text)`` from the probe's ``nitpick`` field: outcome is one
    of genuine / quasi_genuine / potential / none / unknown / error / '' ."""
    if not raw:
        return "", ""
    head, _, text = str(raw).partition(":")
    return head.strip(), text.strip()


def split_skeleton(k: int) -> str:
    """The replacement for a sorry whose conclusion splits into ``k`` leaves:
    the intro step, one ``subgoal sorry`` per leaf, ``done``. Each leaf is a
    new sorry the second pass attacks; its host command is the ``subgoal``."""
    k = max(1, int(k))
    return "\n".join([SPLIT_INTRO] + ["subgoal sorry"] * k + ["done"])


def split_with_leaves(k: int, methods: List[Optional[str]]) -> str:
    """The split skeleton with the proved leaves closed: ``subgoal`` followed by the leaf's
    proof, whatever its form (``by …``, ``using … by …``, an ``apply … done`` chain or an Isar
    ``proof … qed``; continuation lines indented), ``subgoal sorry`` for the rest. ``methods``
    is in leaf order and has ``k`` entries. Until audit F3 only ``by`` and ``using`` proofs
    were written, so a leaf proved otherwise counted as proved and stayed ``sorry``."""
    rows = [SPLIT_INTRO]
    for i in range(max(1, int(k))):
        m = str(methods[i] or "").strip() if i < len(methods) else ""
        lines = m.split("\n") if m else ["sorry"]
        rows.append("\n".join([f"subgoal {lines[0]}"] + [f"  {ln}" for ln in lines[1:]]))
    rows.append("done")
    return "\n".join(rows)


def skeleton_spans(job: Any, bad: List[int]) -> Dict[int, Tuple[int, int]]:
    """Where each split skeleton's leaves lie in the second pass's text (``job.patched_text()``):
    ``{split target index: (first line, last line)}``, 1-based. A replacement moves every
    target after it (document order) down by the lines it adds (audit F4). A skeleton's ``subgoal``
    lines are the ones after the split ``sorry``'s own line, up to its ``done``: the text's own
    ``subgoal sorry`` on that line (one-line apply style) is not a leaf (re-audit G4)."""
    reps = {r.target.index: r.replacement for r in job.results if r.replacement}
    splits = {r.target.index for r in job.results if r.stage == STAGE_SPLIT}
    spans: Dict[int, Tuple[int, int]] = {}
    shift = 0
    for t in sorted(job.targets, key=lambda x: (x.line, x.col)):
        rep = reps.get(t.index)
        if rep is None or t.index in bad:
            continue
        added = rep.count("\n")
        if t.index in splits:
            spans[t.index] = (t.line + shift + 1, t.line + shift + added - 1)
        shift += added
    return spans


def split_leaves(leaves: List[Any], spans: Dict[int, Tuple[int, int]]) -> List[Any]:
    """The second pass's targets: the ``subgoal`` sorries inside a split skeleton. The text's
    own ``subgoal sorry`` lines (first-pass targets) are not leaves (audit F4)."""
    return [t for t in leaves if any(a <= t.line <= b for a, b in spans.values())]


def leaf_methods_by_split(
    split_results: List[Any], leaf_results: List[Any], spans: Dict[int, Tuple[int, int]]
) -> Dict[int, List[Optional[str]]]:
    """Each split target's leaf methods, from the leaves inside its own skeleton (``spans``),
    in leaf order and padded to its K. Returns ``{split target index: [method or None] * K}``.
    Until audit F4 the leaves were dealt out by count, so a text's own ``subgoal sorry`` lines
    took a split's results."""
    out: Dict[int, List[Optional[str]]] = {}
    for sr in split_results:
        k = max(1, int(getattr(sr, "split_k", 1) or 1))
        chunk = group_leaves([sr], leaf_results, spans)[sr.target.index]
        out[sr.target.index] = [
            (lr.replacement if lr.outcome == SH_PROVED else None) for lr in chunk
        ] + [None] * (k - len(chunk))
    return out


def group_leaves(split_results: List[Any], leaf_results: List[Any],
                 spans: Dict[int, Tuple[int, int]]) -> Dict[int, List[Any]]:
    """Each split target's own leaf results, by line (``spans``), in leaf order, at most K."""
    out: Dict[int, List[Any]] = {}
    for sr in split_results:
        k = max(1, int(getattr(sr, "split_k", 1) or 1))
        first, last = spans.get(sr.target.index, (0, -1))
        out[sr.target.index] = [lr for lr in leaf_results if first <= lr.target.line <= last][:k]
    return out


# ------------------------------------------------------------- the stages

#: A target whose probe or step met an outdated snapshot (round 3 review IR-53): not tried.
OUTDATED_REASON = ("the document was still being updated (outdated snapshot); this sorry was "
                   "not tried, retry the job")


async def probe_target(manager: Any, job: Any, result: Any, session: Any) -> Dict[str, Any]:
    """Stage 1 on one target: the backend probe in the session's worker thread.
    Records goal / shape / split / nitpick on the result and returns the raw
    probe dict (``{}`` when probing is off or the backend declined)."""
    if (job.try0_s <= 0 and job.nitpick_s <= 0 and not job.split) or past_deadline(job):
        return {}  # past max_total_s: the hammer step says why it did not run (J12)
    t0 = time.time()

    def call() -> Any:
        return session.fill_probe_at_command(
            result.target.host_index, 1, job.try0_s, job.nitpick_s
        )

    try:
        fut = await session_ops.start_op(  # one operation per session (SRV-26)
            session, lambda: run_with_memory_hooks(call, session, manager),
            probe_wait_s() + job.try0_s + job.nitpick_s)
        try:
            reply, override = await asyncio.shield(fut)
        except asyncio.CancelledError:  # the job was cancelled: a try0 proof still counts (J1)
            from server.app.services.fill_results import late_probe  # noqa: PLC0415  (cycle)
            fut.add_done_callback(lambda f: late_probe(job, result, f))
            raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill probe failed index=%s: %s", result.target.index, exc)
        return _probe_not_run(result, str(exc))
    result.probe_ms = int((time.time() - t0) * 1000)
    if not override and isinstance(reply, dict) and reply.get("outdated"):
        return reply  # run_target skips the target with OUTDATED_REASON (IR-53)
    if override or not isinstance(reply, dict) or not reply.get("ok"):
        return _probe_not_run(result, override or str((reply or {}).get("error") or "no answer"))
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


def apply_try0(result: Any, reply: Dict[str, Any]) -> bool:
    """A try0 command closes every remaining goal of the host: it is the
    replacement. Returns True when the target is settled here."""
    cmd = str(ascii_output(str(reply.get("try0") or ""))).strip()
    if not cmd:
        return False
    result.outcome, result.replacement, result.stage = SH_PROVED, cmd, STAGE_TRY0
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


def mark_split(result: Any) -> bool:
    """After the hammer failed: turn a splittable conclusion into the split
    skeleton for the second pass. Returns True when the target was split."""
    if result.shape not in SPLIT_SHAPES or result.split_k < 2:
        return False
    if result.subgoals > 1:
        return False  # the intro step would act on several goals at once; keep it simple
    result.stage = STAGE_SPLIT
    result.outcome, result.replacement = OUTCOME_SPLIT, split_skeleton(result.split_k)
    result.reason = f"split into {result.split_k} leaves for a second pass"
    return True


def finish_split(result: Any, leaf_methods: List[Optional[str]], first_fail_reason: Optional[str]) -> None:
    """Close out a split target once its leaves were attacked: keep the
    skeleton when at least one leaf was proved (the model gets a finer
    skeleton and a verdict per leaf), revert to the single sorry otherwise."""
    proved = sum(1 for m in leaf_methods if m)
    result.split_proved = proved
    if proved == 0:
        result.outcome, result.replacement = "none", None
        result.reason = f"split into {result.split_k} leaves, none proved" + (
            f" ({first_fail_reason})" if first_fail_reason else ""
        )
        return
    result.replacement = split_with_leaves(result.split_k, leaf_methods)
    result.outcome = SH_PROVED if proved == result.split_k else OUTCOME_SPLIT
    result.reason = f"split into {result.split_k} leaves, {proved} proved"


# ------------------------------------------------------ the target runner


async def run_target(manager: Any, job: Any, result: Any, session: Any, slots: Any,
                     *, allow_split: bool = True) -> None:
    """All stages for one target, in order: probe (try0, nitpick) -> hammer
    per subgoal (-> isar retry) -> split marking. ``manager._run_step`` is the
    existing slot-bounded sledgehammer step."""
    reply = await probe_target(manager, job, result, session)
    if job.cancelled:
        return
    if reply.get("outdated"):  # not tried; a later job sees the settled document (IR-53)
        result.reason = OUTDATED_REASON
        return
    if reply and apply_try0(result, reply):
        return
    if reply and apply_nitpick(result):
        return
    subgoal, methods = 1, []
    while True:
        if job.cancelled:
            return
        step = await manager._run_step(job, result.target, subgoal, session, slots)  # noqa: SLF001
        if result.subgoals < 0:
            result.subgoals = step.subgoals
        if step.outcome != SH_PROVED and job.isar and needs_isar_retry(step.lines):
            # a prover found a proof the one-liner could not reconstruct: ask
            # once for a structured Isar proof (sledgehammer isar_proofs = true)
            retry = await manager._run_step(job, result.target, subgoal, session, slots, isar=True)  # noqa: SLF001
            if retry.outcome == SH_PROVED:
                step = retry
                result.stage = STAGE_ISAR
        result.per_subgoal.append(step)
        if step.outcome != SH_PROVED:
            from server.app.services.fill_sorries import OUTCOME_PARTIAL, OUTCOME_SKIPPED, StepResult  # noqa: PLC0415
            for i in range(subgoal + 1, max(result.subgoals, 0) + 1):
                result.per_subgoal.append(StepResult(i, OUTCOME_SKIPPED))
            result.outcome = step.outcome if subgoal == 1 else OUTCOME_PARTIAL
            if step.reason:
                result.reason = step.reason
            if (result.outcome not in (OUTCOME_PARTIAL, OUTCOME_SKIPPED) and allow_split  # never a
                    and job.split and result.stage != STAGE_ISAR):  # skipped target (J2)
                mark_split(result)
            if result.stage is None:
                result.stage = STAGE_HAMMER
            return
        methods.append(step.method or "")
        if subgoal >= max(result.subgoals, 1):
            break
        subgoal += 1
    from server.app.services.fill_sorries import OUTCOME_PARTIAL, build_patch, replacement_for  # noqa: PLC0415
    rep = replacement_for(max(result.subgoals, 1), methods)
    if rep is not None:
        base = job.text if allow_split else (job.pass2_text or job.text)  # a leaf: pass 2's (J3)
        _text, bad = build_patch(base, [result.target], {result.target.index: rep})
        if bad:
            rep = None
    if rep is None:
        result.outcome, result.reason = OUTCOME_PARTIAL, "unpatchable"
    else:
        result.outcome, result.replacement = SH_PROVED, rep
    if result.stage is None:
        result.stage = STAGE_HAMMER


async def run_pass(manager: Any, job: Any, results: List[Any], sessions: List[Any], slots: Any,
                   *, allow_split: bool) -> None:
    """One pass over ``results`` with one worker per session (the primary and
    any siblings): targets are taken from a queue in document order, so a
    pass with one session is exactly the old sequential loop."""
    queue: "asyncio.Queue[Any]" = asyncio.Queue()
    for r in results:
        queue.put_nowait(r)

    async def worker(sess: Any) -> None:
        while not job.cancelled and time.time() - job.created_at <= job.max_total_s:
            try:
                r = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            if results is job.results:  # an index into the job's targets, never a leaf's (J4)
                job.current = max(job.current, results.index(r))
            await run_target(manager, job, r, sess, slots, allow_split=allow_split)

    tasks = [asyncio.ensure_future(worker(s)) for s in sessions]
    try:
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:  # one worker failed, or the pass was cancelled: stop the others (audit F5)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for t in done:
        exc = None if t.cancelled() else t.exception()
        if exc is not None:
            raise exc


async def acquire_siblings(manager: Any, job: Any, session: Any, n_commands: int) -> List[Tuple[Any, str]]:
    """Up to ``job.parallel - 1`` extra sessions with the same imports, each
    holding the job's text so command indices agree with the primary; a
    sibling whose load does not reproduce the command count is dropped.
    Bounded by the sledgehammer slots: a worker beyond the slot capacity
    would only wait. Returns ``[(session, lease_id)]``."""
    want = max(0, int(job.parallel) - 1)
    slots = getattr(manager, "slots", None)
    if slots is not None:
        want = min(want, max(0, slots.capacity_now() - 1))
    out: List[Tuple[Any, str]] = []
    try:
        for _ in range(want):
            try:
                sib, _reused, lease = await manager.acquire_session(
                    theories=list(getattr(session, "theories", None) or []),
                    field=getattr(session, "field", None), reuse_dirty=False)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.info("fill: no sibling session (%s); continuing with %d", exc, 1 + len(out))
                break
            out.append((sib, lease))  # ours from here on: a cancel releases it too (audit F5)

            def load(s: Any = sib) -> Any:
                return s.load_document(job.text, None, None, job.load_timeout, True)

            try:
                await session_ops.run_op(sib, load, report_call_wait_s(job.load_timeout))
                report = (getattr(sib, "last_chunk_report", None) or {}).get("report") or {}
                if len(report.get("commands") or []) != n_commands:
                    raise RuntimeError("sibling command count differs")
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.info("fill: sibling %s unusable (%s)", getattr(sib, "session_id", "?"), exc)
                out.pop()
                # a poisoned sibling leaves the pool instead of returning to it (SRV-28)
                if not await asyncio.to_thread(discard_if_poisoned, exc, sib, manager, "fill sibling"):
                    await release_siblings(manager, [(sib, lease)], job_wait_s(job))
    except asyncio.CancelledError:
        await release_siblings(manager, out, job_wait_s(job))
        raise
    return out


def job_wait_s(job: Any) -> float:
    """The longest one operation of this job may hold a session, which bounds a cancel's wait for
    it (audit F11) and a helper's release (F5): a sledgehammer step, the try0/nitpick probe, a
    reload, or a first load, which resets the session, enters the theory, loads and seals
    (re-audit G3: the probe and the reset were left out, so try0_s 30 and nitpick_s 60 outlasted
    the bound). It is reached only by an operation that hangs; a free session ends the wait."""
    first_load = (reset_wait_s() + report_call_wait_s(job.load_timeout)
                  + 2 * read_wait_s(job.load_timeout, "enter_thy"))
    return max(http_wait_at_s(job.timeout_s), fill_probe_wait_s(job.try0_s, job.nitpick_s), first_load)


#: Helpers waiting for their operation to end before their release (strong references).
_LATE_RELEASES: Set["asyncio.Task[None]"] = set()


def _release_helper(manager: Any, sib: Any, lease: str) -> None:
    try:
        manager.release_session(sib.session_id, lease)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("fill: helper %s not released (%s)", getattr(sib, "session_id", "?"), exc)


async def _release_when_free(manager: Any, sib: Any, lease: str) -> None:
    async with session_ops.op_lock(sib):  # the operation's thread has ended
        pass
    _release_helper(manager, sib, lease)  # no await in between: nothing else takes the session


async def release_siblings(manager: Any, siblings: List[Tuple[Any, str]], wait_s: float) -> None:
    """Hand a parallel job's helper sessions back once each one's operation has ended (at most
    ``wait_s`` each; audit F5: the release met a running step and its error was swallowed, so
    the helper stayed leased until ISABELLE_MAX_LEASE_AGE). A helper whose operation outlasts
    the wait is released later, by a task that waits for its lock; it is never closed, since a
    close refuses a busy session too (re-audit G3)."""
    for sib, lease in siblings:
        if await session_ops.wait_free(sib, wait_s):
            _release_helper(manager, sib, lease)
            continue
        task = asyncio.ensure_future(_release_when_free(manager, sib, lease))
        _LATE_RELEASES.add(task)
        task.add_done_callback(_LATE_RELEASES.discard)


def new_leaf_targets(commands: List[Dict[str, Any]]) -> List[Any]:
    """The second pass's targets: the sorries whose host is a ``subgoal``
    command, i.e. the leaves the split skeletons introduced."""
    from server.app.services.fill_sorries import extract_targets  # noqa: PLC0415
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


async def run_split_pass(manager: Any, job: Any, session: Any, slots: Any, result_cls: Any) -> None:
    """Load the pass-1 patch (proved replacements plus split skeletons), attack
    the skeletons' leaves with try0 and the hammer (no further split), then
    close out each split target: kept with its proved leaves, or reverted. Nothing starts after
    ``max_total_s`` (verify J12): a split whose leaves were not tried is the hammer's verdict."""
    if past_deadline(job):
        for r in job.results:
            if r.stage == STAGE_SPLIT:
                unsplit(r)
        return
    patched, bad = job.patched_text()

    def load() -> Any:
        try:
            out = run_with_memory_hooks(
                lambda: session.load_document(patched, None, None, job.load_timeout, True),
                session, manager)
        except BackendRunningTimeout as exc:  # strict: discarded, never kept unchecked (IR-48)
            strict_steps.ran_unchecked(session, exc)
        if out[1] is None and strict_steps.strict():  # checked as the fill input was (IR-47)
            rep = (getattr(session, "last_chunk_report", None) or {}).get("report") or {}
            try:
                v = strict_steps.check_document(session, ok=bool(getattr(out[0], "success", False)),
                                                timed_out=bool(rep.get("timed_out")))
            except StrictRefused as exc:  # a door finding: refused, and the document reset (Q1)
                raise StrictRefused([f"the strict check refused the reload ({'; '.join(exc.findings)}); "
                                     "the document was reset"], State.RESET) from None
            if v.error:  # an oracle, a failed proof, a check that could not run or a timeout:
                raise StrictRefused([v.error], State.RESET)  # each reset the document, and says so
        return out

    try:
        await session_ops.run_op(session, load, report_call_wait_s(job.load_timeout))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)  # the job's handler discards the session
        why = "; ".join(exc.findings) if isinstance(exc, StrictRefused) else \
            f"the reload failed ({(str(exc).splitlines() or [type(exc).__name__])[0]})"
        logger.warning("fill split pass: %s; splits reverted", why)
        for r in job.results:
            if r.stage == STAGE_SPLIT:
                finish_split(r, [], why)
        job.error = f"split pass: {why}; the splits were reverted"  # the job ends `error` (IR-61)
        return
    report = (getattr(session, "last_chunk_report", None) or {}).get("report") or {}
    spans = skeleton_spans(job, bad)  # each split's own leaves, by line (audit F4)
    leaves = split_leaves(new_leaf_targets(report.get("commands") or []), spans)
    job.leaf_results = [result_cls(target=t) for t in leaves]
    job.pass2_text = patched  # leaf patches are located here; job.text stays the submitted (J3)
    splits = [r for r in job.results if r.stage == STAGE_SPLIT]
    job.leaves_by_split = group_leaves(splits, job.leaf_results, spans)  # reported per split (J4)
    await run_pass(manager, job, job.leaf_results, [session], slots, allow_split=False)
    grouped = leaf_methods_by_split(splits, job.leaf_results, spans)
    for r in splits:
        mine = job.leaves_by_split.get(r.target.index, [])
        if past_deadline(job) and all(lr.outcome == "skipped" for lr in mine):
            unsplit(r)  # not one leaf tried: the budget ran out first (J12)
        else:
            finish_split(r, grouped.get(r.target.index, []), None)


def past_deadline(job: Any) -> bool:
    """The job's ``max_total_s`` has run out: no step, probe or reload starts now (verify J12)."""
    return bool(time.time() - job.created_at > job.max_total_s)


def unsplit(result: Any) -> None:
    """A split whose leaves were never tried: back to the hammer's verdict, which it was."""
    step = result.per_subgoal[0] if result.per_subgoal else None
    result.stage, result.replacement = STAGE_HAMMER, None
    result.outcome = step.outcome if step is not None else "none"
    result.reason = "the hammer found no proof; max_total_s ran out before its split leaves were tried"


def _probe_not_run(result: Any, why: str) -> Dict[str, Any]:
    """The try0/nitpick probe gave no answer: the row says so, so a missing try0 or nitpick
    verdict is not read as "none" (caller-reporting G30)."""
    result.nitpick, result.nitpick_text = "not_run", f"the try0 and nitpick probe did not run ({why})"
    return {}


def lost_session_text(job: Any, session: Any, override: str) -> str:
    """Why a fill job stopped when a session under it was discarded (caller-reporting G19)."""
    what = ("its state became unknown (session_poisoned)" if override == "session_poisoned"
            else "its prover died (prover_died)")
    if str(getattr(session, "session_id", "")) == str(job.session_id):
        return (f"the job's session was discarded: {what}; the results so far are kept, the rest "
                "was not tried: open a new session to fill the rest")
    return (f"a helper session (parallel > 1) was discarded: {what}; your own session is intact; "
            "the rest was not tried: submit again (parallel=1 uses no helpers)")


def close_rows(job: Any, why: Optional[str] = None) -> None:
    """End a fill job: its status, and a reason on every row that was not tried (caller-reporting
    G19, G30). A job stopped by a lost session, or one whose split-pass reload failed (IR-61),
    ends ``error``; one its caller cancelled, ``cancelled``; else ``done``."""
    if why is None:
        job.status = "error" if job.error else "cancelled" if job.cancelled else "done"
        why = (f"not tried: the job stopped ({job.error})" if job.error and job.cancelled
               else "cancelled before this sorry was tried" if job.cancelled else None)
    from server.app.services.fill_sorries import OUTCOME_SKIPPED  # noqa: PLC0415  (cycle)
    for r in job.results:
        if r.outcome != OUTCOME_SKIPPED:
            continue
        if why is not None and r.reason is None:
            r.reason = why
        elif r.subgoals < 0:
            r.reason = r.reason or "max_total_s"
