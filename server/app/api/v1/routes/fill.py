"""``fill_sorries``: submit a proof with ``sorry``s, poll the per-session job,
cancel it. The agent-facing wording lives in the MCP; these routes return facts."""

import time
from typing import Any, Dict, Optional, Set

from fastapi import APIRouter, concurrency
from fastapi.responses import JSONResponse

from server.app.core.logging import get_logger
from server.app.errors import (
    ERROR_KIND_SESSION_POISONED,
    BackendRunningTimeout,
    Retry,
    SessionGone,
    SessionNotFound,
    SessionPoisoned,
    State,
)
from server.app.fill import fill_rows
from server.app.fill.fill_ends import StoppedBy
from server.app.gateway.backend_waits import POISONED_TEXT
from server.app.memory import memory_error
from server.app.memory.memory_hooks import Call, first_error_text, run_with_memory_hooks, window
from server.app.memory.timeout_facts import timeout_facts
from server.app.smallstep.session_ops import (
    check_request,
    current_claim,
    op_lock,
    op_wait_s,
    run_op,
)
from server.app.strict import strict_steps

from ..answers import failure_response
from ..deps import LeasedSession, SessionManagerDep
from ..schemas.answer_fields import (
    LEASE_INVALID,
    MEMORY_PRESSURE,
    SESSION_BUSY,
    SESSION_NOT_FOUND,
    failures,
)
from ..schemas.fill_models import (
    FillCancelResponse,
    FillNoSorryResponse,
    FillSorriesRequest,
    FillStartResponse,
    FillStatusResponse,
)
from ..tags import Tag

router = APIRouter(tags=[Tag.AUTOMATION])
logger = get_logger(__name__)

# Sessions whose fill POST is loading its text. The job is registered only after the load,
# so without this a second POST would pass the in-flight check during the first's load, and
# its load would replace the document under the first job. Checked and added in one
# event-loop step (no await between), so atomic in this single-process server.
_LOADING: Set[str] = set()


def _in_flight() -> JSONResponse:
    """409: nothing was started; the running job is the one to poll or cancel."""
    return failure_response(
        409,
        "fill_in_flight",
        "a fill_sorries job is already running on this session; nothing "
        "was started: poll GET …/fill_sorries for it, or DELETE …/fill_sorries to cancel it",
        State.UNCHANGED,
        Retry.AFTER_SECONDS,
        retry_after_s=5,
    )


# The three job routes keep FastAPI's default response class: pydantic writes their answers
# (answers.JSON_DUMPS would spell some of their floats otherwise).
@router.post(
    "/api/v1/sessions/{session_id}/fill_sorries",
    status_code=202,
    response_model=FillStartResponse,
    response_model_exclude_unset=True,
    responses={
        200: {
            "model": FillNoSorryResponse,
            "description": "The text holds no sorry: no job was started.",
        },
        **failures(
            {
                403: LEASE_INVALID,
                404: SESSION_NOT_FOUND,
                409: "fill_in_flight: a job runs on the session, or its POST loads the text; "
                "nothing was started. Also " + SESSION_BUSY,
                503: MEMORY_PRESSURE + " The load was reset; no job was started.",
            }
        ),
    },
)
async def fill_sorries(
    request: FillSorriesRequest,
    session: LeasedSession,
    session_manager: SessionManagerDep,
) -> Any:
    """Load/verify ``text``, locate its ``sorry`` commands, start the job. 202 with
    the initial state; 409 ``fill_in_flight`` while a job runs on this session."""
    sid = str(session.session_id)
    check_request(session)  # a late POST of the previous holder marks nothing
    old = session_manager.fill.fill_job(session.session_id)
    if sid in _LOADING or (old is not None and old.status in ("queued", "running")):
        return _in_flight()
    _LOADING.add(sid)
    vars(session)["fill_loading"] = True  # the text is the job's from here
    try:
        return await _load_and_start(request, session, session_manager)
    finally:
        _LOADING.discard(sid)
        vars(session).pop("fill_loading", None)


async def _load_and_start(request: FillSorriesRequest, session: Any, session_manager: Any) -> Any:
    """Load the text, then start the job on its sorries (the guard above brackets this)."""

    def call() -> Any:
        return session.load_document(request.text, None, None, request.load_timeout, True)

    # a prover found dead is the hooks' (memory_hooks): their judged answer is raised from run_op
    def load_and_report() -> Any:  # the report is read inside the operation
        try:
            out = run_with_memory_hooks(call, session, session_manager, Call("a fill_sorries load"))
        except BackendRunningTimeout as exc:  # strict: discarded, never kept unchecked
            strict_steps.ran_unchecked(session, exc)
        rep = (session.last_chunk_report or {}).get("report")
        memory = memory_error.load_undone(
            session,
            out,
            rep,  # reset
            since=window(session),
        )  # Poly/ML's own line
        if memory.line is not None:
            return out, (rep, memory.line, False)
        verdict = None
        if out[1] is None:
            # The strict door and the walk: in the strict mode a cheat word, an unnamed goal,
            # any oracle but sorry's or a check that could not run refuses the input (422)
            # and resets the document; a timed-out load is reset and starts no job.
            verdict = strict_steps.check_document(
                session,
                refuse_oracles=True,
                ok=bool(getattr(out[0], "success", False)),
                timed_out=bool((rep or {}).get("timed_out")),
            )
        return out, (rep, verdict, memory.unread)

    t0 = time.time()
    (_result, override), (loaded, verdict, unread) = await run_op(  # one operation per session
        session, load_and_report, op_wait_s(request.load_timeout), resets=True
    )
    load_s = time.time() - t0  # the final check's typical load, for the job's ETA
    if isinstance(verdict, str):  # out of memory: reset, no job, 503
        raise await memory_error.failed(
            session_manager,
            what="a fill_sorries load",
            state=State.RESET,
            error_text=verdict,
            session=session,
        )
    if override == ERROR_KIND_SESSION_POISONED:  # discarded by the hook: 404 saying why
        raise SessionPoisoned(POISONED_TEXT)
    report = loaded or {}
    commands = report.get("commands") or []
    timed: Dict[str, Any] = {}
    if report.get("timed_out"):  # a timed-out load starts no job
        # what it left and the memory facts, as every timed-out answer carries
        kept = session.background_since is not None and not (
            verdict is not None and verdict.error
        )  # a sync keeps its run; else the load reset
        state = State.KEPT if kept else State.RESET
        timed = {
            "state": state.value,
            "retry": Retry.LARGER_TIMEOUT.value,
            **await timeout_facts(session_manager, session, Retry.LARGER_TIMEOUT.value),
        }
        report = {
            **report,
            "success": False,
            "error": (  # strict: it says "reset"
                f"{verdict.error}; no fill job was started"
                if verdict is not None and verdict.error
                else report.get("error")
                or "the document load timed out; no fill job was started (raise load_timeout)"
            ),
        }
        commands = []
    # a failed load says why: the report's own error, else its first failing command
    load_error = (
        None
        if report.get("success")
        else memory_error.with_unread(
            report.get("error")
            or first_error_text(report.get("commands"))
            or "the text did not load",
            unread,
        )
    )
    if not any(c.get("kind") == "sorry" for c in commands):
        session_manager.fill.forget_job(session.session_id)  # a GET never shows an older job
        return JSONResponse(
            status_code=200,
            content={
                "status": "done",
                "n": 0,
                "done": 0,
                "filled": 0,
                "results": [],
                "patched_text": request.text,
                "eta_s": {"worst": 0.0, "typical": 0.0},
                "load_success": bool(report.get("success")),
                "load_error": load_error,
                **timed,
            },
        )
    try:
        job = session_manager.fill.start_fill(
            session,
            text=request.text,
            commands=commands,
            timeout_s=request.timeout_s,
            max_total_s=request.max_total_s,
            provers=request.provers or "",
            try0_s=request.try0_s,
            nitpick_s=request.nitpick_s,
            isar=request.isar,
            split=request.split,
            parallel=request.parallel,
            load_timeout=request.load_timeout,
            first_load_s=load_s,
        )
    except ValueError:
        return _in_flight()
    logger.info(
        "fill_sorries started session_id=%s sorries=%s",
        session.session_id,
        len(job.targets),
    )
    body = session_manager.fill.fill_status(session.session_id) or {}
    body["load_success"] = bool(report.get("success"))
    body["load_error"] = load_error  # the job runs on a text that did not load cleanly
    return body


@router.get(
    "/api/v1/sessions/{session_id}/fill_sorries",
    response_model=FillStatusResponse,
    response_model_exclude_unset=True,
    responses=failures(
        {
            403: LEASE_INVALID,
            404: SESSION_NOT_FOUND + " A session_gone carries its fill job's last state "
            "(fill_job) for the lease that held it. Also no_fill_job: none under this lease.",
        }
    ),
)
async def fill_status(session: LeasedSession, session_manager: SessionManagerDep) -> Any:
    """Current job state. Polling counts as activity so the idle sweep does not
    reap a session whose only traffic is the poll."""
    session.update_activity()
    body = session_manager.fill.fill_status(session.session_id)
    if body is None:  # top-level `error` like the 409/503 bodies
        return failure_response(
            404,
            "no_fill_job",
            "no fill_sorries job on this session (none was started under "
            "this lease, or the last POST found no sorry)",
            State.UNCHANGED,
            Retry.NEVER,
        )
    return body


@router.delete(
    "/api/v1/sessions/{session_id}/fill_sorries",
    response_model=FillCancelResponse,
    response_model_exclude_unset=True,
    responses=failures(
        {
            403: LEASE_INVALID,
            404: SESSION_NOT_FOUND + " A session discarded meanwhile answers session_gone with "
            "the job's record (fill_job).",
        }
    ),
)
async def fill_cancel(session: LeasedSession, session_manager: SessionManagerDep) -> Dict[str, Any]:
    """Cancel the session\'s job; answers once its last step has left the session, or says
    that it has not, when that step outlasted the wait. A session discarded meanwhile (its
    prover died) answers the 404 ``session_gone`` a GET answers now, with the job's record
    (``fill_job``) for this lease. The job's body is read before the thread hop that reads the
    session: a release or a close by this lease, which waits for the end the DELETE runs, may
    forget the job meanwhile."""
    cancelled = await session_manager.fill.cancel_job(  # returns once free, its final load run
        session.session_id, session, final=True, stopped_by=StoppedBy.CANCEL
    )
    body: Optional[Dict[str, Any]] = session_manager.fill.fill_status(
        session.session_id
    )  # no await since
    gone = await concurrency.run_in_threadpool(
        _gone, session_manager, session
    )  # the manager's lock
    if gone is not None:
        raise _with_record(gone, body)
    answer = {"cancelled": cancelled, **(body or {"status": "none"})}
    if cancelled and op_lock(session).locked():  # the job's last step still runs
        answer.update(
            state=State.UNKNOWN.value, retry=Retry.CHECK_STATE.value, note=STILL_RUNNING_NOTE
        )
    return answer


def _with_record(gone: SessionNotFound, body: Optional[Dict[str, Any]]) -> SessionNotFound:
    """The 404 of a session that ended during the DELETE's hop, with the job's last state when the
    end recorded none (a close by this lease records no job): the gone session's document holds no
    ``patched_text`` (``fill_rows.ended_record``)."""
    if body is None or not isinstance(gone, SessionGone) or "fill_job" in gone.extra():
        return gone
    running = body.get("status") in ("queued", "running")  # not "after the job did"
    record = fill_rows.ended_record(
        body,
        "its session ended while the job was being stopped"
        if running
        else "its session ended after the job did",
    )
    return SessionGone(str(gone), {**gone.extra(), "fill_job": record})


def _gone(session_manager: Any, session: Any) -> Optional[SessionNotFound]:
    """The 404 for a session the server ended while the DELETE waited, or None: what the
    manager answers for the request's lease (its record only for that lease)."""
    claim = current_claim()
    lease = claim.lease_id if claim is not None else getattr(session, "lease_id", None)
    try:
        session_manager.get_session(session.session_id, lease_id=lease, require_lease=False)
    except SessionNotFound as exc:
        return exc
    return None


STILL_RUNNING_NOTE = (
    "the job is cancelled, but its last step still runs on this session and "
    "cannot be interrupted; until it ends, a call answers 409 session_busy: read "
    "the session's state once it is free"
)
