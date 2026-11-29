from __future__ import annotations

import asyncio
import math
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from starlette.exceptions import HTTPException as StarletteHTTPException

from server.app.api.v1.answers import exception_answer, failure_response
from server.app.api.v1.router import router as api_router
from server.app.api.v1.tags import OPENAPI_TAGS, install_tag_groups
from server.app.core import metrics
from server.app.core.config import API, Logging, Server
from server.app.core.logging import (
    get_logger,
    reset_logging_context,
    set_logging_context,
    setup_logging,
)
from server.app.errors import (
    ERROR_KIND_SESSION_POISONED,
    Retry,
    SessionError,
    SessionPoisoned,
    State,
)
from server.app.gateway.backend_waits import POISONED_TEXT
from server.app.heaps.heap_errors import HeapPoolError
from server.app.heaps.heap_pool import HeapPool
from server.app.sessions.session_manager import SessionManager

setup_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with_startup = time.time()
    logger.info("application startup initiated")
    sm = (
        SessionManager()
    )  # uses Server.IDLE_TIMEOUT_SECONDS, DEFAULT_POOL_SIZE, INITIAL_SESSIONS from config
    try:
        await sm.startup()
        sm.sweep.start()
        app.state.session_manager = sm
        # Heap pool: registry rebuilt from persisted manifests.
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
    openapi_tags=OPENAPI_TAGS,
)
install_tag_groups(app)  # the categories, as Redoc's x-tagGroups

_STATIC_DIR = Path(__file__).parent / "static"


@app.get("/admin", include_in_schema=False)
async def admin_console():
    """Heap-pool admin console (static page; same no-auth model as the API —
    keep behind the firewall/SSH tunnel like everything else).

    The page never carries ISABELLE_ADMIN_TOKEN: it is served to any caller, and the token
    opens the listing of every lease id. The console asks for the token and keeps it in the
    tab's sessionStorage; without it the close buttons stay disabled."""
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
    # so clients can remind their agents without polling.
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
    """A Py4J network error: the session's state is unknown. It is discarded here,
    whichever route met the error (the memory-hook routes already did), so the next call
    gets 404; the body says why: ``error_kind`` ``session_poisoned``."""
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
    return exception_answer(exc, POISONED_TEXT)


@app.exception_handler(SessionError)
async def handle_session_error(request: Request, exc: SessionError) -> JSONResponse:
    """Every session-layer error: its class (or its raise site) states the status, the word,
    the state left and the retry (server/app/errors.py)."""
    log = logger.error if exc.status >= 500 else logger.warning
    log("%s on %s: %s", exc.error_word, request.url.path, exc)
    return exception_answer(exc, exc.error_word)


@app.exception_handler(HeapPoolError)
async def handle_heap_pool_error(request: Request, exc: HeapPoolError) -> JSONResponse:
    logger.warning("heap pool error on %s: %s", request.url.path, exc)
    return exception_answer(exc, "heap pool error")


def _json_safe(value: Any) -> Any:
    """A float JSON cannot carry (NaN, ±inf) as its text. The 422 echoes the refused input, so
    a refused ``"timeout": NaN`` would make the encoder fail and the answer a 500."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def handle_request_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 for a request the schema refuses: nothing ran (``detail`` keeps FastAPI's list)."""
    logger.warning("invalid request on %s: %s", request.url.path, exc.errors())
    return failure_response(
        422,
        "invalid_request",
        _json_safe(jsonable_encoder(exc.errors())),
        State.UNCHANGED,
        Retry.CHANGE_INPUT,
    )


@app.exception_handler(StarletteHTTPException)
async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Starlette's own answers (an unknown path, a wrong method): nothing ran."""
    word = {404: "not_found", 405: "method_not_allowed"}.get(
        exc.status_code, f"http_{exc.status_code}"
    )
    return failure_response(
        exc.status_code,
        word,
        exc.detail,
        State.UNCHANGED,
        Retry.NEVER,
        headers=dict(exc.headers or {}),
    )


@app.exception_handler(Exception)
async def handle_uncaught_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("uncaught exception on %s", request.url.path)
    return failure_response(
        500,
        "internal_error",
        "internal server error (logged on the server); what the call changed is unknown",
        State.UNKNOWN,
        Retry.CHECK_STATE,
    )


# CORS admits only the origins listed in ISABELLE_CORS_ORIGINS, none by default: an origin
# echoed with credentials would let any page the user opened call the API (in permissive
# mode, run ML).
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
