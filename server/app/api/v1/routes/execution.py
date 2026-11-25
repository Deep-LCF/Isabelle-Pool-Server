"""Execution: small-step commands, verify_chunk, whole-document load, theory
entry, the lease-free big-step build, and the stateless header parser."""
import asyncio
import time
from typing import Any, Optional

from fastapi import APIRouter

from server.app.core.config import Logging
from server.app.errors import (BackendRunningTimeout, ImportsNotCovered, Refused, Retry, SessionError,
                               SessionNotFound, SessionPoisoned, State)
from server.app.core.validate import validate_import_name
from server.app.core.logging import get_logger, logging_context
from server.app.gateway.backend_waits import (
    POISONED_TEXT,
    discard_state_unknown,
)
from server.app.errors import ERROR_KIND_PROBE_FAILED, ERROR_KIND_SESSION_POISONED
from server.app.smallstep.import_coverage import as_header_failed, header_error_text, uncovered_imports
from server.app.services import memory_suspension
from server.app.strict import strict_steps
from server.app.services.build_memory import KILLED_TEXTS
from server.app.smallstep.session_ops import op_wait_s, run_op
from server.app.errors import ERROR_KIND_MEMORY, ERROR_KIND_PROVER_DIED
from server.app.smallstep.theory_parsing import parse_theory_header, suggested_field

from ..outcomes import (
    KEPT_NOTE, KEPT_RUNNING_NOTE, RESET_EMPTY_TEXT, RESET_OUTPUT,
    RESET_TIMEOUT_TEXT, STEP_UNCHANGED, bigstep_outcome, chunk_failure_text, chunk_outcome,
    document_outcome, enter_note, session_note, step_outcome)
from ..deps import AddingSession, LeasedSession, SessionManagerDep
from server.app.services.memory_hooks import (
    PROVER_DIED_TEXT,
    first_error_text,
    kind_for,
    override_error,
    run_with_memory_hooks,
)
from ..schemas.API_models import (
    BigStepTheoryRequest,
    ChunkVerifyRequest,
    ChunkVerifyResponse,
    CommandMessage,
    CommandRequest,
    CommandResponse,
    CommandStatus,
    DocumentLoadRequest,
    DocumentLoadResponse,
    EnterTheoryRequest,
    ParseTheoryHeaderRequest,
    ParseTheoryHeaderResponse,
)
from ..serializers import parse_command_range, preview

router = APIRouter(tags=["execution"])
logger = get_logger(__name__)


async def _died_of_memory(session: Any, manager: Any, override: Optional[str], began: float,
                          what: str) -> None:
    """A prover that died after Poly/ML's out-of-store line: a memory error, its session
    discarded (round 2 fixes F2, L9), ``retry: unknown`` (owner Q4 (a): ``state: discarded``
    says the session is gone; whether a new one helps, the caller decides from the facts);
    otherwise the call keeps its prover_died answer."""
    if override != ERROR_KIND_PROVER_DIED:
        return
    line = await asyncio.to_thread(memory_suspension.store_line, session, began)
    if line is not None:
        raise await memory_suspension.failed(manager, what=what, state=State.DISCARDED,
                                             error_text=line, session=session)


@router.post("/api/v1/sessions/{session_id}/commands", response_model=CommandResponse)
async def execute_command(
    request: CommandRequest, session: AddingSession, session_manager: SessionManagerDep
):
    logger.info(
        "executing command timeout=%s preview=%s",
        request.timeout,
        preview(request.command, Logging.COMMAND_PREVIEW_CHARS),
    )
    # Dead-prover check + memory probe in the same worker thread (plan §2.B):
    # a dead prover can answer a step with stale output, so its result is
    # overridden to a failure and the session discarded.
    # U16: the strict door before the step, the oracle walk after it (strict_steps).
    began = time.time()  # the prover's out-of-store lines since then are this call's (F2)

    def step() -> Any:  # a memory error: the step is undone in its own operation (decision 1)
        out, verdict = strict_steps.guarded(
            session, request.command,
            lambda: run_with_memory_hooks(
                lambda: session.execute_command(request.command, request.timeout),
                session, session_manager),
            kept=lambda out: bool(getattr(out[0], "success", False)), ran=lambda out: out[1] is None,
            ok=lambda out: bool(getattr(out[0], "success", False)),
            in_node=lambda out: bool(getattr(out[0], "in_node", False)))
        return out, verdict, memory_suspension.step_undone(session, session_manager, out, verdict,
                                                           since=began)

    (result, override), verdict, memory = await run_op(session, step, op_wait_s(request.timeout))
    if memory is not None:  # 503, every session suspended (owner, round 2 decision 1)
        raise await memory_suspension.failed(session_manager, what="a step", state=memory[0],
                                             error_text=memory[1], session=session)
    await _died_of_memory(session, session_manager, override, began, "a step")
    logger.info(
        "command finished success=%s execution_time=%s",
        getattr(result, "success", False),
        float(getattr(result, "execution_time", 0.0) or 0.0),
    )
    success = bool(getattr(result, "success", False)) and override is None
    error = override_error(override, getattr(result, "error", None))
    if verdict.error and not override:  # strict: an oracle, or a walk that failed (rolled back)
        success, error, override = False, verdict.error, verdict.error_kind
    state, retry = step_outcome(success, result, override, verdict)
    return CommandResponse(
        success=success,
        output=getattr(result, "output", None),
        error=error,
        error_kind=kind_for(error, session_manager, override=override,  # its timed_out (B6)
                           timed_out=bool(getattr(result, "timed_out", False))),
        subgoal_error=getattr(result, "subgoal_error", None),
        subgoals=[] if verdict.rolled_back else (getattr(result, "subgoals", []) or []),  # IR-50
        execution_time=float(getattr(result, "execution_time", 0.0) or 0.0),
        messages=getattr(result, "messages", []) or [],
        used_sorry=verdict.used_sorry,
        oracles=verdict.oracles,
        failed_proofs=strict_steps.failed_proofs(verdict),
        state=state, retry=retry,
        note=session_note(session, state, retry,
                          KEPT_NOTE if state == State.KEPT.value else verdict.note),
    )


@router.post("/api/v1/sessions/{session_id}/verify_chunk", response_model=ChunkVerifyResponse)
async def verify_chunk(
    request: ChunkVerifyRequest,
    session: AddingSession,
    session_manager: SessionManagerDep,
):
    logger.info(
        "verify_chunk timeout=%s preview=%s",
        request.timeout,
        preview(request.chunk, Logging.COMMAND_PREVIEW_CHARS),
    )
    began = time.time()  # the prover's out-of-store lines since then are this call's (F2)

    def chunk_kept(out: Any) -> bool:  # a failing chunk was rolled back by the backend
        rep = (out[0] or {}).get("report", {}) or {}
        return bool(rep.get("success")) and not rep.get("error")

    (result, override), verdict = await run_op(session, lambda: strict_steps.guarded(
        session, request.chunk,
        lambda: run_with_memory_hooks(
            lambda: session.verify_chunk(request.chunk, request.timeout),
            session, session_manager),
        kept=chunk_kept, ran=lambda out: out[1] is None, ok=chunk_kept,
        own_sorry=lambda out: bool(((out[0] or {}).get("report") or {}).get("used_sorry"))),
        op_wait_s(request.timeout))
    report = (result or {}).get("report", {}) or {}
    commands = [
        CommandStatus(
            index=int(c.get("i", 0)),
            line=int(c.get("line", 0)),
            node_line=c.get("node_line"),
            kind=str(c.get("kind", "")),
            status=str(c.get("status", "unprocessed")),
            range=parse_command_range(c.get("range")),
            messages=[CommandMessage(sev=str(m.get("sev", "")), text=str(m.get("text", "")))
                      for m in (c.get("messages", []) or [])],
        )
        for c in (report.get("commands", []) or [])
    ]
    timed_out = bool(report.get("timed_out", False))
    # a chunk rolled back after its report describes no state (IR-50)
    proof_open = bool(report.get("proof_open", False)) and not verdict.rolled_back
    pending_qed = bool(report.get("pending_qed", False)) and not verdict.rolled_back
    used_sorry = bool(report.get("used_sorry", False)) or verdict.used_sorry
    stuck_line = next((c.line for c in commands if c.status == "running"), None)
    # A report `error` fails the chunk even when every command is ok: a post-report probe
    # failed and the chunk was rolled back (REPL-11). Without this a discarded chunk read
    # as proved.
    success = ((not timed_out) and len(commands) > 0 and all(c.status == "ok" for c in commands)
               and not report.get("error") and bool(report.get("success", True)))
    error_text = report.get("error") or first_error_text(report.get("commands"))
    if report.get("state_unknown") and not override:  # rollback failed too: discard (D1)
        await asyncio.to_thread(discard_state_unknown, session, session_manager, "verify_chunk")
        override = ERROR_KIND_SESSION_POISONED
    elif report.get("probe_error") and not override:
        override = ERROR_KIND_PROBE_FAILED
    if override == ERROR_KIND_PROVER_DIED:
        success, error_text = False, PROVER_DIED_TEXT
    elif verdict.error and not override:  # strict: an oracle (the chunk was rolled back)
        success, error_text, override = False, verdict.error, verdict.error_kind
        report = {**report, "error": verdict.error}
    error_kind = kind_for(
        error_text, session_manager, timed_out=timed_out, override=override
    )
    state, retry = chunk_outcome(success, report, override)
    await _died_of_memory(session, session_manager, override, began, "a chunk")
    memory = None if success or override else (  # the prover's own line first (F2)
        await asyncio.to_thread(memory_suspension.store_line, session, began)
        or memory_suspension.report_line(report, session_manager))
    if memory is not None:  # the backend rolled the chunk back; 503 (round 2 decision 1)
        raise await memory_suspension.failed(session_manager, what="a chunk", session=session,
                                             state=State(state or "rolled_back"), error_text=memory)
    chunk_error = override_error(override, report.get("error") or (  # a failure says why (G11)
        None if success else chunk_failure_text(report, error_text)))
    if override == ERROR_KIND_SESSION_POISONED and chunk_error and POISONED_TEXT not in chunk_error:
        chunk_error = f"{chunk_error}; {POISONED_TEXT}"  # the session was discarded (G17)
    logger.info(
        "verify_chunk done success=%s proof_open=%s pending_qed=%s used_sorry=%s timed_out=%s commands=%s stuck_line=%s",
        success, proof_open, pending_qed, used_sorry, timed_out, len(commands), stuck_line,
    )
    return ChunkVerifyResponse(
        success=success,
        proof_open=proof_open,
        pending_qed=pending_qed,
        used_sorry=used_sorry,
        timed_out=timed_out,
        stuck_line=stuck_line,
        commands=commands,
        execution_time=float((result or {}).get("execution_time", 0.0) or 0.0),
        oracles=verdict.oracles,
        failed_proofs=strict_steps.failed_proofs(verdict),
        error=chunk_error,
        error_kind=error_kind,
        state=state, retry=retry, note=session_note(session, state, retry, verdict.note),
    )


@router.put("/api/v1/sessions/{session_id}/document", response_model=DocumentLoadResponse)
async def load_document(
    request: DocumentLoadRequest,
    session: AddingSession,
    session_manager: SessionManagerDep,
):
    """Replace the session's whole document with ``text`` (the file-sync primitive
    for read-only, file-mirroring clients). Resets the backend document and all
    session bookkeeping, then re-enters the theory and issues the text as one
    edit. See DocumentLoadRequest for the two header modes."""
    logger.info(
        "load_document requested thy_name=%s imports=%s report=%s preview=%s",
        request.thy_name,
        request.imports,
        request.report,
        preview(request.text, Logging.COMMAND_PREVIEW_CHARS),
    )
    began = time.time()  # the prover's out-of-store lines since then are this call's (F2)

    def load_and_report() -> Any:  # the report is read inside the operation (SRV-31)
        try:
            out = run_with_memory_hooks(lambda: session.load_document(
                request.text, request.thy_name, request.imports, request.timeout, request.report,
            ), session, session_manager)
        except BackendRunningTimeout as exc:  # strict: discarded, never kept unchecked (IR-48)
            strict_steps.ran_unchecked(session, exc)
        rep = (session.last_chunk_report or {}).get("report")
        memory = memory_suspension.load_undone(session, session_manager, out, rep, since=began)
        if memory is not None:  # (owner, round 2 decision 1)
            return out, rep, session.entered_thy, memory
        verdict = (strict_steps.check_document(  # U16: the door and the walk, after the load
            session, own_sorry=bool((rep or {}).get("used_sorry")),
            ok=bool(getattr(out[0], "success", False)),
            timed_out=bool((rep or {}).get("timed_out")))  # strict: reset, never kept (V5)
            if out[1] is None else strict_steps.Verdict(used_sorry=True, oracles=None))
        return out, rep, session.entered_thy, verdict

    (result, override), report, theory, verdict = await run_op(  # a load resets by itself (A3)
        session, load_and_report, op_wait_s(request.timeout), resets=True)
    if isinstance(verdict, str):  # out of memory: the document was reset (round 2 decision 1)
        raise await memory_suspension.failed(session_manager, what="a document load",
                                             state=State.RESET, error_text=verdict, session=session)
    await _died_of_memory(session, session_manager, override, began, "a document load")
    logger.info(
        "load_document finished success=%s execution_time=%s",
        getattr(result, "success", False),
        float(getattr(result, "execution_time", 0.0) or 0.0),
    )
    success = bool(getattr(result, "success", False)) and override is None
    error = override_error(override, getattr(result, "error", None))
    if verdict.error and not override:  # strict: refused, so the document was reset (IR-42:
        success, error, override = False, verdict.error, verdict.error_kind  # before the probe)
    elif not override and (report or {}).get("probe_error"):  # proof_open unknown, REPL-11
        override = ERROR_KIND_PROBE_FAILED
    kept_running = getattr(session, "background_since", None) is not None
    state, retry = document_outcome(success, verdict, override, report, kept_running, result)
    if state == State.RESET.value and retry == Retry.LARGER_TIMEOUT.value and not verdict.error:
        error = RESET_TIMEOUT_TEXT  # not the step's "rolled back, the document is unchanged" (G13)
    elif state == State.RESET.value and not verdict.error:  # nothing inserted (audit F12)
        error = f"{error or 'the load inserted nothing'}; {RESET_EMPTY_TEXT}"
    output = getattr(result, "output", None)
    if state == State.RESET.value and isinstance(output, str):  # the step's words (re-audit G6)
        output = output.replace(STEP_UNCHANGED, RESET_OUTPUT)
    return DocumentLoadResponse(
        success=success,
        theory=theory,
        output=output,
        error=error,
        error_kind=kind_for(error, session_manager, override=override),
        execution_time=float(getattr(result, "execution_time", 0.0) or 0.0),
        used_sorry=verdict.used_sorry,
        oracles=verdict.oracles,
        failed_proofs=strict_steps.failed_proofs(verdict),
        report=report if request.report else None,
        state=state, retry=retry,
        note=KEPT_RUNNING_NOTE if state == State.KEPT.value and kept_running else verdict.note,
    )


@router.get("/api/v1/sessions/{session_id}/last_report")
async def get_last_report(session: LeasedSession):
    """The retained report of the session's MOST RECENT verify_chunk call
    (success or failure). 404 until the first verify_chunk. Cleared by
    load_document; NOT cleared by rollback/restore."""
    if session.last_chunk_report is None:
        raise Refused(404, "no_report", "no verify_chunk report on this session: none was sent "
                      "since the session started or since the last document load, which clears "
                      "it", State.UNCHANGED, Retry.NEVER)
    logger.debug("returning last verify_chunk report")
    return session.last_chunk_report


@router.post("/api/v1/sessions/{session_id}/enter_theory/{theory_name}")
async def enter_theory(
    theory_name: str,
    session: AddingSession,
    session_manager: SessionManagerDep,
    request: Optional[EnterTheoryRequest] = None,
):
    # The name is spliced into a generated `theory <name> imports … begin` header
    # (session.py::_build_theory_header), so it gets the import-name character
    # policy: a quote / newline / `;` here injected further Isar commands past
    # the code-execution guard (found by tests/test_security_inputs.py, TEST-1).
    try:
        validate_import_name(theory_name)
    except ValueError as e:
        raise Refused(422, "invalid_theory_name", f"{e}; nothing was entered", State.UNCHANGED,
                      Retry.CHANGE_INPUT) from None
    imports = request.imports if request else None
    logger.info("entering theory theory_name=%s imports=%s", theory_name, imports)
    if imports:  # the session's context is fixed at acquisition: refuse, not ignore
        uncovered = await run_op(session, lambda: uncovered_imports(session, imports), op_wait_s())
        if uncovered:
            raise ImportsNotCovered(uncovered, list(getattr(session, "theories", [])))
    try:
        budget = request.timeout if request else None  # a header that timed out names it (G37)
        _, override = await run_op(  # the hook is the first chance to learn the ML pid
            session, lambda: run_with_memory_hooks(
                lambda: session.enter_thy(theory_name, timeout=budget, imports=imports),
                session, session_manager), op_wait_s(budget))
    except SessionError as exc:  # a rejected header is the client's input: 422
        own = type(exc) is SessionError  # pylint: disable=unidiomatic-typecheck  (the header's)
        if own and memory_suspension.memory_error(header_error_text(str(exc)), session_manager,
                                                  timed_out=bool(exc.timed_out)):  # A2
            raise await memory_suspension.failed(session_manager, what="a theory entry", session=session,
                                                 state=State.ROLLED_BACK, error_text=str(exc)) from None
        raise as_header_failed(exc) from None
    if override == ERROR_KIND_SESSION_POISONED:  # discarded by the hook: 404 saying why (SRV-28)
        raise SessionPoisoned(POISONED_TEXT)
    if (
        override
    ):  # the session IS gone: 404, so no client continues on it (review bb1ec6b S3)
        raise SessionNotFound(PROVER_DIED_TEXT)
    answer = {"success": True, "message": f"Entered theory {theory_name}", "imports": imports}
    note = enter_note(session)  # the sweep reset the document before this entry (review CR-2)
    return {**answer, "note": note} if note else answer


@router.post("/api/v1/sessions/bigstep", response_model=CommandResponse)
async def execute_big_step(request: BigStepTheoryRequest, session_manager: SessionManagerDep):
    result = await session_manager.verify_big_step_build(
        theory_name=request.theory_name,
        theory=request.theory,
        dependencies=request.dependencies,
        field=request.field,
        timeout=request.timeout,
    )
    # big-step keeps nothing: a failure leaves no state (G31); its memory error comes from process
    # facts only, never the log's text (second fix round B1, MEM3-1)
    error_kind = result.error_kind
    if error_kind == ERROR_KIND_MEMORY:  # no verdict: 503, every session suspended (decision 1)
        raise await memory_suspension.failed(  # killed by signal 9: the server's memory (B1)
            session_manager, what="a big-step build", state=State.UNCHANGED, error_text=result.error,
            scope_hint="container" if result.error in KILLED_TEXTS else None)
    state, retry, note = bigstep_outcome(result.success, result.retry, error_kind)
    return CommandResponse(
        success=result.success,
        output=result.output,
        error=result.error,
        error_kind=error_kind,
        subgoals=result.subgoals,
        execution_time=result.execution_time,
        mode=result.mode,
        theory_verified=result.theory_verified,
        used_sorry=None, oracles=None, failed_proofs=None,  # no walk ran (isolation B4, P2)
        state=state, retry=retry, note=note,
    )


@router.post("/api/v1/parse_theory_header", response_model=ParseTheoryHeaderResponse)
async def parse_theory_header_endpoint(request: ParseTheoryHeaderRequest):
    """Stateless canonical theory-header parse (no session, no lease).

    The one parser every consumer should use: comments (nested) are stripped
    first, then the `theory <name> imports <...> begin` header is anchored —
    so a leading `(* TASK: ... *)`-style comment can never pollute the import
    list (isabelle-pool-server-header-imports-issue.md)."""
    with logging_context():
        name, imports = parse_theory_header(request.text)
        return ParseTheoryHeaderResponse(
            theory_name=name,
            imports=imports,
            suggested_field=suggested_field(imports),
        )
