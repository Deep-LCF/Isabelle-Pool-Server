"""Execution: small-step commands, verify_chunk, whole-document load, theory
entry, the lease-free big-step build, and the stateless header parser."""

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Request

from server.app.core.config import Logging
from server.app.core.logging import get_logger, logging_context
from server.app.core.validate import validate_import_name
from server.app.errors import (
    ERROR_KIND_MEMORY,
    ERROR_KIND_PROBE_FAILED,
    ERROR_KIND_SESSION_POISONED,
    PROVER_ENDED,
    BackendRunningTimeout,
    GatewayUnavailable,
    HeaderTimedOut,
    ImportsNotCovered,
    ProverEnded,
    Refused,
    Retry,
    SessionError,
    SessionPoisoned,
    State,
)
from server.app.gateway.backend_waits import (
    POISONED_TEXT,
    discard_state_unknown,
    read_wait_s,
)
from server.app.memory import memory_error, prover_records
from server.app.memory.memory_hooks import (
    Call,
    first_error_text,
    override_error,
    run_with_memory_hooks,
    window,
)
from server.app.memory.timeout_facts import timeout_facts
from server.app.smallstep.import_coverage import (
    as_header_failed,
    is_header_failure,
    uncovered_imports,
)
from server.app.smallstep.session_ops import op_wait_s, run_op
from server.app.smallstep.theory_parsing import read_header
from server.app.strict import strict_steps

from ..answers import JSON_DUMPS
from ..deps import EditingSession, LeasedSession, SessionManagerDep, get_session_manager
from ..outcomes import (
    KEPT_NOTE,
    KEPT_RUNNING_NOTE,
    RESET_EMPTY_TEXT,
    RESET_OUTPUT,
    RESET_TIMEOUT_TEXT,
    STEP_UNCHANGED,
    bigstep_outcome,
    chunk_failure_text,
    chunk_outcome,
    document_outcome,
    ended_fields,
    enter_note,
    session_note,
    step_outcome,
)
from ..schemas.answer_fields import (
    FILL_IN_FLIGHT,
    LEASE_INVALID,
    MEMORY_PRESSURE,
    SESSION_NOT_FOUND,
    failures,
)
from ..schemas.execution_models import (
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
    EnterTheoryResponse,
    LastReportResponse,
    ParseTheoryHeaderRequest,
    ParseTheoryHeaderResponse,
)
from ..serializers import parse_command_range, preview
from ..tags import Tag

router = APIRouter()
logger = get_logger(__name__)


async def header_answer(
    session_manager: Any,
    session: Any,
    exc: SessionError,
    got: prover_records.StoreRead,
    what: str,
    reset: bool,
) -> SessionError:
    """The answer for a server-built theory header that failed, for the theory entry and the
    document load alike (``reset``: the load reset the document before its header). Poly/ML's
    out-of-store line since the call began (read in the call's operation, ``got``) makes it the
    memory error (503); else Isabelle's refusal (422) or the header step's own timeout (504, with
    the facts every timed-out answer carries); an unreadable record is said so."""
    if got.line is not None:
        return await memory_error.failed(
            session_manager,
            what=what,
            session=session,
            state=State.RESET if reset else State.ROLLED_BACK,
            error_text=got.line,
        )
    if not got.readable:
        exc.error = f"{exc.error}; {prover_records.UNREAD_STORE}"
    refused = as_header_failed(exc, reset=reset)
    if isinstance(refused, HeaderTimedOut):
        refused = refused.with_facts(
            await timeout_facts(session_manager, session, Retry.LARGER_TIMEOUT.value)
        )
    return refused


@router.post(
    "/api/v1/sessions/{session_id}/commands", tags=[Tag.EXECUTE], response_model=CommandResponse
)
async def execute_command(
    request: CommandRequest, session: EditingSession, session_manager: SessionManagerDep
):
    logger.info(
        "executing command timeout=%s preview=%s",
        request.timeout,
        preview(request.command, Logging.COMMAND_PREVIEW_CHARS),
    )
    # A prover found dead is the hooks' (memory_hooks): they raise the judged answer.
    # The strict door before the step, the oracle walk after it (strict_steps).

    def step() -> Any:  # a memory error: the step is undone in its own operation
        out, verdict = strict_steps.guarded(
            session,
            request.command,
            lambda: run_with_memory_hooks(
                lambda: session.execute_command(request.command, request.timeout),
                session,
                session_manager,
                Call("a step", reports=True),
            ),
            kept=lambda out: bool(getattr(out[0], "success", False)),
            ran=lambda out: out[1] is None,
            ok=lambda out: bool(getattr(out[0], "success", False)),
            in_node=lambda out: bool(getattr(out[0], "in_node", False)),
        )
        return out, verdict, memory_error.step_undone(session, out, verdict, since=window(session))

    try:
        (result, override), verdict, memory = await run_op(
            session, step, op_wait_s(request.timeout)
        )
    except ProverEnded as ended:
        return CommandResponse(**ended_fields(ended), subgoals=[])
    if memory.line is not None:  # 503: this call's own memory error (Poly/ML's line)
        raise await memory_error.failed(
            session_manager,
            what="a step",
            state=memory.state,
            error_text=memory.line,
            session=session,
        )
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
        error_kind=override,
        subgoal_error=getattr(result, "subgoal_error", None),
        subgoals=[] if verdict.rolled_back else (getattr(result, "subgoals", []) or []),
        execution_time=float(getattr(result, "execution_time", 0.0) or 0.0),
        messages=getattr(result, "messages", []) or [],
        used_sorry=verdict.used_sorry,
        oracles=verdict.oracles,
        failed_proofs=strict_steps.failed_proofs(verdict),
        state=state,
        retry=retry,
        note=memory_error.with_unread(
            session_note(
                session, state, retry, KEPT_NOTE if state == State.KEPT.value else verdict.note
            ),
            memory.unread,
        ),
        **await timeout_facts(session_manager, session, retry),
    )


@router.post(
    "/api/v1/sessions/{session_id}/verify_chunk",
    tags=[Tag.EXECUTE],
    response_model=ChunkVerifyResponse,
)
async def verify_chunk(
    request: ChunkVerifyRequest,
    session: EditingSession,
    session_manager: SessionManagerDep,
):
    logger.info(
        "verify_chunk timeout=%s preview=%s",
        request.timeout,
        preview(request.chunk, Logging.COMMAND_PREVIEW_CHARS),
    )

    def chunk_kept(out: Any) -> bool:  # a failing chunk was rolled back by the backend
        rep = (out[0] or {}).get("report", {}) or {}
        return bool(rep.get("success")) and not rep.get("error")

    def chunk() -> Any:  # Poly/ML's line of a failed chunk, in the hooks' window
        out, verdict = strict_steps.guarded(
            session,
            request.chunk,
            lambda: run_with_memory_hooks(
                lambda: session.verify_chunk(request.chunk, request.timeout),
                session,
                session_manager,
                Call("a chunk", reports=True),
            ),
            kept=chunk_kept,
            ran=lambda out: out[1] is None,
            ok=chunk_kept,
            own_sorry=lambda out: bool(((out[0] or {}).get("report") or {}).get("used_sorry")),
        )
        failed = not (out[1] or chunk_kept(out))
        return (
            out,
            verdict,
            (
                prover_records.read_store(session, window(session))
                if failed
                else prover_records.StoreRead()
            ),
        )

    try:
        (result, override), verdict, memory = await run_op(
            session, chunk, op_wait_s(request.timeout)
        )
    except ProverEnded as ended:
        return ChunkVerifyResponse(**ended_fields(ended), commands=[], timed_out=False)
    report = (result or {}).get("report", {}) or {}
    commands = [
        CommandStatus(
            index=int(c.get("i", 0)),
            line=int(c.get("line", 0)),
            node_line=c.get("node_line"),
            kind=str(c.get("kind", "")),
            status=str(c.get("status", "unprocessed")),
            range=parse_command_range(c.get("range")),
            messages=[
                CommandMessage(sev=str(m.get("sev", "")), text=str(m.get("text", "")))
                for m in (c.get("messages", []) or [])
            ],
        )
        for c in (report.get("commands", []) or [])
    ]
    timed_out = bool(report.get("timed_out", False))
    # a chunk rolled back after its report describes no state
    proof_open = bool(report.get("proof_open", False)) and not verdict.rolled_back
    pending_qed = bool(report.get("pending_qed", False)) and not verdict.rolled_back
    used_sorry = bool(report.get("used_sorry", False)) or verdict.used_sorry
    stuck_line = next((c.line for c in commands if c.status == "running"), None)
    # A report `error` fails the chunk even when every command is ok: a post-report probe
    # failed and the chunk was rolled back. Without this a discarded chunk would read as
    # proved.
    success = (
        (not timed_out)
        and len(commands) > 0
        and all(c.status == "ok" for c in commands)
        and not report.get("error")
        and bool(report.get("success", True))
    )
    error_text = report.get("error") or first_error_text(report.get("commands"))
    if report.get("state_unknown") and not override:  # rollback failed too: discard
        await asyncio.to_thread(discard_state_unknown, session, session_manager, "verify_chunk")
        override = ERROR_KIND_SESSION_POISONED
    elif report.get("probe_error") and not override:
        override = ERROR_KIND_PROBE_FAILED
    if verdict.error and not override:  # strict: an oracle (the chunk was rolled back)
        success, error_text, override = False, verdict.error, verdict.error_kind
        report = {**report, "error": verdict.error}
    error_kind = override
    state, retry = chunk_outcome(success, report, override)
    if memory.line is not None and not success and not override:  # the backend rolled it back: 503
        raise await memory_error.failed(
            session_manager,
            what="a chunk",
            session=session,
            state=State(state or "rolled_back"),
            error_text=memory.line,
        )
    chunk_error = override_error(
        override,
        report.get("error")
        or (  # a failure says why
            None if success else chunk_failure_text(report, error_text)
        ),
    )
    if override == ERROR_KIND_SESSION_POISONED and chunk_error and POISONED_TEXT not in chunk_error:
        chunk_error = f"{chunk_error}; {POISONED_TEXT}"  # the session was discarded
    logger.info(
        "verify_chunk done success=%s proof_open=%s pending_qed=%s used_sorry=%s timed_out=%s "
        "commands=%s stuck_line=%s",
        success,
        proof_open,
        pending_qed,
        used_sorry,
        timed_out,
        len(commands),
        stuck_line,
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
        state=state,
        retry=retry,
        note=memory_error.with_unread(
            session_note(session, state, retry, verdict.note), not memory.readable
        ),
        **await timeout_facts(session_manager, session, retry),
    )


@router.put(
    "/api/v1/sessions/{session_id}/document",
    tags=[Tag.EXECUTE],
    response_model=DocumentLoadResponse,
)
async def load_document(
    request: DocumentLoadRequest,
    session: EditingSession,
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

    def load_and_report() -> Any:  # the report is read inside the operation
        try:
            out = run_with_memory_hooks(
                lambda: session.load_document(
                    request.text,
                    request.thy_name,
                    request.imports,
                    request.timeout,
                    request.report,
                ),
                session,
                session_manager,
                Call("a document load", reports=True),
            )
        except BackendRunningTimeout as exc:  # strict: discarded, never kept unchecked
            strict_steps.ran_unchecked(session, exc)
        except SessionError as exc:  # its server-built header failed, after the load's reset
            if not is_header_failure(exc):
                raise
            return (
                None,
                None,
                None,
                (exc, prover_records.read_store(session, window(session))),
                None,
            )
        rep = (session.last_chunk_report or {}).get("report")
        memory = memory_error.load_undone(session, out, rep, since=window(session))
        if memory.line is not None:  # Poly/ML's line: reset, 503
            return out, rep, session.entered_thy, memory.line, memory
        verdict = (
            strict_steps.check_document(  # the door and the walk, after the load
                session,
                own_sorry=bool((rep or {}).get("used_sorry")),
                ok=bool(getattr(out[0], "success", False)),
                timed_out=bool((rep or {}).get("timed_out")),
            )  # strict: reset, never kept
            if out[1] is None
            else strict_steps.Verdict(used_sorry=True, oracles=None)
        )
        return out, rep, session.entered_thy, verdict, memory

    try:
        out, report, theory, verdict, memory = await run_op(  # a load resets by itself
            session, load_and_report, op_wait_s(request.timeout), resets=True
        )
    except ProverEnded as ended:
        return DocumentLoadResponse(**ended_fields(ended), theory=request.thy_name or "")
    if out is None:  # its header failed: the theory entry's answer, after the load's reset
        refused, got = verdict
        raise await header_answer(
            session_manager, session, refused, got, "a document load", reset=True
        ) from None
    result, override = out
    if isinstance(verdict, str):  # out of memory: the document was reset
        raise await memory_error.failed(
            session_manager,
            what="a document load",
            state=State.RESET,
            error_text=verdict,
            session=session,
        )
    logger.info(
        "load_document finished success=%s execution_time=%s",
        getattr(result, "success", False),
        float(getattr(result, "execution_time", 0.0) or 0.0),
    )
    success = bool(getattr(result, "success", False)) and override is None
    error = override_error(override, getattr(result, "error", None))
    if verdict.error and not override:  # strict: refused, so the document was reset (read
        success, error, override = False, verdict.error, verdict.error_kind  # before the probe)
    elif not override and (report or {}).get("probe_error"):  # proof_open unknown
        override = ERROR_KIND_PROBE_FAILED
    kept_running = getattr(session, "background_since", None) is not None
    state, retry = document_outcome(success, verdict, override, report, kept_running, result)
    if state == State.RESET.value and retry == Retry.LARGER_TIMEOUT.value and not verdict.error:
        error = RESET_TIMEOUT_TEXT  # not the step's "rolled back, the document is unchanged"
    elif state == State.RESET.value and not verdict.error:  # nothing inserted
        error = f"{error or 'the load inserted nothing'}; {RESET_EMPTY_TEXT}"
    output = getattr(result, "output", None)
    if state == State.RESET.value and isinstance(output, str):  # the step's words
        output = output.replace(STEP_UNCHANGED, RESET_OUTPUT)
    return DocumentLoadResponse(
        success=success,
        theory=theory,
        output=output,
        error=error,
        error_kind=override,
        execution_time=float(getattr(result, "execution_time", 0.0) or 0.0),
        used_sorry=verdict.used_sorry,
        oracles=verdict.oracles,
        failed_proofs=strict_steps.failed_proofs(verdict),
        report=report if request.report else None,
        state=state,
        retry=retry,
        note=memory_error.with_unread(
            KEPT_RUNNING_NOTE if state == State.KEPT.value and kept_running else verdict.note,
            memory.unread,
        ),
        **await timeout_facts(session_manager, session, retry),
    )


@router.get(
    "/api/v1/sessions/{session_id}/last_report",
    tags=[Tag.INSPECT],
    response_model=LastReportResponse,
    response_model_exclude_unset=True,
    response_class=JSON_DUMPS,
    responses=failures(
        {
            403: LEASE_INVALID,
            404: SESSION_NOT_FOUND + " Also no_report: no report since the session started or "
            "since the last document load.",
        }
    ),
)
async def get_last_report(session: LeasedSession):
    """The retained report of the session's MOST RECENT verify_chunk call
    (success or failure). 404 until the first verify_chunk. Cleared by
    load_document; NOT cleared by rollback/restore."""
    if session.last_chunk_report is None:
        raise Refused(
            404,
            "no_report",
            "no verify_chunk report on this session: none was sent "
            "since the session started or since the last document load, which clears "
            "it",
            State.UNCHANGED,
            Retry.NEVER,
        )
    logger.debug("returning last verify_chunk report")
    return session.last_chunk_report


@router.post(
    "/api/v1/sessions/{session_id}/enter_theory/{theory_name}",
    tags=[Tag.EXECUTE],
    response_model=EnterTheoryResponse,
    response_model_exclude_unset=True,
    response_class=JSON_DUMPS,
    responses=failures(
        {
            403: LEASE_INVALID,
            404: SESSION_NOT_FOUND,
            409: FILL_IN_FLIGHT + " Also imports_not_covered (the imports are not in the "
            "session's context, fixed when it was acquired) and theory_already_begun (the theory "
            "holds other text; nothing was inserted).",
            503: MEMORY_PRESSURE,
            504: "header_timed_out: the header's imports did not load within the timeout.",
        }
    ),
)
async def enter_theory(
    theory_name: str,
    session: EditingSession,
    session_manager: SessionManagerDep,
    request: Optional[EnterTheoryRequest] = None,
):
    # The name is spliced into a generated `theory <name> imports … begin` header
    # (session.py::_build_theory_header), so it gets the import-name character
    # policy: a quote / newline / `;` here would inject further Isar commands past
    # the code-execution guard (tests/api/test_security_inputs.py).
    try:
        validate_import_name(theory_name)
    except ValueError as e:
        raise Refused(
            422,
            "invalid_theory_name",
            f"{e}; nothing was entered",
            State.UNCHANGED,
            Retry.CHANGE_INPUT,
        ) from None
    imports = request.imports if request else None
    logger.info("entering theory theory_name=%s imports=%s", theory_name, imports)
    if imports:  # the session's context is fixed at acquisition: refuse, not ignore
        uncovered = await run_op(session, lambda: uncovered_imports(session, imports), op_wait_s())
        if uncovered:
            raise ImportsNotCovered(uncovered, list(getattr(session, "theories", [])))
    budget = request.timeout if request else None  # a header that timed out names it

    def enter() -> Any:  # Poly/ML's line of a rejected header is read inside the operation
        try:
            return run_with_memory_hooks(
                lambda: session.enter_thy(theory_name, timeout=budget, imports=imports),
                session,
                session_manager,
                Call("a theory entry"),
            )[1], None
        except PROVER_ENDED:
            raise  # the hooks' judged answer
        except SessionError as exc:  # its server-built header failed, or a typed error
            return None, (
                exc,
                prover_records.read_store(session, window(session))
                if is_header_failure(exc)
                else prover_records.StoreRead(),
            )

    override, failed = await run_op(session, enter, op_wait_s(budget))
    if failed is not None:  # its header failed: the answer the document load gives too
        exc, got = failed
        raise await header_answer(
            session_manager, session, exc, got, "a theory entry", reset=False
        ) from None
    if override == ERROR_KIND_SESSION_POISONED:  # discarded by the hook: 404 saying why
        raise SessionPoisoned(POISONED_TEXT)
    answer = {"success": True, "message": f"Entered theory {theory_name}", "imports": imports}
    note = enter_note(session)  # the sweep reset the document before this entry
    return {**answer, "note": note} if note else answer


@router.post("/api/v1/sessions/bigstep", tags=[Tag.BIG_STEP], response_model=CommandResponse)
async def execute_big_step(request: BigStepTheoryRequest, session_manager: SessionManagerDep):
    result = await session_manager.verify_big_step_build(
        theory_name=request.theory_name,
        theory=request.theory,
        dependencies=request.dependencies,
        field=request.field,
        timeout=request.timeout,
    )
    # big-step keeps nothing: a failure leaves no state; a kill is judged by the build tool's
    # exit code and the OOM-kill count (build_memory), never the log's text
    error_kind = result.error_kind
    if error_kind == ERROR_KIND_MEMORY:  # no verdict: 503, this build's own memory error
        raise await memory_error.failed(  # killed while the OOM-kill count rose: the container
            session_manager,
            what="a big-step build",
            state=State.UNCHANGED,
            error_text=result.error,
            scope_hint="container",
        )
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
        used_sorry=None,
        oracles=None,
        failed_proofs=None,  # no walk ran
        state=state,
        retry=retry,
        note=note,
        **await timeout_facts(session_manager, None, retry),  # no session: the tier only
    )


@router.post(
    "/api/v1/parse_theory_header", tags=[Tag.OPERATIONS], response_model=ParseTheoryHeaderResponse
)
async def parse_theory_header_endpoint(request: ParseTheoryHeaderRequest, http: Request):
    """Stateless theory-header read (no session, no lease): Isabelle's own `Thy_Header`, in
    the gateway. Text before `theory` (a leading `(* TASK: ... *)` comment) is skipped, as
    Isabelle skips it. A header Isabelle cannot read answers 422 `header_unreadable` with
    Isabelle's error; while the gateway starts or restarts, 503 `gateway_unavailable` with
    `Retry-After` (nothing was read)."""
    session_manager = get_session_manager(http)  # after the body's validation: a bad body is 422
    with logging_context():
        wait = read_wait_s(None, "enter_thy")
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(session_manager.gateway_life.read_theory_header, request.text),
                wait,
            )
        except asyncio.TimeoutError:
            raise GatewayUnavailable(
                f"the gateway did not answer within {wait:.0f} s, so the "
                "header was not read: retry after a few seconds"
            ) from None
        header = read_header(answer)
        return ParseTheoryHeaderResponse(
            theory_name=header.name,
            imports=header.imports,
            keywords=header.keywords,
            abbrevs=header.abbrevs,
            suggested_field=header.suggested_field,
        )
