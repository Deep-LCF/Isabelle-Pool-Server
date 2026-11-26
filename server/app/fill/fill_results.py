"""What a fill job reports (the §3.2 status body), split out of fill_sorries.py at its 600-line
cap, with the results round's corrections (isolation round B5; verify J1–J4, 2026-11-20):

- J1: a step that ends after its job was cancelled still has its proof recorded (``late_step``,
  ``late_probe``): the cancel waits for that step, so its answer carries the proof.
- J3: ``patched_text`` is built from the submitted text in every pass; the split pass keeps its
  own text in ``job.pass2_text`` (it used to replace ``job.text`` while it ran, and the status
  applied the first pass's replacements to that text, at the first pass's lines).
- J4: each split row lists its leaves (``leaves``: leaf number, outcome, method, reason, stage,
  goal, nitpick); ``current`` stays an index into the job's targets, and ``pass`` says which
  pass runs; the leaves still to try count in the ETA.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from server.app.fill import fill_cuts, fill_ends, fill_final, fill_rows, fill_splits, fill_stages
from server.app.fill.fill_model import OUTCOME_PENDING, OUTCOME_SKIPPED, _classify_step
from server.app.fill.fill_patch import build_patch, replacement_for
from server.app.sorry_check import fill_checks
from server.app.automation.sledgehammer_results import SH_PROVED



def row_body(row: Any, running: bool = False) -> Dict[str, Any]:
    """The §3.2 row for one target (``TargetResult.to_dict``; moved here at fill_sorries.py's
    600-line cap, fifth fix round). While the job runs, a target it has not reached is
    `pending`; `skipped` is final and carries its reason."""
    untried = running and row.outcome == OUTCOME_SKIPPED and row.reason is None
    return {
        "index": row.target.index,
        "node_line": row.target.node_line,
        "line": row.target.line,
        "host_kind": row.target.host_kind,
        "subgoals": row.subgoals,
        "outcome": OUTCOME_PENDING if untried else row.outcome,
        "method": row.replacement,
        "reason": row.reason,
        "stage": row.stage,
        "goal": row.goal,
        "shape": row.shape,
        "split": {"k": row.split_k, "proved": row.split_proved} if row.stage == fill_splits.STAGE_SPLIT else None,
        "nitpick": row.nitpick or None,
        "probe_ms": row.probe_ms, **fill_checks.row_fields(row), **row_facts(row),
        "per_subgoal": [
            {"i": s.subgoal, "outcome": s.outcome, "method": s.method, "ms": s.ms}
            for s in row.per_subgoal
        ],
    }


ROW_FACTS = ("tried", "cut_by")


def row_facts(row: Any) -> Dict[str, Any]:
    """What a caller reads instead of a row's ``reason`` phrases (fifth fix round C3; owner Q8-4):
    ``tried``, a stage settled the row or a sledgehammer step answered on it
    (``fill_splits.tried``; a row whose try0/nitpick probe found nothing and whose step never ran
    is not tried, as its reason says); and ``cut_by``, the ``fill_ends`` word of the end that cut
    some of its work (the row untried, an untried leaf, a skipped isar retry), else null."""
    return {"tried": fill_splits.tried(row), "cut_by": fill_ends.word(getattr(row, "cut_by", None))}


def leaves_of(job: Any, row: Any) -> List[Any]:
    """The leaf results of one split row, in leaf order (``job.leaves_by_split``, J4)."""
    return list((getattr(job, "leaves_by_split", None) or {}).get(row.target.index, []))


def remaining_steps(job: Any) -> int:
    """Steps still to run: one per unresolved subgoal of the targets not passed yet, and one per
    leaf of the split pass not tried yet (J4); none once the final check runs (FILL4-6)."""
    if getattr(job, "final_phase", False):
        return 0
    n = 0
    for i, r in enumerate(job.results):
        if i < job.current and r.outcome != OUTCOME_SKIPPED:
            continue
        n += max(1, r.subgoals if r.subgoals > 0 else 1)
    if job.status in ("queued", "running"):
        n += sum(1 for lr in job.leaf_results if lr.outcome == OUTCOME_SKIPPED and lr.reason is None)
    return n


def _leaf_rows(job: Any, row: Any, running: bool) -> List[Dict[str, Any]]:
    keys = ("outcome", "method", "reason", "stage", "goal", "nitpick", "rests_on", "oracles", "confirmed",
            *ROW_FACTS)
    return [{"leaf": i, **{k: d[k] for k in keys if k in d}}
            for i, d in enumerate((fill_rows.shown_row(lr.to_dict(running=running))
                                   for lr in leaves_of(job, row)), 1)]


def status_body(job: Any, queue_wait_s: float = 0.0,
                extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The §3.2 status body (was ``FillJob.to_dict``): a row's verdict is its step's
    (``fill_checks``), and ``patched_text`` holds every proof the job kept."""
    patched = job.patched_text()[0]
    over = job.status in ("done", "cancelled", "error")
    rows = []
    for r in job.results:
        row = fill_rows.shown_row(r.to_dict(running=not over))
        if r.stage == fill_splits.STAGE_SPLIT and leaves_of(job, r):
            row["leaves"] = _leaf_rows(job, r, not over)
        rows.append(row)
    body: Dict[str, Any] = {
        "status": job.status,
        "stopping": bool(getattr(job, "is_stopping", lambda: False)()),  # Q7: ETA 0, no step starts
        "n": len(job.targets),
        "done": sum(1 for r in job.results if r.outcome != OUTCOME_SKIPPED or over),
        "filled": sum(1 for r in rows if r["outcome"] == SH_PROVED and r["method"]),
        "current": job.current,
        "pass": 2 if (job.leaf_results or job.split_started  # from the reload on (MCP-4), and
                      or getattr(job, "final_loaded", False)) else 1,  # from the final load
        "queue_position": job.queue_position,
        "parked": bool(job.parked_reason),
        "parked_reason": job.parked_reason,
        "parked_since": job.parked_since,
        "elapsed_s": job.elapsed_s(),
        "eta_s": job.eta(queue_wait_s),
        "results": rows,
        "patched_text": patched,
        "error": job.error,
        "stopped_by": fill_ends.word(getattr(job, "stopped_by", None)),  # who stopped it (C1)
        "memory_scope": job.memory_scope,  # which memory ran out, when a memory end stopped it
        "split_end": job.split_end,  # why the split pass's reload ended it, with its facts
        "sledgehammer_peak_mb": round(job.peak_rss_bytes / (1024.0 * 1024.0), 1),
        "stages": fill_stages.stage_counts(job.results),
        "parallel": job.parallel,
        "final_check": getattr(job, "final_check", None) or fill_final.provisional(job),  # A2, C2
        "lemmas": job.lemmas,  # one verdict per lemma of patched_text, after the final load (fill_lemmas)
    }
    if extra:
        body.update(extra)
    return body


# ---- J1: a step that ended after its job was cancelled -----------------------------------------


def _row_of(job: Any, target: Any) -> Any:
    for r in list(job.results) + list(job.leaf_results):
        if r.target is target:
            return r
    return None


def _base_text(job: Any, row: Any) -> str:
    """The text a row's replacement is located in: the split pass's for a leaf (J3)."""
    leaf = any(row is lr for lr in job.leaf_results)
    return str((getattr(job, "pass2_text", None) or job.text) if leaf else job.text)


def _finished(fut: Any) -> Any:
    """The (reply, override) of a step's future, or None when it gave none."""
    if fut.cancelled() or fut.exception() is not None:
        return None
    reply, override = fut.result()
    return None if override or not isinstance(reply, dict) else reply


def late_step(job: Any, target: Any, subgoal: int, isar: bool, fut: Any) -> None:
    """Done-callback of a hammer step whose job was cancelled while it ran (J1): a proof of a
    one-subgoal target is the row's result; any other answer is said in the row's reason."""
    reply, row = _finished(fut), _row_of(job, target)
    if reply is None or row is None or row.outcome != OUTCOME_SKIPPED:
        return
    step = fill_checks.judge_step(job, target, _classify_step(reply), reply, isar)  # its check (FILL2-10)
    step.subgoal, step.subgoals = subgoal, int(reply.get("subgoals", -1))
    row.per_subgoal.append(step)
    if row.subgoals < 0:
        row.subgoals = step.subgoals
    if step.outcome == SH_PROVED and subgoal == 1 and max(row.subgoals, 1) == 1:
        rep = replacement_for(1, [step.method or ""])
        if (rep is not None and step.checked == rep
                and not build_patch(_base_text(job, row), [target], {target.index: rep})[1]):
            row.outcome, row.replacement, row.cut_by = SH_PROVED, rep, None
            fill_checks.mark_proved(row)
            row.stage = fill_splits.STAGE_ISAR if isar else fill_splits.STAGE_HAMMER
            _reclose_split(job, row)
            fill_final.after_end(job, row)  # past the end rule: no load covered it
            return
    row.reason = (f"cancelled while this sorry was tried; its last step (subgoal {subgoal}) "
                  f"answered {step.outcome}" + (f": {step.reason}" if step.reason else ""))
    row.cut_by = fill_cuts.cut_by(job)  # the stop left the row unsettled (C3)
    _reclose_split(job, row)
    fill_final.after_end(job, row)


def _reclose_split(job: Any, row: Any) -> None:
    """A leaf's late result changes its split row: closed again with it (re-audit FILL-1)."""
    split = fill_splits.split_of(job, row)
    if split is not None:
        fill_splits.reclose(job, split, fill_cuts.cut_why(job) or "the job ended", fill_cuts.cut_by(job))


def late_probe(job: Any, row: Any, fut: Any) -> None:
    """Done-callback of a try0/nitpick probe whose job was cancelled while it ran (J1): a try0
    proof, or a genuine counterexample, is the row's result."""
    reply = _finished(fut)
    if reply is None or not reply.get("ok") or row.outcome != OUTCOME_SKIPPED:
        return
    fill_stages.read_probe(row, reply)
    if fill_stages.apply_try0(row, reply) or fill_stages.apply_nitpick(row):
        row.cut_by = None  # settled by the probe: nothing of it was cut (C3)
        _reclose_split(job, row)
    fill_final.after_end(job, row)  # past the end rule: no load covered it
