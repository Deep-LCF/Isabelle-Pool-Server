from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from prometheus_fastapi_instrumentator import Instrumentator

from server.app.api.v1.router import router as api_router
from server.app.core import metrics
from server.app.core.config import API, Logging, Server
from server.app.core.logging import get_logger, reset_logging_context, set_logging_context, setup_logging
from server.app.errors import (
    BackendTimeout,
    GatewayUnavailable,
    HeaderFailed,
    ImportsNotCovered,
    MemoryPressure,
    PoolExhausted,
    StrictRefused,
    SessionBusyError,
    SessionError,
    SessionLeaseError,
    SessionNotFound,
    SessionPoisoned,
    SessionStartError,
    SnapshotOutdated,
    TheoryNameRefused,
)
from server.app.services.backend_waits import ERROR_KIND_SESSION_POISONED, POISONED_TEXT
from server.app.services.session_manager import SessionManager
from server.app.services.heap_pool import HeapPool, HeapPoolError

setup_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with_startup = time.time()
    logger.info("application startup initiated")
    sm = SessionManager()  # uses Server.IDLE_TIMEOUT_SECONDS, DEFAULT_POOL_SIZE, INITIAL_SESSIONS from config
    try:
        await sm.startup()
        sm.start_cleanup_task()
        app.state.session_manager = sm
        # Heap pool (Stage 3): registry rebuilt from persisted manifests.
        app.state.heap_pool = HeapPool()
        sm.heap_pool = app.state.heap_pool  # builds-in-flight facts for memory 503s
        # Expose pool/memory/gateway gauges on /metrics (reads sm.get_lru_info()).
        metrics.register_pool_collector(sm.get_lru_info)
        metrics.register_heap_collector(app.state.heap_pool.list)
        logger.info(
            "application startup completed",
            extra={"startup_seconds": round(time.time() - with_startup, 3)},
        )
        yield
    finally:
        shutdown_start = time.time()
        logger.info("application shutdown initiated")
        try:
            await sm.shutdown()
        finally:
            logger.info(
                "application shutdown completed",
                extra={"shutdown_seconds": round(time.time() - shutdown_start, 3)},
            )


app = FastAPI(
    title="Isabelle Pool Server",
    description="RESTful API for Isabelle theorem proving",
    version=API.VERSION,
    lifespan=lifespan,
)

_STATIC_DIR = Path(__file__).parent / "static"


@app.get("/admin", include_in_schema=False)
async def admin_console():
    """Heap-pool admin console (static page; same no-auth model as the API —
    keep behind the firewall/SSH tunnel like everything else).

    The page never carries ISABELLE_ADMIN_TOKEN (round 3 review IR-26, owner O17 (a)): it is
    served to any caller, and the token opens the listing of every lease id. The console
    asks for the token and keeps it in the tab's sessionStorage; without it the close
    buttons stay disabled."""
    return HTMLResponse((_STATIC_DIR / "admin.html").read_text(encoding="utf-8"))


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    request_id = request.headers.get(Logging.REQUEST_HEADER_NAME) or uuid.uuid4().hex[:12]
    token = set_logging_context(request_id=request_id)
    request.state.request_id = request_id
    start = time.time()

    logger.info("request started %s %s", request.method, request.url.path)

    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((time.time() - start) * 1000, 2)
        logger.exception(
            "request failed %s %s in %sms",
            request.method,
            request.url.path,
            duration_ms,
        )
        reset_logging_context(token)
        raise

    duration_ms = round((time.time() - start) * 1000, 2)
    response.headers[Logging.REQUEST_HEADER_NAME] = request_id
    # Memory tier on EVERY response (cached by the monitor; no file reads here),
    # so clients can remind their agents without polling — owner decision D3.
    response.headers["X-Memory-State"] = _memory_state(request)
    logger.info(
        "request completed %s %s status=%s duration_ms=%s",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    reset_logging_context(token)
    return response


def _memory_state(request: Request) -> str:
    """The monitor's cached tier, or "unknown" before startup / with a stub."""
    sm = getattr(request.app.state, "session_manager", None)
    if sm is None:
        return "unknown"
    try:
        return str(sm.memory.last_state)
    except Exception:  # pylint: disable=broad-exception-caught
        return "unknown"


@app.exception_handler(SessionPoisoned)
async def handle_session_poisoned(request: Request, exc: SessionPoisoned) -> JSONResponse:
    """A Py4J network error (REPL-23): the session's state is unknown. It is discarded
    here, whichever route met the error (SRV-28; the memory-hook routes already did), so
    the next call gets 404; the body says why: ``error_kind`` ``session_poisoned``."""
    sm = getattr(request.app.state, "session_manager", None)
    try:
        sid = uuid.UUID(str(request.path_params.get("session_id")))
    except ValueError:
        sid = None
    if sid is not None and sm is not None:
        try:
            await asyncio.to_thread(sm.discard_dead, sid, ERROR_KIND_SESSION_POISONED)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("discard of poisoned session %s failed", sid)
    logger.warning("session poisoned on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=404, content={
        "detail": str(exc) or POISONED_TEXT, "error_kind": ERROR_KIND_SESSION_POISONED})


@app.exception_handler(SessionNotFound)
async def handle_session_not_found(request: Request, exc: SessionNotFound):
    logger.warning("session not found on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=404, content={"detail": str(exc) or "Session not found"})


@app.exception_handler(GatewayUnavailable)
async def handle_gateway_unavailable(request: Request, exc: GatewayUnavailable):
    logger.error("gateway unavailable on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={
            "detail": str(exc) or "REPL gateway unavailable",
            "error": "gateway_unavailable",
        },
        headers={"Retry-After": "10"},
    )


@app.exception_handler(SessionStartError)
async def handle_session_start_error(request: Request, exc: SessionStartError):
    logger.error("session startup failed on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=500, content={"detail": str(exc) or "Session start failed"})


@app.exception_handler(SessionLeaseError)
async def handle_session_lease_error(request: Request, exc: SessionLeaseError):
    logger.warning("session lease error on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=403, content={"detail": str(exc) or "Invalid lease token"})


@app.exception_handler(ImportsNotCovered)
async def handle_imports_not_covered(request: Request, exc: ImportsNotCovered):
    """409: the session's context (fixed at acquisition) lacks these imports;
    acquire a session with them (docs/ISSUES.md, imports_not_covered)."""
    logger.warning("imports not covered on %s: %s", request.url.path, exc.uncovered)
    return JSONResponse(
        status_code=409,
        content={
            "detail": str(exc),
            "error": "imports_not_covered",
            "uncovered": exc.uncovered,
            "session_theories": exc.session_theories,
        },
    )


@app.exception_handler(HeaderFailed)
async def handle_header_failed(request: Request, exc: HeaderFailed):
    """422: Isabelle rejected the theory header (e.g. an import it cannot load)."""
    logger.warning("theory header failed on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=422,
        content={"detail": str(exc), "error": "header_failed", "message": str(exc)},
    )


@app.exception_handler(StrictRefused)
async def handle_strict_refused(request: Request, exc: StrictRefused) -> JSONResponse:
    """422: the strict mode refused a cheat word or an unnamed goal in the text (U16)."""
    logger.warning("strict door refused on %s: %s", request.url.path, exc.findings)
    return JSONResponse(status_code=422, content={
        "detail": str(exc), "error": "strict_refused", "findings": exc.findings})


@app.exception_handler(TheoryNameRefused)
async def handle_theory_name_refused(request: Request, exc: TheoryNameRefused) -> JSONResponse:
    """422: a big-step theory_name that names one of Isabelle's global theories (IR-20)."""
    logger.warning("big-step theory_name refused on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=422, content={
        "detail": str(exc), "error": "theory_name_refused"})


@app.exception_handler(SessionBusyError)
async def handle_session_busy_error(request: Request, exc: SessionBusyError):
    """409: another operation holds the session (SRV-26: nothing ran, retry is safe), or a
    release / close met work in flight."""
    logger.warning("session busy on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=409, headers={"Retry-After": "5"},
                        content={"detail": str(exc) or "Session is busy", "error": exc.error_word})


@app.exception_handler(SnapshotOutdated)
async def handle_snapshot_outdated(request: Request, exc: SnapshotOutdated) -> JSONResponse:
    """409: the backend refused an outdated snapshot (round 3 review IR-52): nothing was read
    or changed, so a retry is safe."""
    logger.info("snapshot outdated on %s", request.url.path)
    return JSONResponse(status_code=409, headers={"Retry-After": "1"},
                        content={"detail": str(exc), "error": "snapshot_outdated"})


@app.exception_handler(MemoryPressure)
async def handle_memory_pressure(request: Request, exc: MemoryPressure) -> JSONResponse:
    """503 with the structured facts (plan §3.1): `error` = memory_pressure,
    the snapshot, and the evictable / leased session rows (no lease ids).
    Registered beside the PoolExhausted handler; FastAPI picks the most
    specific class in the exception's MRO."""
    logger.warning("memory pressure on %s: %s", request.url.path, exc)
    body: dict[str, object] = {"detail": str(exc) or "memory pressure", "error": "memory_pressure"}
    body.update(exc.facts)
    return JSONResponse(
        status_code=503, content=body, headers={"Retry-After": str(exc.retry_after_s)}
    )


@app.exception_handler(PoolExhausted)
async def handle_pool_exhausted(request: Request, exc: PoolExhausted):
    """Every 503 body carries `error` (plan §3.1a): a plain PoolExhausted is
    the pool-full case (all sessions busy or leased)."""
    logger.warning("pool exhausted on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={"detail": str(exc) or "Session pool exhausted", "error": "pool_full"},
        headers={"Retry-After": "5"},
    )


@app.exception_handler(BackendTimeout)
async def handle_backend_timeout(request: Request, exc: BackendTimeout):
    """A backend call outlived its wall budget: 504 with the budget in the
    message, so the client can act (shorter timeout_s, smaller goal) instead
    of retrying a generic 500 with a longer one, as the plain-arm P2 run did
    on 2026-11-09."""
    logger.error("backend timeout on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=504, content={"detail": str(exc) or "Backend timeout"})


@app.exception_handler(SessionError)
async def handle_session_error(request: Request, exc: SessionError):
    """Base handler for session-layer failures (backend errors/timeouts).

    Subclasses keep their specific handlers above (FastAPI resolves by MRO);
    this catches plain SessionError so the constructed message (e.g.
    'TimeoutError: Backend call timed out after 30.0s') reaches the client
    instead of collapsing into a generic 'Internal server error'.
    """
    logger.error("session error on %s: %s", request.url.path, exc)
    return JSONResponse(status_code=500, content={"detail": str(exc) or "Session error"})


@app.exception_handler(HeapPoolError)
async def handle_heap_pool_error(request: Request, exc: HeapPoolError):
    logger.warning("heap pool error on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=getattr(exc, "status_code", 500),
        content={"detail": str(exc) or "Heap pool error"},
    )


@app.exception_handler(Exception)
async def handle_uncaught_exception(request: Request, exc: Exception):
    logger.exception("uncaught exception on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# CORS admits only the origins listed in ISABELLE_CORS_ORIGINS, none by default (SRV-32,
# IR-17, owner O11): any origin used to be echoed with credentials, so a page the user opened
# could call the API (in permissive mode, run ML) and read /admin's token.
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(Server.CORS_ORIGINS),
    allow_credentials=bool(Server.CORS_ORIGINS),
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)

# HTTP request metrics (count + latency histograms, grouped by route template)
# and the /metrics endpoint serving the default registry — which also includes
# the isabelle_pool_server_* counters/gauges defined in server.app.core.metrics.
Instrumentator().instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)


def run() -> None:
    """Serve on ISABELLE_SERVER_UDS when it is set (no TCP port), else on HOST:PORT."""
    import uvicorn  # pylint: disable=import-outside-toplevel

    if Server.UDS:
        from server.app.core import uds  # pylint: disable=import-outside-toplevel

        logger.info("starting Isabelle Pool Server on the Unix socket %s", Server.UDS)
        try:
            uds.serve(app, Server.UDS, Server.UDS_GROUP, Logging.LOG_LEVEL.lower())
        except uds.UdsError as exc:
            logger.error("not starting: %s", exc)
            raise SystemExit(f"Isabelle Pool Server not started: {exc}") from None
        return
    logger.info("starting Isabelle Pool Server on %s:%s", Server.HOST, Server.PORT)
    uvicorn.run(
        app,
        host=Server.HOST,
        port=Server.PORT,
        log_level=Logging.LOG_LEVEL.lower(),
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    run()
