"""fill_sorries tools of the LSP MCP server (plan 2026-10-18 §1.5, §3.3): the
agent writes a proof with ``sorry`` at every goal it cannot close, the server
runs sledgehammer on each ``sorry`` (one job per file session, the server's
fixed sledgehammer slots, a deterministic ETA) and returns the patched text. Registered on the
shared ``mcp`` from server.py when app.py imports this module."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, Optional, TypeVar

import httpx
from mcp.server.fastmcp import Context

from client.fill_limits import limits_text

from ..common import dump_json as _j
from ..common import is_lost
from ..common.memory_advice import contract_answer, parse_http_error
from ..common.memory_facts import prover_end_lines
from .config import Config
from .fill_advice import is_stopping, memory_end, shape
from .pool import FILL_TERMINAL
from .server import TOOLS, _bound_synced, pool, tool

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
        gone = contract_answer(info, TOOLS)  # the 404's own fields pass through
        out.update({k: v for k, v in gone.items() if k not in ("advice", "fill_job")})
        # one advice source: the job's lines, the end's fields in words with no call_ran words (a
        # poll is not the call that ran), then the one line that the session ended
        end = prover_end_lines({k: v for k, v in info["body"].items() if k != "call_ran"})
        out.update(error="session_gone", advice=out.get("advice", []) + end + [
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


_F = TypeVar("_F", bound=Callable[..., Any])


def _with_limits(fn: _F) -> _F:
    """Append the check's one known-limits list (``client/fill_limits.py``) to the tool's
    description, before ``tool()`` registers it (replacement round A7: generated, no hand-kept
    copy, REC7-1)."""
    fn.__doc__ = (fn.__doc__ or "").rstrip() + "\n    " + limits_text()
    return fn


@tool()
@_with_limits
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
    them globally at a fixed count of sledgehammer slots, whatever the memory
    tier; no new solver starts while memory is critical: a step then waits
    (`parked` with the reason) — `queue_position` -1 = not queued. Result:
    {filled, n, continuing, results: [{line, host_kind, subgoals, outcome
    (proved|none|timeout|error|false|split|rests_on_sorry|pending|skipped), method, reason,
    rests_on, confirmed, tried, cut_by, per_subgoal}], lemmas: [{name, line, verdict
    (proved|rests_on_sorry|cannot_be_read), rests_on, sorry_lines, error}] or null, final_check,
    patched_text, eta_s: {typical, worst}, queue_position, advice}. The tool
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
    Every proof found is checked at its place by Isabelle's record of its own closed theorem: one
    that rests on a theorem still containing `sorry` (a sorry lemma, a `have … sorry` fact, a
    simp rule or an instance that rests on sorry) is not used (outcome `rests_on_sorry`;
    `rests_on` names those theorems), nor is one whose record cannot be read (outcome `error`,
    its reason "could not be read: …"). No row waits on another row. When the job ends by itself
    or by a cancel, the server loads `patched_text` once, in the file's session (`final_check:
    {status, cause, loads, reason, document_holds_patched_text, note}`): a row that load
    accepted reads `confirmed: true`; one it rejected reads `confirmed: false` (Isabelle's error
    in its reason) and was dropped from `patched_text`; `confirmed: null` when no final load ran.
    That load also gives each lemma of `patched_text` Isabelle's verdict (`lemmas`): `proved` (no
    sorry in its record, no `sorry` left in its text), `rests_on_sorry` (`rests_on`
    names the sorried theorems its record shows, `sorry_lines` the lines of a `sorry` left in its
    text, which an Isabelle build rejects), or `cannot_be_read` with its `cause`: `failed_proof`
    (a proof or a command of it failed, or `oops` gave it up; `error` is Isabelle's), `unnamed`
    (name it to have it read) or `read_failed` (IPS could not read the record). A row or lemma
    resting on another oracle than sorry's (`eval`, `normalization`) is proved and names it in
    `oracles`. `lemmas` is null when no final load ran: the lemmas were not checked.
    `stopped_by` says why the server stopped the job (null: it ended by itself) and
    `final_check.cause` why the final load did not run or confirm (null when it did): after
    `memory_error` whether a new job helps is unknown; `max_total_s` is the job's budget. Each row and
    split leaf says whether the job `tried` it and which of those words cut some of its work
    (`cut_by`: the row untried, an untried leaf, a skipped isar retry; null when nothing did);
    the advice reads only these fields, never a row's `reason`."""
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
    for its last step to leave the session: do not resubmit, poll until it is over. Once the job
    is over, `lemmas` holds each lemma's verdict after the final load of patched_text (null: no
    final load ran, so the lemmas were not checked).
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
