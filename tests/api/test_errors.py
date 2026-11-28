"""The HTTP answers of the server's errors (``server/app/main.py``'s handlers, ``api/v1/answers.py``)."""

from __future__ import annotations

from server.app.errors import SessionError, SessionNotFound


# Tests for the Phase 2/3 audit fixes (server code audit, internal working notes).
#
# Covers the pieces testable without a running Isabelle backend:
# - A3: base SessionError handler preserves the error detail (HTTP 500 + message)
# - A6: MemoryMonitor subtracts reclaimable inactive_file page cache
# - A7: a concurrently-closed backend surfaces as SessionNotFound (404), not a 500
# - A8: empty verify_chunk chunks are rejected at the schema (422)
# - B2: MCP pool keys connection state by the session object, weakly

# --------------------------------------------------- A3: SessionError handler


def test_session_error_handler_returns_detail():
    from fastapi.testclient import TestClient

    from server.app.main import app

    @app.get("/__test_session_error")
    async def _boom():
        raise SessionError(error="TimeoutError: Backend call timed out after 1.0s")

    # TestClient without triggering lifespan (no Isabelle in unit tests).
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/__test_session_error")
    assert resp.status_code == 500
    assert "timed out" in resp.json()["detail"]
