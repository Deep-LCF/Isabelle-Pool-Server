"""``fill_sorries``: submit a proof with ``sorry``s, poll the per-session job,
cancel it (plan 2026-10-18 §1.2, §3.1–3.2). The agent-facing wording lives in
the MCP (D-4 of the memory plan); these routes return facts."""

import time
from typing import Any, Dict, Optional, Set

from fastapi import APIRouter, concurrency
from fastapi.responses import JSONResponse

from server.app.core.logging import get_logger
from server.app.errors import (BackendRunningTimeout, Refused, Retry, SessionGone, SessionNotFound,
                               SessionPoisoned, State)
from server.app.gateway.backend_waits import POISONED_TEXT
from server.app.errors import ERROR_KIND_SESSION_POISONED
from server.app.services.memory_hooks import PROVER_DIED_TEXT, first_error_text, run_with_memory_hooks
from server.app.services import memory_suspension
from server.app.fill import fill_memory, fill_rows
from server.app.strict import strict_steps
from server.app.fill.fill_ends import StoppedBy
from server.app.smallstep.session_ops import (check_request, claim_adds, current_claim, op_lock, op_wait_s,
                                             run_op)

from ..answers import failure_response
from ..deps import LeasedSession, SessionManagerDep
from ..schemas.fill_models import FillSorriesRequest

router = APIRouter(tags=["fill"])
logger = get_logger(__name__)

# Sessions whose fill POST is loading its text (FILL-3). The job is registered only after
# the load, so without this a second POST passed the in-flight check during the first's
# load, and its load replaced the document under the first job. Checked and added in one
# event-loop step (no await between), so atomic in this single-process server.
_LOADING: Set[str] = set()


def _in_flight() -> JSONResponse:
    """409: nothing was started; the running job is the one to poll or cancel."""
    return failure_response(
        409, "fill_in_flight", "a fill_sorries job is already running on this session; nothing "
        "was started: poll GET …/fill_sorries for it, or DELETE …/fill_sorries to cancel it",
        State.UNCHANGED, Retry.AFTER_SECONDS, retry_after_s=5)


@router.post("/api/v1/sessions/{session_id}/fill_sorries", status_code=202)
async def fill_sorries(
    request: FillSorriesRequest,
    session: LeasedSession,
    session_manager: SessionManagerDep,
) -> Any:
    """Load/verify ``text``, locate its ``sorry`` commands, start the job. 202 with
    the initial state; 409 ``fill_in_flight`` while a job runs on this session."""
    sid = str(session.session_id)
    claim_adds()  # it loads a text: refused on a suspended session (round 2 decision 1)
    check_request(session)  # a late POST of the previous holder marks nothing (ISO-2)
    old = session_manager.fill_job(session.session_id)
    if sid in _LOADING or (old is not None and old.status in ("queued", "running")):
        return _in_flight()
    _LOADING.add(sid)
    vars(session)["fill_loading"] = True  # the text is the job's from here (J10)
    try:
        return await _load_and_start(request, session, session_manager)
    finally:
        _LOADING.discard(sid)
        vars(session).pop("fill_loading", None)


async def _load_and_start(request: FillSorriesRequest, session: Any, session_manager: Any) -> Any:
    """Load the text, then start the job on its sorries (the guard above brackets this)."""

    def call() -> Any:
        return session.load_document(request.text, None, None, request.load_timeout, True)

    # a prover that dies after Poly/ML's out-of-store line ran out of memory: the line is read
    # before the hooks discard the session (fill_memory.Watch; B1, NET3-7's fill POST)
    watch = fill_memory.Watch(session_manager, None, session, "a fill_sorries load")

    def load_and_report() -> Any:  # the report is read inside the operation (SRV-31)
        watch.begin()
        try:
            out = run_with_memory_hooks(call, session, watch)
        except BackendRunningTimeout as exc:  # strict: discarded, never kept unchecked (IR-48)
            strict_steps.ran_unchecked(session, exc)
        watch.after(out)
        rep = (session.last_chunk_report or {}).get("report")
        memory = memory_suspension.load_undone(session, session_manager, out, rep,  # reset
                                               since=watch.since)  # Poly/ML's own line too (F2)
        if memory is not None:  # (owner, round 2 decision 1)
            return out, (rep, memory)
        verdict = None
        if out[1] is None:
            # U16: the strict door and the walk; in the strict mode a cheat word, an unnamed
            # goal, any oracle but sorry's or a check that could not run refuses the input
            # (422) and resets the document; a timed-out load is reset and starts no job (V5).
            verdict = strict_steps.check_document(session, refuse_oracles=True,
                                                  ok=bool(getattr(out[0], "success", False)),
                                                  timed_out=bool((rep or {}).get("timed_out")))
        return out, (rep, verdict)

    t0 = time.time()
    (_result, override), (loaded, verdict) = await run_op(  # one operation per session (SRV-26)
        session, load_and_report, op_wait_s(request.load_timeout), resets=True)  # A3
    load_s = time.time() - t0  # the final check's typical load, for the job's ETA (FILL4-4)
    if isinstance(verdict, str):  # out of memory: reset, no job, 503 (round 2 decision 1)
        raise await memory_suspension.failed(session_manager, what="a fill_sorries load",
                                             state=State.RESET, error_text=verdict, session=session)
    if override == ERROR_KIND_SESSION_POISONED:  # discarded by the hook: 404 saying why (SRV-28)
        raise SessionPoisoned(POISONED_TEXT)
    if override and watch.died and watch.line is not None:  # its prover died of memory (B1, F2)
        raise await memory_suspension.failed(session_manager, what="a fill_sorries load",
                                             state=State.DISCARDED, error_text=watch.line,
                                             session=session)
    if override:
        raise Refused(404, "prover_died", PROVER_DIED_TEXT, State.DISCARDED, Retry.NEW_SESSION,
                      error_kind="prover_died")
    report = loaded or {}
    commands = report.get("commands") or []
    if report.get("timed_out"):  # a timed-out load starts no job (D5; B-23 C3)
        report = {**report, "success": False, "error": (  # strict: it says "reset" (IR-51)
            f"{verdict.error}; no fill job was started" if verdict is not None and verdict.error
            else report.get("error")
            or "the document load timed out; no fill job was started (raise load_timeout)")}
        commands = []
    # a failed load says why: the report's own error, else its first failing command (H13, S22)
    load_error = None if report.get("success") else (
        report.get("error") or first_error_text(report.get("commands")) or "the text did not load")
    if not any(c.get("kind") == "sorry" for c in commands):
        session_manager.forget_job(session.session_id)  # a GET never shows an older job (J11)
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
            },
        )
    started = memory_suspension.suspended(session)  # admitted unmarked: a suspension began
    if started is not None:  # while the text loaded: no job starts (round 2 fixes A5); a load
        session_manager.forget_job(session.session_id)  # that would start none keeps its own
        raise await memory_suspension.post_stopped(session_manager, started)  # answer (FILL3-3)
    try:
        job = session_manager.start_fill(
            session,
            text=request.text,
            commands=commands,
            timeout_s=request.timeout_s,
            max_total_s=request.max_total_s,
            provers=request.provers or "",
            try0_s=request.try0_s, nitpick_s=request.nitpick_s, isar=request.isar,
            split=request.split, parallel=request.parallel, load_timeout=request.load_timeout,
            first_load_s=load_s,
        )
    except ValueError:
        return _in_flight()
    logger.info(
        "fill_sorries started session_id=%s sorries=%s",
        session.session_id,
        len(job.targets),
    )
    body = session_manager.fill_status(session.session_id) or {}
    body["load_success"] = bool(report.get("success"))
    body["load_error"] = load_error  # the job runs on a text that did not load cleanly (H13)
    return body


@router.get("/api/v1/sessions/{session_id}/fill_sorries")
async def fill_status(
    session: LeasedSession, session_manager: SessionManagerDep
) -> Any:
    """Current job state (plan §3.2). Polling counts as activity so the idle
    sweep does not reap a session whose only traffic is the poll (review B2)."""
    session.update_activity()  # type: ignore[no-untyped-call]
    body = session_manager.fill_status(session.session_id)
    if body is None:  # top-level `error` like the 409/503 bodies (review aa96c6d S3)
        return failure_response(
            404, "no_fill_job", "no fill_sorries job on this session (none was started under "
            "this lease, or the last POST found no sorry)", State.UNCHANGED, Retry.NEVER)
    return body


@router.delete("/api/v1/sessions/{session_id}/fill_sorries")
async def fill_cancel(
    session: LeasedSession, session_manager: SessionManagerDep
) -> Dict[str, Any]:
    """Cancel the session\'s job; answers once its last step has left the session (audit F11), or
    says that it has not, when that step outlasted the wait (re-audit G3). A session discarded
    meanwhile (its prover died) answers the 404 ``session_gone`` a GET answers now, with the job's
    record (``fill_job``) for this lease (fifth fix round C2, FILLEND6-1; owner Q5). The job's body
    is read before the thread hop that reads the session: a release or a close by this lease, which
    waits for the end the DELETE runs (owner Q7), may forget the job meanwhile (FILLEND7-2)."""
    cancelled = await session_manager.cancel_job(  # returns once free (F11), its final load run (A2)
        session.session_id, session, final=True, stopped_by=StoppedBy.CANCEL)
    body: Optional[Dict[str, Any]] = session_manager.fill_status(session.session_id)  # no await since
    gone = await concurrency.run_in_threadpool(_gone, session_manager, session)  # the manager's lock
    if gone is not None:
        raise _with_record(gone, body)
    answer = {"cancelled": cancelled, **(body or {"status": "none"})}
    if cancelled and op_lock(session).locked():  # the job's last step still runs
        answer.update(state=State.UNKNOWN.value, retry=Retry.CHECK_STATE.value, note=STILL_RUNNING_NOTE)
    return answer


def _with_record(gone: SessionNotFound, body: Optional[Dict[str, Any]]) -> SessionNotFound:
    """The 404 of a session that ended during the DELETE's hop, with the job's last state when the
    end recorded none (a close by this lease records no job): the gone session's document holds no
    ``patched_text`` (``fill_rows.ended_record``)."""
    if body is None or not isinstance(gone, SessionGone) or "fill_job" in gone.extra():
        return gone
    running = body.get("status") in ("queued", "running")  # END8-4: not "after the job did"
    record = fill_rows.ended_record(body, "its session ended while the job was being stopped" if running
                                    else "its session ended after the job did")
    return SessionGone(str(gone), {**gone.extra(), "fill_job": record})


def _gone(session_manager: Any, session: Any) -> Optional[SessionNotFound]:
    """The 404 for a session the server ended while the DELETE waited, or None: what the
    manager answers for the request's lease (its record only for that lease, J11b)."""
    claim = current_claim()
    lease = claim.lease_id if claim is not None else getattr(session, "lease_id", None)
    try:
        session_manager.get_session(session.session_id, lease_id=lease, require_lease=False)
    except SessionNotFound as exc:
        return exc
    return None


STILL_RUNNING_NOTE = ("the job is cancelled, but its last step still runs on this session and "
                      "cannot be interrupted; until it ends, a call answers 409 session_busy: read "
                      "the session's state once it is free")
