"""fill_sorries tools of the LSP MCP server (plan 2026-10-18 §1.5, §3.3): the
agent writes a proof with ``sorry`` at every goal it cannot close, the server
runs sledgehammer on each ``sorry`` (one job per file session, tier-aware
slots, a deterministic ETA) and returns the patched text. Registered on the
shared ``mcp`` from server.py when app.py imports this module."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
from mcp.server.fastmcp import Context

from ..common import dump_json as _j
from ..common import is_lost
from ..common.memory_advice import parse_http_error
from .config import Config
from .pool import FILL_TERMINAL
from .server import _bound_synced, pool, tool

_TERMINAL = FILL_TERMINAL
_RESULT_KEYS = (
    "status",
    "n",
    "done",
    "filled",
    "queue_position",
    "parked",
    "parked_reason",
    "elapsed_s",
    "eta_s",
    "patched_text",
    "error",
    "sledgehammer_peak_mb",
    "stages",
    "parallel",
    "stopping",
    "stopped_by",  # why the server stopped the job (fourth fix round C1), null: it ended itself
    "final_check",  # the server's final check of patched_text (second fix round A2)
)
# A job the server (a memory error's suspension) or a cancel is stopping: its status stays
# `running`, with `stopping: true` and an ETA of 0, until its steps have left the session (owner
# Q7, round 2 fixes 2 C2). It runs no new step; the next poll that sees it over has its results.
STOPPING = ("The job is ending ({why}): the server waits for its last step to leave the file's "
            "session, and no further sorry is tried. Do not call isabelle_fill_sorries again or "
            "cancel it again: poll isabelle_fill_status(file_path) until it is over (status "
            "done, cancelled or error), then read its results and patched_text.")


# Why the server stopped the job (`stopped_by`) and why its final check did not confirm its rows
# (`final_check.cause`): fields the server defines once (fourth fix round C1; owner Q4: "the LSP
# reads only fields, no phrases"). Three of their words choose a wording here; any other word of a
# known server gets the plain one, and a server older than the fields the neutral one.
MEMORY_ERROR = "memory_error"  # a memory error: whether a new job helps is unknown (no "call again")
MEMORY_CRITICAL = "memory_critical"  # the tier was critical and no memory error happened
BUDGET = "max_total_s"  # the job's max_total_s ran out before the check

# The server's final check (second fix round A2) did not confirm the job's dependent proofs.
UNCONFIRMED = ("not_confirmed", "not_run")
_FINAL_HEAD = ("The server's final check of patched_text did not confirm line(s) {lines} ({why}): "
               "their proofs rest on this job's own proofs, so they are not used. ")
FINAL_UNCONFIRMED = _FINAL_HEAD + (
    "Write patched_text to the file and call isabelle_fill_sorries again: the proofs they rested "
    "on are then in the file.")
# ... after a memory error (no "call again": whether a new job helps is unknown, MCP4-5)
FINAL_UNCONFIRMED_MEMORY = _FINAL_HEAD + (
    "Write patched_text to the file (the proofs in it stand). Whether a new fill job would prove "
    "these lines is unknown after a memory error: decide from the memory facts "
    "(isabelle_memory_status()) whether and when to start one; nothing repeats it for you.")
# ... the tier alone (no memory error): a new job's final check also waits for it to drop
FINAL_UNCONFIRMED_CRITICAL = _FINAL_HEAD + (
    "Memory was critical when the check was due, so it did not load (no memory error happened). "
    "Write patched_text to the file (the proofs in it stand). A new fill job's final check does "
    "not load either while memory is critical: read the memory facts (isabelle_memory_status()) "
    "before you call isabelle_fill_sorries again; nothing repeats it for you.")
# ... the job's own budget
FINAL_UNCONFIRMED_BUDGET = _FINAL_HEAD + (
    "The job's max_total_s ran out before the check could load patched_text. Write patched_text "
    "to the file and call isabelle_fill_sorries again (with a larger max_total_s if this job used "
    "its whole budget): the proofs they rested on are then in the file.")
# ... a server older than `stopped_by` and `final_check.cause`: it does not say why
FINAL_UNCONFIRMED_NEUTRAL = _FINAL_HEAD + (
    "Write patched_text to the file (the proofs in it stand). This server does not state why the "
    "check did not confirm them (no `final_check.cause`): read the reason above and the job's "
    "error, and decide from them (and from isabelle_memory_status() when they name memory) "
    "whether to call isabelle_fill_sorries again; nothing repeats it for you.")
# A row that waits for the final check (third fix round A1; owner Q2 = (a)): not proved until the
# check confirms it, not in `filled`, its proof not in patched_text.
AWAITING = "awaiting_check"
AWAITING_LINE = ("Line(s) {lines} have a proof that rests on this job's own proofs: it waits for "
                 "the server's final check of patched_text, so it is not proved yet (not in "
                 "`filled`, not in patched_text). {when} Poll isabelle_fill_status(file_path) "
                 "until the job is over: then each such line is `proved` (`confirmed: true`) or "
                 "`rests_on_sorry` (`confirmed: false`, with the reason).")
LATE_AWAITING = "the job is over and its final check did not confirm them"


def awaits(row: Dict[str, Any], running: bool) -> bool:
    """The row waits for the final check: ``awaiting_check``, or, while the job runs, ``proved``
    on the job's own proofs (``depends_on``) without ``confirmed: true`` (a server before A1).
    The advice waits for ``confirmed``."""
    if row.get("outcome") == AWAITING:
        return True
    return (running and row.get("outcome") == "proved" and bool(row.get("depends_on"))
            and row.get("confirmed") is not True)


def stop_fields(body: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], bool]:
    """``(stopped_by, final_check.cause, stated)``: the server's words for why the job stopped
    and why its final check did not confirm; ``stated`` is False for a server older than them."""
    final = body.get("final_check") if isinstance(body.get("final_check"), dict) else {}
    stated = "stopped_by" in body or "cause" in final
    return body.get("stopped_by"), final.get("cause"), stated


def memory_stop(body: Dict[str, Any]) -> bool:
    """A memory error stopped the job or its final check, as the server's fields say."""
    stopped_by, cause, _ = stop_fields(body)
    return MEMORY_ERROR in (stopped_by, cause)


def _final_line(body: Dict[str, Any], final: Dict[str, Any], lines: List[int],
                why: Optional[str] = None) -> str:
    """The final check's line for its unconfirmed rows, worded by the server's fields (never by
    the words of ``error`` or ``reason``)."""
    why = why or final.get("reason") or "no reason given"
    _stopped_by, cause, stated = stop_fields(body)
    if memory_stop(body):
        text = FINAL_UNCONFIRMED_MEMORY
    elif cause == MEMORY_CRITICAL:
        text = FINAL_UNCONFIRMED_CRITICAL
    elif cause == BUDGET:
        text = FINAL_UNCONFIRMED_BUDGET
    else:
        text = FINAL_UNCONFIRMED if stated else FINAL_UNCONFIRMED_NEUTRAL
    return text.format(lines=lines, why=why)


def is_stopping(body: Dict[str, Any]) -> bool:
    """The job's status says it is being stopped and is not over yet."""
    return bool(body.get("stopping")) and body.get("status") not in FILL_TERMINAL


def _stopping_advice(body: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[str]:
    stopped_by = body.get("stopped_by")
    why = str(body.get("error") or (f"stopped_by {stopped_by}" if stopped_by else
                                    "a cancel or a memory error stops it"))
    advice = [STOPPING.format(why=why)]
    pending = [r["line"] for r in rows if r.get("outcome") == "pending"]
    if pending:
        advice.append(f"Line(s) {pending} will not be tried: the job is stopping.")
    return advice


def _rows(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """§3.3: the §3.2 rows without the command index (agents act by line); ``depends_on``
    names lines too (FILL2-10)."""
    line_of = {r.get("index"): r.get("line") for r in results}
    out = []
    for r in results:
        row = {k: v for k, v in r.items() if k != "index"}
        if row.get("depends_on"):
            row["depends_on"] = [line_of.get(i, i) for i in row["depends_on"]]
        out.append(row)
    return out


def _sorry_advice(rows: List[Dict[str, Any]], unconfirmed: List[int],
                  awaiting: List[int]) -> List[str]:
    """FILL2-10: a proof found that rests on a lemma still containing sorry is not used (owner:
    a lemma is never proved from one); a proof that rests on the job's own proofs is used once
    the final check confirms it. A row the final check did not confirm (``unconfirmed``), or
    still waits for (``awaiting``), rests on lemmas the job proved: the final check's line speaks
    for it, not "prove those lemmas first" (MCP4-5, A1)."""
    advice: List[str] = []
    blocked = [r for r in rows if r.get("rests_on") and r.get("outcome") != "proved"
               and r["line"] not in unconfirmed and r["line"] not in awaiting]
    if blocked:
        names = sorted({n for r in blocked for n in r["rests_on"]})
        advice.append(
            f"A proof was found for line(s) {[r['line'] for r in blocked]}, but it rests on "
            f"{', '.join(names)}, which still contain(s) sorry, so it was not used (no lemma is "
            "proved from a sorry lemma). Prove those first, or fix them (a false lemma makes "
            "anything provable), then call isabelle_fill_sorries again.")
    leaning = [r for r in rows if r.get("outcome") == "proved" and r.get("depends_on")
               and r["line"] not in awaiting]
    if leaning:
        advice.append(
            f"Line(s) {[r['line'] for r in leaning]} were proved with this job's own proofs of "
            f"line(s) {sorted({d for r in leaning for d in r['depends_on']})}: write patched_text as "
            "a whole; if you change one of those proofs, check these lines again.")
    return advice


def _stopped(body: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[int]:
    """Lines the server never tried because it stopped the job (status ``error``: a memory
    error, a lost session, a failed step; caller-reporting G19): their rows say "not tried"."""
    if body.get("status") != "error":
        return []
    return [r["line"] for r in rows
            if r.get("outcome") == "skipped" and str(r.get("reason") or "").startswith("not tried")]


def _stopped_advice(body: Dict[str, Any], lines: List[int]) -> str:
    """No "call again at once" for a job a memory error stopped (owner decision M3): whether a new
    job helps is unknown, so the caller decides from the memory facts. Read from the server's
    ``stopped_by`` / ``final_check.cause`` (C1); a server older than them gets the neutral line."""
    stopped_by, _cause, stated = stop_fields(body)
    if memory_stop(body):
        return (f"A memory error stopped the job before line(s) {lines} were tried (the results "
                "so far are kept). Whether a new fill job would help is unknown: decide from the "
                "memory facts (isabelle_memory_status()) whether and when to call "
                "isabelle_fill_sorries again; nothing repeats it for you.")
    if not stated:
        return (f"The job stopped before line(s) {lines} were tried (see its error). This server "
                "does not state why (no `stopped_by`): decide from its error (and from "
                "isabelle_memory_status() when it names memory) whether a new fill job would help; "
                "nothing repeats it for you.")
    if stopped_by:
        return (f"The job was stopped (stopped_by {stopped_by}; see its error) before line(s) "
                f"{lines} were tried; a new fill job tries them if you call isabelle_fill_sorries "
                "again.")
    return f"The job stopped before line(s) {lines} were tried (see its error)."


def shape(body: Dict[str, Any], continuing: bool) -> Dict[str, Any]:
    """The tool result of §3.3 from a §3.2 status body, with the advice."""
    out: Dict[str, Any] = {k: body.get(k) for k in _RESULT_KEYS}
    out["continuing"] = continuing
    out["results"] = _rows(body.get("results") or [])
    stopped = _stopped(body, out["results"])
    final = body.get("final_check") or {}
    unconfirmed = [r["line"] for r in out["results"] if r.get("confirmed") is False
                   and r.get("outcome") != "proved"] if final.get("status") in UNCONFIRMED else []
    awaiting = [r["line"] for r in out["results"] if awaits(r, continuing)]
    late = [] if continuing else [ln for ln in awaiting if ln not in unconfirmed]  # job over
    unconfirmed += late  # a job over that still shows a waiting row: not proved, and said so
    blocked = [r["line"] for r in out["results"] if r.get("rests_on") and r.get("outcome") != "proved"
               and r["line"] not in unconfirmed and r["line"] not in awaiting]
    unsolved = [
        r["line"]
        for r in out["results"]
        if r.get("outcome") not in ("proved", "false") or not r.get("method")
    ]
    # work max_total_s cut (an untried row, leaf or isar retry) is "call again", not "by hand"
    budget = [r["line"] for r in out["results"] if r["line"] in unsolved
              and "max_total_s" in str(r.get("reason") or "")]
    # rows the server stopped before trying are neither "by hand" nor "call again" (M3)
    by_hand = [line for line in unsolved if line not in budget and line not in stopped
               and line not in blocked  # those need their sorry lemmas proved first (FILL2-10)
               and line not in unconfirmed]  # a new job on the written file proves them (A2)
    false_rows = [r for r in out["results"] if r.get("outcome") == "false"]
    advice: List[str] = []
    advice += _sorry_advice(out["results"], unconfirmed, awaiting)
    if unconfirmed and not continuing:
        advice.append(_final_line(body, final, unconfirmed,
                                  LATE_AWAITING if late and final.get("status") not in UNCONFIRMED
                                  else None))
    if awaiting and continuing:  # not proved until the final check confirms it (A1)
        when = ("The final check of patched_text runs now." if final.get("status") == "running"
                else "The final check runs when the job ends.")
        advice.append(AWAITING_LINE.format(lines=awaiting, when=when))
    if false_rows:
        advice.append(
            "nitpick found a counterexample at line(s) "
            f"{[r['line'] for r in false_rows]}: those statements are FALSE as written -- "
            "fix the statement (missing hypothesis, wrong bound, wrong quantifier), do not try to prove it."
        )
    if continuing and is_stopping(body):  # ending: no "keeps running", no ETA (C2, Q7)
        advice += _stopping_advice(body, out["results"])
    elif continuing:
        pending = [r["line"] for r in out["results"] if r.get("outcome") == "pending"]
        if pending:
            advice.append(f"Not tried yet (pending, the job is still running): line(s) {pending}.")
        advice.append(
            "The job keeps running server-side (until max_total_s); call "
            "isabelle_fill_status(file_path) to collect it, or "
            "isabelle_fill_cancel(file_path) to stop it. Until it ends, a tool that "
            "changes this file's document answers `fill_in_flight`, and the others "
            "answer `busy` while a step runs. In the job's split pass or its final check of "
            "patched_text (its status says `pass` 2) the file's session holds the job's own "
            "text, not your file: then "
            "every tool that reads that session (goal, source, proof state, queries, facts, "
            "hover, definition, sledgehammer, checkpoint, history, last report) answers "
            "`fill_in_flight` and reads nothing; isabelle_diagnostic_messages and "
            "isabelle_multi_attempt still work on the file's text."
        )
        eta = body.get("eta_s") or {}
        if body.get("parked"):
            advice.append(
                f"The job is parked ({body.get('parked_reason')}): the server is "
                "at critical memory and runs no sledgehammer until the tier drops."
            )
        elif eta:
            advice.append(
                f"Remaining: typical {eta.get('typical')} s, worst {eta.get('worst')} s."
            )
    elif out["filled"]:
        advice.append(
            "Write patched_text to the file, then verify with "
            "isabelle_diagnostic_messages(file_path)."
        )
        if by_hand:
            advice.append(f"Still `sorry` (prove by hand): line(s) {by_hand}.")
    elif body.get("status") == "cancelled":  # not "no sorry was closed": they were not tried (M21)
        advice.append(f"The job was cancelled before line(s) "
                      f"{[ln for ln in unsolved if ln not in unconfirmed]} were tried.")
    elif out["n"] and by_hand:
        advice.append(
            f"No sorry was closed (line(s) {by_hand}); prove them by hand, or "
            "state intermediate `have` steps and call isabelle_fill_sorries again."
        )
    elif out["n"] and blocked:
        pass  # the sorry lemmas they rest on come first: _sorry_advice says so
    elif out["n"]:
        pass  # every open row was cut by max_total_s or the stop: the advice below says so
    elif body.get("load_success") is False:  # not "no sorry": the file did not load (M10)
        advice.append(f"The file could not be loaded ({body.get('load_error') or 'see its diagnostics'}); "
                      "no fill job was started: fix it (isabelle_diagnostic_messages) and try again.")
    else:
        advice.append("The file has no `sorry`; nothing to fill.")
    if budget and not continuing:
        why = next(
            (
                str(r.get("reason"))
                for r in out["results"]
                if r["line"] in budget
            ),
            "max_total_s",
        )
        advice.append(
            f"The job's max_total_s ran out before line(s) {budget} were tried ({why}): "
            "call isabelle_fill_sorries again later (a parked job waits for the server's "
            "memory tier to drop) or with a larger max_total_s."
        )
    if stopped and not continuing:
        advice.append(_stopped_advice(body, stopped))
    if body.get("error") and not is_stopping(body):  # a stopping job's error is its stop's why
        advice.append(f"The job ended with an error: {body['error']}.")
    out["advice"] = advice
    return out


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
        job = info["body"].get("fill_job")
        out = shape(job, continuing=False) if job else {}
        out.update(error="session_gone", detail=info["detail"], advice=out.get("advice", []) + [
            "The file's session was discarded, so the job ended (see detail); the results above "
            "are what it had found. The MCP dropped that session: isabelle_fill_sorries(file_path) "
            "opens the file on a new session, if you call it again for the rest."])
        return out
    return None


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
    reason, rests_on, depends_on, confirmed, per_subgoal}], final_check,
    patched_text, eta_s: {typical, worst}, queue_position, advice}. The tool
    returns after `patience_s` (default 240) with `continuing: true` and the
    partial state — the job KEEPS RUNNING server-side until max_total_s; call
    isabelle_fill_status(file_path) to collect it, isabelle_fill_cancel to
    stop it. `max_total_s` bounds the job INCLUDING time parked at critical
    memory: a job parked that long ends with its untried sorries `skipped`
    (reason `max_total_s while parked`) — call again later. `pending` is a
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
    `memory_critical` is the tier alone (no memory error: read isabelle_memory_status()). Known limits: a plain
    assumption at the same block level as an `obtain … sorry` counts as resting on it; a
    `consider … sorry` rule entered at `proof cases` is the lemma's, not the proof's."""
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
    says `stopping` means it is ending: poll isabelle_fill_status until it is over."""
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
