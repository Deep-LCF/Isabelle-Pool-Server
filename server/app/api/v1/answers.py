"""The one place a failure answer is built (the caller is told why, the state left behind and
whether a retry helps). Every non-2xx JSONResponse in the server comes from here
(tests/repo/test_caller_contract.py walks the sources for strays)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi.responses import JSONResponse

from server.app.errors import Retry, State, failure_body

#: The response class of a route whose answers ``json.dumps`` writes, as every route's without a
#: response model: named, so a route with a model keeps it. FastAPI writes a model's answer with
#: pydantic when no class is named, which spells some numbers otherwise (``1e-05`` as
#: ``0.00001``).
JSON_DUMPS = JSONResponse


def failure_response(
    status: int,
    error: str,
    detail: Any,
    state: State,
    retry: Retry,
    *,
    retry_after_s: Optional[int] = None,
    headers: Optional[Dict[str, str]] = None,
    extra: Optional[Dict[str, Any]] = None,
    **more: Any,
) -> JSONResponse:
    """A failure answer: the body ``failure_body`` builds, and ``Retry-After`` when the retry
    waits for a time."""
    hdrs = dict(headers or {})
    if retry_after_s is not None:
        hdrs["Retry-After"] = str(retry_after_s)
    return JSONResponse(
        status_code=status,
        headers=hdrs or None,
        content=failure_body(error, detail, state, retry, retry_after_s, {**(extra or {}), **more}),
    )


def exception_answer(exc: Any, fallback: str) -> JSONResponse:
    """The answer for an error class that states its four parts (``server.app.errors`` and the
    heap pool's errors)."""
    status = int(getattr(exc, "status", None) or getattr(exc, "status_code", None) or 500)
    return failure_response(
        status,
        exc.error_word,
        str(exc) or fallback,
        exc.state,
        exc.retry,
        retry_after_s=getattr(exc, "retry_after_s", None),
        extra=exc.extra() if hasattr(exc, "extra") else None,
    )
