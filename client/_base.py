"""Request plumbing shared by the client mixins (httpx only; no server imports)."""
from __future__ import annotations

import re
from typing import Any, Optional

import httpx

THEORY_RE = re.compile(r'(?ms)^[ \t]*theory\s+(?:"([^"\n]+)"|([A-Za-z0-9_\'.-]+))')
BASE_URL = "/api/v1/sessions"
HEAPS_URL = "/api/v1/heaps"
HEAP_GROUPS_URL = "/api/v1/heap_groups"


def extract_theory_name(text: str) -> Optional[str]:
    m = THEORY_RE.search(text)
    if not m:
        return None
    return m.group(1) or m.group(2)


class ClientBase:
    def __init__(self, base_url: str = "http://localhost:8000", timeout: float = 30.0,
                 uds: Optional[str] = None):
        # ``uds``: the server's Unix socket (ISABELLE_SERVER_UDS, SRV-32). Requests then go
        # through that socket; ``base_url`` only names the host in their headers.
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.uds = uds or None
        transport = httpx.AsyncHTTPTransport(uds=self.uds) if self.uds else None
        self.client = httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout,
                                        transport=transport)
        # Memory tier the server reported on the LAST response (``X-Memory-State``:
        # ok / warning / critical; "unknown" before any call). MCP servers read
        # it after each call to remind their agent — no polling needed.
        self.last_memory_state: str = "unknown"

    async def __aenter__(self) -> "ClientBase":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def close(self) -> None:
        await self.client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        response = await self.client.request(
            method=method,
            url=path,
            json=json_body,
            headers=headers,
            timeout=timeout if timeout is not None else self.timeout,
        )
        state = response.headers.get("X-Memory-State")
        if state:
            self.last_memory_state = state
        return response

    @staticmethod
    def _lease_headers(lease_id: str | None) -> dict[str, str] | None:
        if lease_id:
            return {"X-Lease-Id": lease_id}
        return None

    async def _get_json(self, path: str, *, lease_id: str | None = None) -> dict[str, Any]:
        """GET + raise_for_status + json — the shape of every read-only call."""
        response = await self._request("GET", path, headers=self._lease_headers(lease_id))
        raise_for_answer(response)
        return response.json()

    async def health(self) -> dict[str, Any]:
        return await self._get_json("/")

    async def symbols(self) -> dict[str, Any]:
        """Isabelle's symbol table as the server has it (``GET /api/v1/symbols``):
        ``{symbols: {"\\<le>": "≤", ...}, count, available, ascii_output}``.
        Use it to compare theory text the way Isabelle reads it instead of
        carrying a table of your own."""
        return await self._get_json("/api/v1/symbols")

    async def memory_status(self) -> dict[str, Any]:
        """Memory facts (``GET /api/v1/memory``): state, memory numbers, builds
        in flight, evictable / leased rows and every session's expiry + rss."""
        return await self._get_json("/api/v1/memory")


class ServerError(httpx.HTTPStatusError):
    """A failure answer of the server, with its fields (the caller contract, 2026-11-17):
    ``error`` (a word), ``detail`` (why), ``state`` (what the call left: unchanged,
    rolled_back, kept, reset, discarded, unknown), ``retry`` (safe, after_seconds,
    larger_timeout, change_input, new_session, check_state, never, unknown: the server cannot
    tell, the caller decides), ``retry_after_s``.
    An ``httpx.HTTPStatusError`` still, so existing handlers keep working (caller-reporting
    M22: the fields lived only on ``exc.response``)."""

    def __init__(self, response: httpx.Response) -> None:
        try:
            body = response.json()
        except ValueError:
            body = {}
        self.body: dict[str, Any] = body if isinstance(body, dict) else {"detail": body}
        self.status = response.status_code
        self.error: str | None = self.body.get("error")
        self.detail: Any = self.body.get("detail")
        self.state: str | None = self.body.get("state")
        self.retry: str | None = self.body.get("retry")
        retry_after = self.body.get("retry_after_s", response.headers.get("Retry-After"))
        self.retry_after_s: float | None = float(retry_after) if retry_after is not None else None
        parts = [f"{self.status} {self.error or 'error'}: {self.detail}"]
        if self.state or self.retry:
            parts.append(f"(state={self.state}, retry={self.retry})")
        super().__init__(" ".join(parts), request=response.request, response=response)


def raise_for_answer(response: httpx.Response) -> None:
    """``raise_for_status`` with the server's failure fields (``ServerError``)."""
    if response.is_error:
        raise ServerError(response)
