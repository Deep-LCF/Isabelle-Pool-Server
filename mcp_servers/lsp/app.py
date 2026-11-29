"""Isabelle Pool Server LSP-like MCP server (file-sync workflow).

Tools wrap PoolAsyncClient only — no direct HTTP, no server-core edits.
State is keyed by MCP connection and canonical FILE PATH (the agent never sees
session ids; two connections of one process never share a session).

SYNC MODEL (copied buffer): the MCP never writes files. Every file-scoped tool
re-reads the file from disk first; if it changed on disk since the last sync,
the new text is pushed to the file's session via load_document(report=true)
before answering. Execution tools (multi_attempt/run_code) run on WARM SCRATCH
sessions and never touch the file session. A tool that reads the file session's
document goes through ``pool.read``: in a fill job's split pass that document is the
job's text, not the file, and the read answers ``fill_in_flight``.

POSITIONS: all lines/columns are 1-based; columns are UTF-16 units (LSP
convention, same as editors and the server's report ranges).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

import httpx
from mcp.server.fastmcp import Context

from ..common import dump_json as _j
from ..common import is_not_found, translate_http_error
from ..common.connections import run_http, run_stdio
from ..common.memory_advice import timeout_advice, timeout_line
from ..common.memory_facts import prover_end_lines
from ..common.proof_search import sledgehammer_answer
from . import (
    fill_tools,  # noqa: F401  (registers the fill_sorries tools on `mcp`)
    memory_tools,  # noqa: F401  (registers the memory tools on `mcp`)
)
from .config import Config
from .headers import attempt_prefix, field_for, header_fields, header_text
from .scratch import SCRATCH_DISCARDED, scratch_gone
from .server import (  # noqa: F401
    SCRATCH_TOOLS,
    TOOLS,
    _bound_synced,
    mcp,
    pool,
    synced_tool,
    tool,
)

# ------------------------------------------------------------------ lifecycle


LOST_FILE = (
    "The file's session was discarded (its prover died): the MCP dropped it, and your "
    "next call on the file opens the file on a new session and loads it."
)
#: The fields of the server's load answer (``PUT …/document``) the tools leave out; every other
#: field the server sets reaches the agent, as an HTTP intermediary forwards what it does not
#: recognise (RFC 9110 §5.1; the fill tools' ``fill_advice.HIDDEN`` is the same rule). ``report``:
#: each tool reshapes it (the diagnostics, the failed commands, ``proof_open``), and its raw form
#: holds every command's source and messages.
LOAD_HIDDEN = ("report",)


def _verdict(load: Dict[str, Any], lost: str = LOST_FILE) -> Dict[str, Any]:
    """The load's own answer beside its report: every field the server set
    but ``LOAD_HIDDEN``, only those set (not null, not an empty text or list: a load with a
    report has an empty ``output``). It wins over a field of the same name the tool took from
    the report: a strict refusal reset the document after a clean report. A discarded session
    (its prover died; the MCP dropped it) gets ``lost`` as advice."""
    out = {k: v for k, v in load.items() if k not in LOAD_HIDDEN and v not in (None, "", [])}
    advice = [lost] if load.get("state") == "discarded" else []
    advice += prover_end_lines(load)  # a dead prover's fields in words
    critical = timeout_line(load, TOOLS.memory_status)  # a timeout at critical memory
    if critical:
        advice.append(critical)
    if advice:
        out["advice"] = advice
    return out


@tool()
async def isabelle_open(
    file_path: str,
    task_group: Optional[str] = None,
    heap_session: Optional[str] = None,
    label: Optional[str] = None,
    ctx: Optional[Context] = None,
) -> str:
    """Bind a .thy file to a proof session (auto-created on first tool use with
    defaults — call explicitly to choose a task group / heap).

    task_group: heap-pool group (default 'default'). heap_session: name of a
    READY heap (build one first with isabelle_build_heap) whose theories the
    file imports qualified (e.g. `imports "MySession.Bar"`). The file is synced
    immediately; the response carries the initial report summary. proof_open null: the report is
    complete but a post-report probe failed (error_kind probe_failed), so whether a proof is still
    open is unknown.
    """
    binding = await pool.get_binding(file_path, task_group, heap_session, label, ctx=ctx)
    reloaded = await pool.sync(binding)
    rep = binding.last_report or {}
    out = {
        "opened": binding.file_path,
        "task_group": binding.task_group,
        "heap_session": binding.heap_session,
        "synced": reloaded,
        "success": binding.last_load.get("success", rep.get("success")),
        "proof_open": rep.get("proof_open"),
        "commands": len(rep.get("commands", []) or []),
        "error": rep.get("error"),
        **_verdict(binding.last_load),
    }
    if heap_session is not None and heap_session != binding.heap_session:  # not silent
        out["note"] = (
            f"the file was already open on heap {binding.heap_session!r}, so "
            f"{heap_session!r} was not used: isabelle_close it first to rebind"
        )
    return _j(out)


@tool()
async def isabelle_close(
    file_path: str,
    destroy: bool = False,
    ctx: Optional[Context] = None,
) -> str:
    """Release the file's session and unbind. With destroy=true (or the
    ISABELLE_MCP_LSP_CLOSE_DESTROYS env), the session is torn down immediately
    instead of released warm back to the pool — the sanctioned way to free a
    multi-GB session (do this when a MEMORY REMINDER or memory_pressure advice
    asks you to free memory). Reopening the file afterwards rebinds transparently."""
    destroyed = destroy or Config.CLOSE_DESTROYS
    out = await pool.close_binding_reported(file_path, destroy=destroyed, ctx=ctx)
    return _j({**out, "destroyed": destroyed and bool(out["closed"]), "file": file_path})


@tool()
async def isabelle_sync(file_path: str, ctx: Optional[Context] = None) -> str:
    """Force a disk → session re-sync check. Normally implicit: every file-scoped
    tool syncs before answering. Returns whether a reload happened and the
    resulting report summary. proof_open null: the report is complete but a post-report probe failed
    (error_kind probe_failed), so whether a proof is still open is unknown."""
    binding = await pool.get_binding(file_path, ctx=ctx)
    reloaded = await pool.sync(binding)
    rep = binding.last_report or {}
    return _j(
        {
            "synced": reloaded,
            "success": binding.last_load.get("success", rep.get("success")),
            "proof_open": rep.get("proof_open"),
            "error": rep.get("error"),
            **_verdict(binding.last_load),
            "stuck_line": rep.get("timed_out")
            and rep.get("commands")
            and next(
                (c.get("line") for c in rep.get("commands", []) if c.get("status") == "running"),
                None,
            ),
        }
    )


# ------------------------------------------------------------- read-only tools


@synced_tool()
async def isabelle_diagnostic_messages(
    file_path: str,
    severity: Optional[str] = None,
    ctx: Optional[Context] = None,
) -> str:
    """Per-command diagnostics of the file as the prover sees it: for every
    command with an error/warning message — its line, column range, kind,
    status (ok/failed/running/unprocessed), severity, and text.

    severity: 'error' | 'warning' | None (both). proof_open null: the report is complete but a
    post-report probe failed (error_kind probe_failed), so whether a proof is still open is
    unknown."""
    binding, _ = await _bound_synced(file_path, ctx)
    rep = binding.last_report or {}
    out = []
    for cmd in rep.get("commands", []) or []:
        rng = cmd.get("range") or {}
        start = rng.get("start") or {}
        end = rng.get("end") or {}
        for msg in cmd.get("messages") or []:
            sev = msg.get("sev")
            if severity and sev != severity:
                continue
            out.append(
                {
                    "line": cmd.get("line"),
                    "node_line": cmd.get("node_line"),
                    "col": start.get("col"),
                    "end_line": end.get("line"),
                    "end_col": end.get("col"),
                    "kind": cmd.get("kind"),
                    "status": cmd.get("status"),
                    "severity": sev,
                    "text": msg.get("text"),
                }
            )
    result: Dict[str, Any] = {
        "messages": out,
        "success": binding.last_load.get("success", rep.get("success")),
        "proof_open": rep.get("proof_open"),
        "used_sorry": binding.last_load.get("used_sorry", rep.get("used_sorry")),
        **_verdict(binding.last_load),
    }
    if not rep:
        result["note"] = "no report yet — call isabelle_sync first"
    return _j(result)


@synced_tool()
async def isabelle_goal(file_path: str, line: int, ctx: Optional[Context] = None) -> str:
    """Goal state before/after the command containing `line`:
    {found, command, goals_before, goals_after}. The right call before writing
    the next proof step."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(
            binding, lambda c, sid: c.goals_at_line(sid, line, lease_id=binding.lease_id)
        )
    )


@synced_tool()
async def isabelle_command_at_line(file_path: str, line: int, ctx: Optional[Context] = None) -> str:
    """The command containing `line`: {found, kind, source, range} — jEdit cursor
    semantics (comment/blank lines map to the preceding command)."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(
            binding, lambda c, sid: c.command_at_line(sid, line, lease_id=binding.lease_id)
        )
    )


@synced_tool()
async def isabelle_proof_state(file_path: str, ctx: Optional[Context] = None) -> str:
    """Tip proof state of the synced file: subgoals, proof_finished, pending_qed."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(binding, lambda c, sid: c.get_proof_state(sid, lease_id=binding.lease_id))
    )


@synced_tool()
async def isabelle_source(file_path: str, ctx: Optional[Context] = None) -> str:
    """The theory source as the prover sees it (post-sync)."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(await pool.read(binding, lambda c, sid: c.get_source(sid, lease_id=binding.lease_id)))


@synced_tool()
async def isabelle_query(file_path: str, command: str, ctx: Optional[Context] = None) -> str:
    """Run ONE read-only Isabelle query command against the file's synced state
    and return its output. Allowed command families (enforced server-side):
    thm / term / prop / typ / prf / full_prf, find_theorems / find_consts /
    find_*, and any print_* inspector (print_theorems, print_facts,
    print_statement, print_simpset, ...). Code-executing / IO commands (ML,
    setup, *_file, ...) are rejected. Transient: the proof script is untouched.
    find_theorems and find_consts run as Isabelle's own query operations of the
    same names: they edit nothing, so they also run while a fill job works on the
    file, and their output has no proof state after it; every other command is
    inserted, read and removed again.
    """
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        timeout_advice(
            await pool.read(
                binding, lambda c, sid: c.diagnostic(sid, command, lease_id=binding.lease_id)
            ),
            TOOLS.memory_status,
        )
    )


@synced_tool()
async def isabelle_local_facts(file_path: str, ctx: Optional[Context] = None) -> str:
    """Isabelle's `theorems` print at the file tip, as one block: in a proof the
    local facts under "local facts:", outside a proof the theorems the last
    command added under "theorems:"."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(binding, lambda c, sid: c.get_local_facts(sid, lease_id=binding.lease_id))
    )


@synced_tool()
async def isabelle_global_facts(
    file_path: str,
    limit: int = 100,
    ctx: Optional[Context] = None,
) -> str:
    """Theory-level facts visible at the file tip, sorted by name, capped at
    `limit`."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(
            binding, lambda c, sid: c.get_global_facts(sid, limit=limit, lease_id=binding.lease_id)
        )
    )


@synced_tool()
async def isabelle_hover_info(
    file_path: str,
    line: int,
    column: int,
    ctx: Optional[Context] = None,
) -> str:
    """Hover info for the symbol at (line, column): entity kind + type/statement,
    e.g. `constant "List.list.hd" :: nat list ⇒ nat`, `fact "My.thy.lemma"`,
    `command "lemma"`. {found, range, contents}."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(
            binding, lambda c, sid: c.hover_at(sid, line, column, lease_id=binding.lease_id)
        )
    )


@synced_tool()
async def isabelle_definition(
    file_path: str,
    line: int,
    column: int,
    ctx: Optional[Context] = None,
) -> str:
    """Go-to-definition for the symbol at (line, column). Targets are file
    positions (kind=file) for heap/distribution entities — the file may live in
    the container (e.g. /opt/isabelle/src/HOL/...) or the project dir — or
    in-node line ranges (kind=node) for entities defined in this file.
    """
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(
            binding, lambda c, sid: c.definition_at(sid, line, column, lease_id=binding.lease_id)
        )
    )


@synced_tool()
async def isabelle_sledgehammer(
    file_path: str,
    line: Optional[int] = None,
    subgoal: int = 1,
    timeout_s: int = 30,
    ctx: Optional[Context] = None,
) -> str:
    """Sledgehammer the open goal — at the file tip (no `line`) or at a specific
    1-based `line` (positioned; optional 1-based `subgoal`). Returns proof-method
    suggestions; paste a suggestion from `suggestions` / `results` verbatim into the file (or
    test it first with isabelle_multi_attempt). {found, results} or {found:false, error:'no
    open goal at line N'}. The server bounds concurrent sledgehammers globally.
    Each proof found is checked by Isabelle's record of its own closed theorem: one that rests
    on a theorem still containing `sorry`, or that could not be checked (it uses a fact whose
    own proof failed, or its replay did not close its subgoal), is no proof and is never offered:
    it is never in `suggestions`,
    `results` or `raw_output`, only in `rests_on_sorry` ({method, lemmas, reason}), where
    `lemmas` names the sorried theorems and `reason` why it could not be checked; `found` /
    `success` is false unless another proof rests on none. Never paste a `rests_on_sorry`
    method: prove or fix what it names first.
    """
    binding, _ = await _bound_synced(file_path, ctx)
    if line is None:
        return _j(
            timeout_advice(
                sledgehammer_answer(
                    await pool.read(
                        binding,
                        lambda c, sid: c.sledgehammer(
                            sid, timeout_s=timeout_s, lease_id=binding.lease_id
                        ),
                    )
                ),
                TOOLS.memory_status,
            )
        )
    return _j(
        sledgehammer_answer(
            await pool.read(
                binding,
                lambda c, sid: c.sledgehammer_at(
                    sid, line, subgoal=subgoal, timeout_s=timeout_s, lease_id=binding.lease_id
                ),
            )
        )
    )


# ------------------------------------------------------- checkpoints / history


@synced_tool()
async def isabelle_checkpoint(file_path: str, ctx: Optional[Context] = None) -> str:
    """Save a checkpoint of the file session's proof state; returns
    {checkpoint_id, timestamp}."""
    binding, _ = await _bound_synced(file_path, ctx)
    return _j(
        await pool.read(binding, lambda c, sid: c.save_checkpoint(sid, lease_id=binding.lease_id))
    )


@tool()
async def isabelle_restore(
    file_path: str,
    checkpoint_id: int,
    ctx: Optional[Context] = None,
) -> str:
    """Restore a previously saved checkpoint on the file session."""
    binding = await pool.get_binding(file_path, ctx=ctx)
    return _j(
        await pool.call(
            binding,
            lambda c, sid: c.restore_checkpoint(sid, checkpoint_id, lease_id=binding.lease_id),
        )
    )


@tool()
async def isabelle_rollback(file_path: str, ctx: Optional[Context] = None) -> str:
    """Roll back the most recent edit on the file session. NOTE: a failed
    load/attempt never persists on the file session — rollback is only for
    retracting state created by checkpoints/exploration past the file tip.
    """
    binding = await pool.get_binding(file_path, ctx=ctx)
    try:
        return _j(
            await pool.call(binding, lambda c, sid: c.rollback(sid, lease_id=binding.lease_id))
        )
    except Exception as e:  # noqa: BLE001
        return _j({"success": False, "error": str(e)})


@tool()
async def isabelle_history(file_path: str, ctx: Optional[Context] = None) -> str:
    """Command history of the file session (commands executed since creation)."""
    binding = await pool.get_binding(file_path, ctx=ctx)
    return _j(
        await pool.read(binding, lambda c, sid: c.get_history(sid, lease_id=binding.lease_id))
    )


@tool()
async def isabelle_last_report(file_path: str, ctx: Optional[Context] = None) -> str:
    """The retained report of the most recent sync/verification of this file
    (per-command status with ranges)."""
    binding = await pool.get_binding(file_path, ctx=ctx)
    return _j(
        await pool.read(binding, lambda c, sid: c.get_last_report(sid, lease_id=binding.lease_id))
    )


# ------------------------------------------------------------ scratch execution


@synced_tool()
async def isabelle_multi_attempt(
    file_path: str,
    line: int,
    candidates: List[str],
    timeout: Optional[float] = None,
    ctx: Optional[Context] = None,
) -> str:
    """Try several proof-step candidates at a position, each on an ISOLATED warm
    scratch session — the file and its session are never modified.

    Takes the file's text BEFORE `line` (1-based), appends each candidate, and
    verifies it (per-command report). Candidates run concurrently (bounded by
    ISABELLE_MCP_LSP_MAX_PARALLEL and the scratch pool size). Per candidate:
    success / proof_open / pending_qed / used_sorry / timed_out and the failed
    or still-running commands with messages. Lines in `failed` are
    candidate-relative (candidate line 1 = file line `line`). MEMORY: a
    candidate result with error memory_pressure, or a memory_reminder on the
    answer, means the prover server is short of memory — follow its advice
    (isabelle_release_idle() frees what you hold); its `state` says what the
    candidate left and `retry: unknown` that the server cannot tell whether a
    retry helps: whether to call again is yours to decide; if the advice says
    the memory is held by others, stop and tell the user. A candidate whose
    warm scratch session was gone answers `session_gone` (nothing ran; your next
    call takes a fresh one). The MCP never repeats a call for you.
    """
    binding, _ = await _bound_synced(file_path, ctx)
    text = binding.cached_text or ""
    prefix = attempt_prefix(text, line)
    c = await pool.client()
    imports, suggested = await header_fields(c, text)
    key = pool.scratch.scratch_key(
        binding.task_group, binding.heap_session, imports, field_for(suggested)
    )
    budget = timeout or Config.ATTEMPT_TIMEOUT
    cap = max(1, min(Config.MAX_PARALLEL, len(candidates)))
    sem = asyncio.Semaphore(cap)

    async def try_one(candidate: str) -> Dict[str, Any]:
        async with sem:
            try:
                # The bracket ALWAYS returns the scratch slot (also on cancellation)
                # — see ScratchPool.scratch_session.
                rep_result = await pool.scratch.with_scratch(
                    key,
                    lambda sid, lease: c.load_document(
                        sid, prefix + candidate, report=True, timeout=budget, lease_id=lease
                    ),
                )
                rep = rep_result.get("report") or {}
                bad = []
                for cmd in rep.get("commands", []) or []:
                    if cmd.get("status") in ("failed", "running"):
                        msgs = "; ".join(
                            (m.get("text", "") or "")[:200] for m in (cmd.get("messages") or [])
                        )
                        bad.append(
                            {
                                "candidate_line": (cmd.get("line") or 0) - (line - 1),
                                "kind": cmd.get("kind"),
                                "status": cmd.get("status"),
                                "messages": msgs,
                            }
                        )
                return {  # the load's own verdict first: a strict refusal has a clean report
                    "candidate": candidate,
                    "success": rep_result.get("success", rep.get("success")),
                    "proof_open": rep.get("proof_open"),
                    "pending_qed": rep.get("pending_qed"),
                    "used_sorry": rep_result.get("used_sorry", rep.get("used_sorry")),
                    "timed_out": rep.get("timed_out"),
                    "failed": bad,
                    **_verdict(rep_result, SCRATCH_DISCARDED),
                }
            except httpx.HTTPStatusError as e:
                if is_not_found(e):  # the warm session was gone: not repeated
                    return {"candidate": candidate, **scratch_gone(e, SCRATCH_TOOLS)}
                # A memory 503 (the scratch create is the gated call) becomes the
                # structured candidate: error=memory_pressure + advice,
                # on the caller's own sessions (its connection).
                return {
                    "candidate": candidate,
                    **translate_http_error(
                        e,
                        pool.registry,
                        pool.conn_key(ctx),
                        tools=SCRATCH_TOOLS,
                        idle_s=Config.ADVICE_IDLE_S,
                    ),
                }
            except Exception as e:  # noqa: BLE001
                return {"candidate": candidate, "error": f"{type(e).__name__}: {e}"}

    results = await asyncio.gather(*(try_one(cand) for cand in candidates))
    return _j(list(results))


@tool()
async def isabelle_run_code(
    chunk: str,
    imports: Optional[List[str]] = None,
    task_group: Optional[str] = None,
    heap_session: Optional[str] = None,
    timeout: Optional[float] = None,
    ctx: Optional[Context] = None,
) -> str:
    """Run an independent Isar snippet on a warm scratch session (never touches
    any file session). A chunk starting with `theory` is treated as a full .thy
    source; anything else runs as the body of a scratch theory importing
    `imports` (default ["Main"]). heap_session runs it in that heap's import
    context. Returns {success, output, error, failed commands}. A warm scratch
    session found gone answers `session_gone` (nothing ran; your next call takes a
    fresh one): the MCP never repeats the call for you."""
    c = await pool.client()
    if imports:
        # An explicit list goes through the same server parse as a header, so
        # the session image is chosen by one definition (suggested_field).
        _, suggested = await header_fields(c, header_text(imports))
    else:
        imports, suggested = await header_fields(c, chunk)
        imports = imports or ["Main"]
    key = pool.scratch.scratch_key(task_group, heap_session, imports, field_for(suggested))
    budget = timeout or Config.ATTEMPT_TIMEOUT
    try:
        # The bracket ALWAYS returns the scratch slot (also on cancellation).
        if chunk.lstrip().startswith("theory"):
            result = await pool.scratch.with_scratch(
                key,
                lambda sid, lease: c.load_document(
                    sid, chunk, report=True, timeout=budget, lease_id=lease
                ),
            )
        else:
            result = await pool.scratch.with_scratch(
                key,
                lambda sid, lease: c.load_document(
                    sid,
                    chunk,
                    thy_name="Scratch",
                    imports=imports or ["Main"],
                    report=True,
                    timeout=budget,
                    lease_id=lease,
                ),
            )
        rep = result.get("report") or {}
        bad = [
            {
                "line": cmd.get("line"),
                "kind": cmd.get("kind"),
                "status": cmd.get("status"),
                "messages": "; ".join(
                    (m.get("text", "") or "")[:200] for m in (cmd.get("messages") or [])
                ),
            }
            for cmd in rep.get("commands", []) or []
            if cmd.get("status") in ("failed", "running")
        ]
        return _j(
            {
                "success": result.get("success"),
                "output": result.get("output"),
                "error": result.get("error"),
                "proof_open": rep.get("proof_open"),
                "used_sorry": rep.get("used_sorry"),
                "failed": bad,
                **_verdict(result, SCRATCH_DISCARDED),  # the contract's words
            }
        )
    except httpx.HTTPStatusError as e:  # advice on the caller's own sessions (see multi_attempt)
        if is_not_found(e):  # the warm session was gone: not repeated
            return _j({"success": False, **scratch_gone(e, SCRATCH_TOOLS)})
        return _j(
            {
                "success": False,
                **translate_http_error(
                    e,
                    pool.registry,
                    pool.conn_key(ctx),
                    tools=SCRATCH_TOOLS,
                    idle_s=Config.ADVICE_IDLE_S,
                ),
            }
        )
    except Exception as e:  # noqa: BLE001
        return _j({"success": False, "error": f"{type(e).__name__}: {e}"})


# ------------------------------------------------------------------ heap tools


@tool()
async def isabelle_build_heap(
    task_group: str,
    project: str,
    session_name: Optional[str] = None,
    ctx: Optional[Context] = None,
) -> str:
    """Build (or rebuild) the verified heap for a project dir (its top-level
    .thy files) under a task group — `isabelle build -b`; build passing IS the
    verification gate. Long-running. Then open files with
    isabelle_open(file_path, task_group=..., heap_session=<name>)."""
    c = await pool.client()
    try:
        return _j(await c.heap_build(task_group, project, session_name=session_name))
    except httpx.HTTPStatusError as e:
        if e.response is not None and (e.response.status_code == 503 or _has_contract(e)):
            # memory 503, 409 heap_busy (with its memory_scope): their contract
            return _j(
                translate_http_error(
                    e, pool.registry, pool.conn_key(ctx), tools=TOOLS, idle_s=Config.ADVICE_IDLE_S
                )
            )
        return _j(_heap_error(e))
    except Exception as e:  # noqa: BLE001
        return _j(_heap_error(e))


def _has_contract(e: httpx.HTTPStatusError) -> bool:
    """The failure carries the caller contract's ``retry`` word (409 ``heap_busy``, ...)."""
    try:
        body = e.response.json()
    except Exception:  # pylint: disable=broad-exception-caught
        return False
    return isinstance(body, dict) and isinstance(body.get("retry"), str)


def _heap_error(e: Exception) -> Dict[str, Any]:
    """A heap build's failure other than the memory 503: the server's detail and status."""
    status = getattr(getattr(e, "response", None), "status_code", None)
    try:
        detail = e.response.json().get("detail", "")  # type: ignore[attr-defined]
    except Exception:  # pylint: disable=broad-exception-caught
        detail = str(e)
    return {"error": detail, "status_code": status}


@tool()
async def isabelle_heap_status(
    task_group: Optional[str] = None,
    project: Optional[str] = None,
    ctx: Optional[Context] = None,
) -> str:
    """Heap status. With project (+task_group): the full manifest (theory
    files with sha256/mtime, ROOT text, fingerprint, status, build log tail).
    Otherwise: the pool listing (one group, or all groups) PLUS
    `available_heaps` — every base session image on disk (HOL-Analysis,
    distribution heaps, pool-built), so you can see what sessions can start
    from before naming heap_session/field anywhere."""
    c = await pool.client()
    if project is not None and task_group is not None:
        return _j(await c.get_heap(task_group, project))
    listing = await c.list_heaps(task_group)
    try:
        listing["available_heaps"] = (await c.list_available_heaps()).get("heaps", [])
    except Exception:  # noqa: BLE001 -- pool listing alone is still useful
        listing["available_heaps"] = None
    return _j(listing)


def main() -> None:
    if Config.TRANSPORT == "streamable-http":  # the app's end closes the scratch pool
        run_http(mcp, pool.connections)
    else:  # stdio; a SIGTERM releases the file sessions first
        run_stdio(mcp, pool.connections)


if __name__ == "__main__":
    main()
