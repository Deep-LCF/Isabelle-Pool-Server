"""fill_sorries tools of the LSP MCP server (plan 2026-10-18 §1.5, §3.3): the
agent writes a proof with ``sorry`` at every goal it cannot close, the server
runs sledgehammer on each ``sorry`` (one job per file session, tier-aware
slots, a deterministic ETA) and returns the patched text. Registered on the
shared ``mcp`` from server.py when app.py imports this module."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Optional

import httpx
from mcp.server.fastmcp import Context

from ..common import dump_json as _j
from ..common import is_lost
from ..common.memory_advice import parse_http_error
from .config import Config
from .fill_advice import (  # noqa: F401  (re-exported: they lived here until the size gate)
    AWAITING,
    FINAL_UNCONFIRMED,
    FINAL_UNCONFIRMED_BUDGET,
    FINAL_UNCONFIRMED_CRITICAL,
    FINAL_UNCONFIRMED_MEMORY,
    FINAL_UNCONFIRMED_NEUTRAL,
    MEMORY_STOP_LINE,
    awaits,
    is_stopping,
    memory_end,
    memory_stop,
    refused_by_check,
    shape,
    stop_fields,
)
from .pool import FILL_TERMINAL
from .server import _bound_synced, pool, tool

_TERMINAL = FILL_TERMINAL


def _fill_error(exc: httpx.HTTPStatusError) -> Optional[Dict[str, Any]]:
    """The two fill-specific HTTP errors as agent-facing results; None for
    anything else (the guard translates those)."""
    info = parse_http_error(exc)
    if info["status"] == 409 and info["error"] == "fill_in_flight":
        return {
            "error": "fill_in_flight",
            "advice": [
                "A fill job is already running on this file: "
                "isabelle_fill_status(file_path) to collect it, "
                "isabelle_fill_cancel(file_path) to stop it."
            ],
        }
    if info["status"] == 404 and info["error"] == "no_fill_job":
        return _no_fill_job()
    if info["status"] == 404 and info["error"] == "session_gone":  # the job's last state (M11)
        job = info["body"].get("fill_job")  # also on a DELETE's 404 (fifth fix round C2)
        out = shape(job, continuing=False) if job else {}
        out.update(error="session_gone", detail=info["detail"], advice=out.get("advice", []) + [
            GONE_LINE + (GONE_MEMORY if job and memory_end(job) else GONE_AGAIN)])
        return out
    return None


# Any end of the session: discarded (its prover died, poisoned, a gateway restart) or closed (the
# reaper, a close); the 404's detail says which (re-audit MCP6-4: a reaped session was called
# discarded).
GONE_LINE = ("The file's session has ended (see detail), so the job ended with it; the results "
             "above are what it had found. The MCP dropped that session")
GONE_AGAIN = (": isabelle_fill_sorries(file_path) opens the file on a new session, if you call it "
              "again for the rest.")
# ... after the job's own memory error (FILLEND6-1, owner Q5): no new job advised (M3)
GONE_MEMORY = (". A memory error ended the job (memory_error): whether a new fill job would help is "
               "unknown; decide from the memory facts (isabelle_memory_status()) whether and when "
               "to start one; nothing repeats it for you.")


def _lost(exc: httpx.HTTPStatusError) -> bool:
    """A fill answer that says the file's session is gone (404 ``session_gone`` or
    ``prover_died``, or ``state: discarded``): the binding drops it (re-audit MCP4-1). A 404
    with no word (an older server's answer for "no job") is not one."""
    info = parse_http_error(exc)
    return is_lost(exc) and (info["error"] is not None or info["body"].get("state") == "discarded")


def _no_fill_job() -> Dict[str, Any]:
    return {
        "error": "no_fill_job",
        "advice": [
            "No fill job on this file; call isabelle_fill_sorries(file_path) first."
        ],
    }


async def _status(binding: Any) -> Dict[str, Any]:
    """One poll — through the client directly (NOT pool.call: a 404 ``no_fill_job`` here is no
    dead session and must not rebind the file); a 404 ``session_gone`` drops the binding
    (MCP4-1)."""
    c = await pool.client()
    pool.registry.touch(binding.session_id)
    try:
        return await c.fill_status(binding.session_id, lease_id=binding.lease_id)
    except httpx.HTTPStatusError as exc:
        if _lost(exc):
            pool.lose(binding)
        raise


@tool()
async def isabelle_fill_sorries(
    file_path: str,
    timeout_s: Optional[int] = None,
    max_total_s: Optional[float] = None,
    patience_s: Optional[float] = None,
    try0_s: Optional[int] = None,
    nitpick_s: Optional[int] = None,
    isar: Optional[bool] = None,
    split: Optional[bool] = None,
    parallel: Optional[int] = None,
    ctx: Optional[Context] = None,
) -> str:
    """Let the SERVER run sledgehammer on every `sorry` of the file. Protocol:
    write the proof with `sorry` at every goal you cannot close (also inside
    `proof … qed` blocks and after `apply` steps), call this tool, write the
    returned `patched_text` to the file, then verify with
    isabelle_diagnostic_messages. One job per file; each `sorry` gets
    `timeout_s` (default 30) of sledgehammer, the whole job `max_total_s`
    (default 600); the server runs the steps one at a time per file and caps
    them globally by memory tier (2 at ok, 1 at warning, parked at critical —
    `queue_position` -1 = not queued; `parked` with the reason). Result:
    {filled, n, continuing, results: [{line, host_kind, subgoals, outcome
    (proved|none|timeout|error|false|split|rests_on_sorry|awaiting_check|pending|skipped), method,
    reason, rests_on, depends_on, may_rest_on, confirmed, tried, cut_by, final_check_refused,
    per_subgoal}], final_check, patched_text, eta_s: {typical, worst}, queue_position,
    advice}. The tool
    returns after `patience_s` (default 240) with `continuing: true` and the
    partial state — the job KEEPS RUNNING server-side until max_total_s; call
    isabelle_fill_status(file_path) to collect it, isabelle_fill_cancel to
    stop it. `max_total_s` bounds the job INCLUDING time parked at critical
    memory: a job parked that long ends with its untried sorries `skipped`
    (`cut_by: max_total_s`) — call again later. `pending` is a
    sorry the running job has not reached yet (only with `continuing: true`); with `stopping:
    true` the job is ending (a cancel or a memory error stops it; ETA 0): do not resubmit, poll
    isabelle_fill_status until it is over. Until the job
    ends, a tool that changes this file's document answers `fill_in_flight` (results round B6),
    and the others answer `busy` while a step runs; in the split pass or the final check (`pass`
    2) a tool that reads the file's session answers `fill_in_flight` too, since the session then
    holds the job's own text (its split skeletons, or patched_text), not the file. Stages per
    sorry (each row says which one settled it, `stage`): cheap closers first (`try0_s` per
    method, default 5), then sledgehammer, then a structured retry when a
    proof did not reconstruct (`isar`), then -- for a conjunction / universal /
    implication / iff goal -- a split into `intro` leaves attacked in a second
    pass (`split`; rows carry `split: {k, proved}` and the leaves' verdicts, `leaves`). A sorry try0 cannot close
    is checked with nitpick (`nitpick_s`, default 10): outcome `false` with the
    counterexample means the STATEMENT is wrong, not the proof. Every failed
    row carries `goal`, the subgoal text. `parallel` sessions share the work.
    Every proof found is checked by Isabelle's record of its dependencies: its closed theorem at
    its host (the facts of an `obtain … sorry` it uses count, sort constraints solved). One that
    rests on a lemma still containing `sorry` is not used (outcome `rests_on_sorry`, or `error`
    when it could not be checked; `rests_on` names the lemmas; `lemma_rests_on` names what the
    row's own lemma already rested on). A proof that rests on another sorry this job proved
    (`depends_on` names that line), or on what the job may prove, is `awaiting_check` while the
    job runs: not proved, not in `filled`, not in `patched_text`; poll until the job is over. When
    the job ends by itself or by a cancel, the server loads `patched_text` with those proofs in,
    in the file's session, and checks them there (`final_check: {status
    (running|confirmed|dropped|not_confirmed|not_run|not_needed), cause, loads, reason,
    document_holds_patched_text, note}`): a row it confirmed is `proved` with `confirmed: true`,
    any other is `rests_on_sorry` with `confirmed: false` and the reason. An end that runs no
    final check (a memory error's stop, a release, a close, a lost session, the job's own
    failure) leaves such rows `rests_on_sorry` with `confirmed: false`. `stopped_by` says why
    the server stopped the job (null: it ended by itself; memory_error, cancel, release, close,
    reap, session_lost) and `final_check.cause` why the check did not confirm (null, or
    max_total_s, memory_critical, memory_error, release, close, reap, session_lost, job_error,
    load_failed, second_check): after `memory_error` whether a new job helps is unknown;
    `memory_critical` is the tier alone (no memory error: read isabelle_memory_status()). Each
    row and split leaf says whether the job `tried` it, which of those words cut some of its work
    (`cut_by`: the row untried, an untried leaf, a skipped isar retry; null when nothing did) and
    whether the final check refused it (`final_check_refused`: it rests on sorry in
    patched_text); the advice reads only these fields, never a row's `reason`. A case
    fact of a rule that rests on sorry (a `consider … sorry`, a `cases`/`induct` rule of a sorry
    lemma) that a proof uses rests on it, as a fact of an `obtain … sorry` does, and so does
    that proof; `lemma_rests_on` names what every goal enclosing the target already rested on.
    A `proved` row's `may_rest_on` names sorry facts whose use by its proof is unknown: Isabelle
    proved a fact the proof uses in parallel, so that fact's theorem lists every assumption of
    its block (its `reason` says "unknown: …"); the row stays proved, as Isabelle accepts it.
    Known limits (the server's one list is in its server/repl/src/ml/REPL.ML, numbered as here):
    not seen, so a row may read proved although it rests on a sorry (the walk cannot see them):
    (1) a goal or block that holds a proof that failed is read as a whole, so a sorry there is
    not seen and `lemma_rests_on` says "a proof that failed" (fix that proof, then call again);
    (2) what an enclosing goal receives after the target (a later sibling's proof or sorry; an
    earlier sibling's sorry is read); (3) goals above the 16th enclosing one (the climb stops at
    16 levels); (4) in apply style, a sorry rule's subgoal premise used inside the subgoal
    without `subgoal premises`; (5) a rule whose premise has not the shape of the case premise
    it made. Named as unknown (`proved`, with `may_rest_on`): (6) a sorry assumption that
    reaches the proof only through a theorem Isabelle proved in parallel, whose theorem lists
    every assumption of its block; (10) a use through the context's own premises beside such a
    theorem, or a tool's theorem of that shape. Counted although unused, a refusal too many:
    (7) an assumption at the level of an `obtain … sorry`; (8) another fact of the same
    enclosing goal shaped like a sorry rule's case premise (a sorry fact given by `using` before
    `proof`); (9) a fact equal to a case premise but made elsewhere (an obtained, defined or
    presumed fact). An error, never proved: (11) a schematic host goal that already rests on
    sorry or holds a proof that failed."""
    binding, _ = await _bound_synced(file_path, ctx)
    text = binding.cached_text
    if text is None:
        with open(binding.file_path, encoding="utf-8") as fh:
            text = fh.read()
    budget = int(timeout_s if timeout_s is not None else Config.FILL_TIMEOUT_S)
    total = float(max_total_s if max_total_s is not None else Config.FILL_MAX_TOTAL_S)
    patience = float(patience_s if patience_s is not None else Config.FILL_PATIENCE_S)
    stages: Dict[str, Any] = {}
    for key, val in (("try0_s", try0_s), ("nitpick_s", nitpick_s), ("isar", isar),
                     ("split", split), ("parallel", parallel)):
        if val is not None:
            stages[key] = val
    # From this call on the job owns the session's document, until the MCP sees it end (a
    # poll, a cancel, or the next sync's check: M8); a refused call costs one reload at most.
    binding.fill_job = True
    try:
        body = await pool.call(
            binding,
            lambda c, sid: c.fill_sorries(
                sid,
                text,
                mode="document",
                timeout_s=budget,
                max_total_s=total,
                load_timeout=Config.LOAD_TIMEOUT,
                lease_id=binding.lease_id,
                **stages,
            ),
        )
    except httpx.HTTPStatusError as exc:
        known = _fill_error(exc)
        if known is None:
            raise
        return _j(known)
    started = time.monotonic()
    while body.get("status") not in _TERMINAL:
        if time.monotonic() - started >= patience:
            return _j(shape(body, continuing=True))
        await asyncio.sleep(Config.FILL_POLL_S)
        try:
            body = await _status(binding)
        except httpx.HTTPStatusError as exc:  # session_gone: the job's last state (M11)
            known = _fill_error(exc)
            if known is None:
                raise
            return _j(known)
    binding.forget_document()  # the job loaded its own text: the next tool reloads the file (M12)
    return _j(shape(body, continuing=False))


@tool()
async def isabelle_fill_status(file_path: str, ctx: Optional[Context] = None) -> str:
    """The state of the file's fill job (after isabelle_fill_sorries returned
    `continuing: true`): the same result shape — `continuing` stays true while
    the job runs (queue_position, parked, eta_s tell why), false once it is
    done/cancelled/error, then write `patched_text` to the file and verify.
    `stopping: true` (ETA 0): the job is ending (a cancel or a memory error stops it) and waits
    for its last step to leave the session: do not resubmit, poll until it is over. A row
    `awaiting_check` rests on the job's own proofs and waits for the server's final check of
    patched_text: it is not proved yet (not in `filled`); poll until the job is over, when it is
    `proved` (`confirmed: true`) or `rests_on_sorry` (`confirmed: false`).
    Polling keeps the file session alive. Does not re-sync the file."""
    binding = pool.peek_binding(file_path, ctx=ctx)  # never opens (review aa96c6d S1)
    if binding is None:
        return _j(_no_fill_job())
    try:
        body = await _status(binding)
    except httpx.HTTPStatusError as exc:
        known = _fill_error(exc)
        if known is None:
            raise
        return _j(known)
    if body.get("status") in _TERMINAL:
        binding.forget_document()  # the job loaded its own text: the next tool reloads (M12)
    return _j(shape(body, continuing=body.get("status") not in _TERMINAL))


@tool()
async def isabelle_fill_cancel(file_path: str, ctx: Optional[Context] = None) -> str:
    """Stop the file's fill job: the step in flight ends within its own
    timeout_s, later `sorry`s are reported `skipped`, and the partial
    `patched_text` (the proofs found so far) is returned in the same shape.
    Also the way to free the session when the job is parked at critical. A job already
    stopping (`stopping: true`) is waited for, as the first stop waits; an answer that still
    says `stopping` means it is ending: poll isabelle_fill_status until it is over. A file
    session discarded during the cancel answers `error: session_gone` with the job's record
    (its results, `patched_text`, `stopped_by`, `final_check`); after the job's own memory error
    (`final_check.cause: memory_error`, also when `stopped_by` says cancel) no new job is
    advised: whether one helps is unknown."""
    binding = pool.peek_binding(file_path, ctx=ctx)  # never opens (review aa96c6d S1)
    if binding is None:
        return _j(_no_fill_job())
    c = await pool.client()
    try:
        body = await c.fill_cancel(binding.session_id, lease_id=binding.lease_id)
    except httpx.HTTPStatusError as exc:
        if _lost(exc):  # the session is gone: the binding drops it (MCP4-1)
            pool.lose(binding)
        known = _fill_error(exc)
        if known is None:
            raise
        return _j(known)
    if is_stopping(body):  # still ending (its last step runs): keep following it until a poll
        binding.cached_text = None  # sees it over; the next sync then loads the file (C2)
    else:
        binding.forget_document()  # no job runs on now: the next tool reloads the file (M8)
    if body.get("status") == "none":
        return _j(_no_fill_job())
    out = shape(body, continuing=body.get("status") not in _TERMINAL)
    out["cancelled"] = bool(body.get("cancelled"))
    out.update({k: body[k] for k in ("state", "retry", "note") if k in body})  # N2: last step runs
    return _j(out)


__all__ = [
    "isabelle_fill_sorries",
    "isabelle_fill_status",
    "isabelle_fill_cancel",
    "shape",
]
