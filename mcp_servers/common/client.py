"""Gym-client plumbing shared by both MCP pools."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional
from urllib.parse import unquote

import httpx

from client.async_client import PoolAsyncClient


class GymPool:
    """The base of both MCP pools: lazily creates ONE shared ``PoolAsyncClient`` per pool.

    httpx is safe for concurrent requests on distinct sessions/leases, so one
    client serves every MCP connection. Subclasses call ``_init_client(url,
    timeout)`` from their ``__init__``; tests may inject a fake by assigning
    ``pool._client`` directly (the attribute name is part of the test contract).
    """

    _client: Optional[PoolAsyncClient]
    _client_lock: asyncio.Lock
    _gym_url: str
    _http_timeout: float
    _uds: str

    def _init_client(self, gym_url: str, http_timeout: float, uds: str = "") -> None:
        self._client = None
        self._client_lock = asyncio.Lock()
        self._gym_url = gym_url
        self._http_timeout = http_timeout
        self._uds = uds  # the server's Unix socket, when it listens on one (SRV-32)

    async def client(self) -> PoolAsyncClient:
        if self._client is None:
            async with self._client_lock:
                if self._client is None:
                    self._client = PoolAsyncClient(self._gym_url, timeout=self._http_timeout,
                                                   uds=self._uds or None)
        return self._client


LOST_SESSION_WORDS = (None, "session_gone", "session_not_found", "session_poisoned", "prover_died")


def is_not_found(exc: BaseException) -> bool:
    """True for a 404 that says the SESSION is gone (closed, evicted, discarded). A 404 about
    something else (no report yet, no fill job, no heap) is not: rebinding would not help, and
    it churned a live session (caller-reporting M9)."""
    if not (isinstance(exc, httpx.HTTPStatusError) and exc.response is not None
            and exc.response.status_code == 404):
        return False
    try:
        body = exc.response.json()
    except Exception:  # pylint: disable=broad-exception-caught
        body = {}
    return (body.get("error") if isinstance(body, dict) else None) in LOST_SESSION_WORDS


def is_lost(exc: BaseException) -> bool:
    """True when the server says the session is gone: a 404 that says so (``is_not_found``),
    or any failure whose body says ``state: discarded`` (a prover that died after Poly/ML's
    out-of-store line answers 503 ``memory_pressure`` so; re-audit MCP3-2). The MCP then drops
    the session, so the caller's next call starts on a new one."""
    if is_not_found(exc):
        return True
    if not isinstance(exc, httpx.HTTPStatusError) or exc.response is None:
        return False
    try:
        body = exc.response.json()
    except Exception:  # pylint: disable=broad-exception-caught
        return False
    return is_discarded(body)


def is_discarded(body: Any) -> bool:
    """True for an answer body that says ``state: discarded``. A step, chunk or load whose
    prover is found dead with no memory record (no Poly/ML exit, no kill by signal 9 while the
    kernel's OOM-kill count rose) answers so with **200** (``error_kind: prover_died``); a
    memory death with 503; any other route's death with 404 ``session_gone``. Either way the
    session is gone: the MCP drops it."""
    return isinstance(body, dict) and body.get("state") == "discarded"


def session_of(exc: BaseException) -> Optional[str]:
    """The session an error answer is about: the segment after ``/sessions/`` in the request the
    MCP sent (a session route of the client is ``/api/v1/sessions/<id>/…``); None when the path
    has none (the list, ``/api/v1/sessions``). A late answer then drops only that session
    (re-audit MCP5-1). The client's acquire and big-step routes, ``/api/v1/sessions/acquire``
    and ``/api/v1/sessions/bigstep``, read as the ids ``acquire`` and ``bigstep``: harmless, no
    session has such an id, so a lost answer there drops no theory and forgets no record
    (``registry.unregister`` of an unknown id does nothing; re-audit MCP6-4)."""
    try:
        path = exc.request.url.path if isinstance(exc, httpx.HTTPStatusError) else ""
    except RuntimeError:  # an error built without its request
        return None
    parts = path.split("/")
    for i, part in enumerate(parts[:-1]):
        if part == "sessions" and parts[i + 1]:
            return unquote(parts[i + 1])
    return None


def dump_json(x: Any) -> str:
    """Tool-output JSON (non-serialisable values fall back to str)."""
    return json.dumps(x, default=str)
