"""The split stage of a fill job (2026-11-10): a ``sorry`` whose goal splits becomes an
``apply (intro …)`` skeleton with one ``subgoal sorry`` per leaf; the split pass attacks the
leaves, and each split row is then closed: kept with its proved leaves, or reverted. Moved out
of fill_stages.py at its 600-line cap (round 2 of the isolation round, 2026-11-20), with the
closing rules of that round (re-audit FILL-1, FILL-2)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from server.app.services.fill_ends import CheckCause
from server.app.automation.sledgehammer_results import SH_PROVED

STAGE_TRY0 = "try0"
STAGE_HAMMER = "sledgehammer"
STAGE_ISAR = "isar"
STAGE_SPLIT = "split"
OUTCOME_FALSE = "false"           # nitpick found a genuine counterexample
OUTCOME_SPLIT = "split"           # replaced by a split skeleton with some leaves proved

OUTCOME_SKIPPED = "skipped"       # fill_sorries.OUTCOME_SKIPPED: not tried (that module imports this one)
DEADLINE = "max_total_s ran out"  # why work was not tried: the job's budget (the LSP keys on the word)

SPLIT_SHAPES = ("conj", "all", "imp", "iff", "ball")
SPLIT_INTRO = "apply (intro conjI impI allI ballI iffI)"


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
    """Where each split skeleton's leaves lie in the second pass's text (``job.split_pass_text()``:
    the submitted text with only the split skeletons in, owner D2):
    ``{split target index: (first line, last line)}``, 1-based. A replacement moves every
    target after it (document order) down by the lines it adds (audit F4). A skeleton's ``subgoal``
    lines are the ones after the split ``sorry``'s own line, up to its ``done``: the text's own
    ``subgoal sorry`` on that line (one-line apply style) is not a leaf (re-audit G4)."""
    splits = {r.target.index for r in job.results if r.stage == STAGE_SPLIT}
    reps = {r.target.index: r.replacement for r in job.results
            if r.replacement and r.target.index in splits}  # only the skeletons are in that text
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


def unsplit(result: Any, why: str = DEADLINE, by: Optional[Enum] = CheckCause.MAX_TOTAL_S) -> None:
    """A split whose leaves were never tried: back to the hammer's verdict, which it was, with
    the hammer step's own reason when it had one (re-audit FILL-7); ``by`` cut the leaves (C3)."""
    step = result.per_subgoal[0] if result.per_subgoal else None
    result.stage, result.replacement, result.cut_by = STAGE_HAMMER, None, by
    result.outcome = step.outcome if step is not None else "none"
    hammer = step.reason if step is not None and step.reason else "the hammer found no proof"
    result.reason = f"{hammer}; {why} before its split leaves were tried"


def close_split(result: Any, leaves: List[Any], methods: List[Optional[str]],
                why: Optional[str], by: Optional[Enum] = None) -> None:
    """Close a split row once its pass has ended, or was cut (``why``: the budget, a cancel, the
    job's error; ``by``, its ``fill_ends`` word: the row's and its untried leaves' ``cut_by``, C3).
    No leaf tried: back to the hammer's verdict (``unsplit``). Else the skeleton is kept with its
    proved leaves, or reverted when none was proved (``finish_split``). A leaf not tried says
    why, and so does the row: a split with untried leaves never reads as "none proved", which
    would mean tried and failed (re-audit FILL-2)."""
    untried = [lr for lr in leaves if not tried(lr)]
    if why is None or not untried:
        finish_split(result, methods, None)
        result.cut_by = None
        return
    result.untried_why, result.cut_by = why, by  # a later close keeps them (fill_final, FILL6-4)
    for lr in untried:
        if lr.reason is None:
            lr.reason, lr.cut_by = f"{why} before this leaf was tried", by
    if len(untried) == len(leaves):
        unsplit(result, why, by)
        return
    finish_split(result, methods, None)
    k, n, proved = result.split_k, len(untried), result.split_proved
    result.reason = (f"split into {k} leaves, {proved} proved; {n} not tried ({why})" if proved
                     else f"split into {k} leaves: {len(leaves) - n} tried, none proved; "
                          f"{n} not tried ({why})")


def tried(leaf: Any) -> bool:
    """A leaf a step answered, also one whose answer came after a cancel (``late_step``)."""
    return leaf.outcome != OUTCOME_SKIPPED or any(
        st.outcome != OUTCOME_SKIPPED for st in getattr(leaf, "per_subgoal", []))


def methods_of(result: Any, leaves: List[Any]) -> List[Optional[str]]:
    """A split row's leaf proofs in leaf order, padded to its K (as ``leaf_methods_by_split``)."""
    k = max(1, int(getattr(result, "split_k", 1) or 1))
    out = [(lr.replacement if lr.outcome == SH_PROVED else None) for lr in leaves[:k]]
    return out + [None] * (k - len(out))


def reclose(job: Any, result: Any, why: str, by: Optional[Enum] = None) -> None:
    """Close (again) a split row with the leaves known now, its late results included: a cancel
    or an error before the split pass closed it, or a leaf's step that answered after the cancel
    (re-audit FILL-1). No leaf known (the reload never ran): back to the hammer's verdict, so
    ``patched_text`` never holds a skeleton Isabelle did not check. ``by``: ``why``'s word (C3)."""
    leaves = list((getattr(job, "leaves_by_split", None) or {}).get(result.target.index, []))
    if not leaves:
        unsplit(result, why, by)
        return
    result.stage = STAGE_SPLIT
    close_split(result, leaves, methods_of(result, leaves), why, by)


def split_of(job: Any, leaf: Any) -> Any:
    """The split row whose leaf ``leaf`` is, or None."""
    for index, leaves in (getattr(job, "leaves_by_split", None) or {}).items():
        if any(lr is leaf for lr in leaves):
            return next((r for r in job.results if r.target.index == index), None)
    return None
