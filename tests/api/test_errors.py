"""The HTTP answers of the server's errors (``server/app/main.py``'s handlers,
``api/v1/answers.py``)."""

from __future__ import annotations

from server.app.errors import SessionError, SessionNotFound
from server.app.gateway.backend_waits import java_error_line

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


# The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
# failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
# (G27), a load's rejected header says the document was reset (G13), a timeout must be positive
# (G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
# has its state and retry (outcomes.py).


def test_g25_a_java_error_keeps_isabelle_s_line() -> None:
    text = (
        "An error occurred while calling o12.step.\n: \n"
        "*** Timeout waiting for query (budget 20 ms)\n"
        "\tat isabelle.Exn$ERROR$.apply(exn.scala:27)"
    )
    assert java_error_line(text) == "Timeout waiting for query (budget 20 ms)"
    assert java_error_line(RuntimeError("one line")) == "one line"
