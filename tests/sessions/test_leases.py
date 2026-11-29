"""Lease-leak fix tests (isabelle-pool-server-lease-leak-issue.md):
the public listing must never carry lease ids, the admin listing is
token-gated, isabelle_close(destroy=…) is the sanctioned teardown, and the
MCP rebind path survives another client destroying its session.
No Isabelle backend needed.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import types

import pytest

from server.app.core.config import Server
from server.app.sessions.session_manager import SessionManager

from tests.fakes.prover import prover_of


# ----------------------------------------------------------------- fixtures


class _FakeSession:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)

    def __init__(self, lease_id="lease-abc"):
        self.created_at = 0.0
        self.last_activity = 0.0
        self.status = types.SimpleNamespace(value="active")
        self.theories = ["Main"]
        self.loaded_theories = ["Main"]
        self.wrapper_theory = "IsabelleREPL"
        self.dependency_key = "k"
        self.field = "HOL"
        self.command_history = []
        self.verified_theories = 0
        self.in_use = False
        self.active_request_count = 0
        self.leased = True
        self.lease_id = lease_id
        self.label = "test"
        self.task_group = "default"


def _bare_manager():
    mgr = SessionManager()
    mgr._lru = {"sid-1": _FakeSession()}
    mgr.idle_timeout = 1800.0  # the listing reports expiry (memory-awareness, batch 2)
    mgr.max_lease_age = 7200.0
    return mgr


# ------------------------------------------------------- listing: no secrets


def test_public_listing_has_no_lease_id():
    entries = _bare_manager().list_sessions()
    assert entries and "lease_id" not in entries[0]


def test_admin_listing_has_lease_id():
    entries = _bare_manager().list_sessions(include_lease=True)
    assert entries[0]["lease_id"] == "lease-abc"


# ------------------------------------------------------- admin endpoint gate


def _admin_endpoint():
    pytest.importorskip("fastapi")
    from server.app.api.v1.routes.sessions import list_sessions_admin

    return list_sessions_admin


def test_admin_endpoint_refuses_without_token(monkeypatch):
    endpoint = _admin_endpoint()
    from server.app.errors import Refused as HTTPException  # the typed refusal (caller contract)

    monkeypatch.setattr(Server, "ADMIN_TOKEN", "")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(x_admin_token="anything", session_manager=_bare_manager()))
    assert exc.value.status == 403


def test_admin_endpoint_refuses_wrong_token(monkeypatch):
    endpoint = _admin_endpoint()
    from server.app.errors import Refused as HTTPException  # the typed refusal (caller contract)

    monkeypatch.setattr(Server, "ADMIN_TOKEN", "secret-token")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(x_admin_token="wrong", session_manager=_bare_manager()))
    assert exc.value.status == 403


def test_admin_endpoint_serves_with_token(monkeypatch):
    endpoint = _admin_endpoint()
    monkeypatch.setattr(Server, "ADMIN_TOKEN", "secret-token")
    out = asyncio.run(endpoint(x_admin_token="secret-token", session_manager=_bare_manager()))
    assert out["sessions"][0]["lease_id"] == "lease-abc"


# ------------------------------------------- DELETE: unleased session close


def _recording_manager():
    class M:
        fill = property(lambda self: self)  # the pool and its fill job registry, in one fake

        def __init__(self):
            self.calls = []

        async def cancel_job(self, *_a, **_k):  # no fill job on the session
            return False

        def close_session(self, sid, **kwargs):
            self.calls.append((sid, kwargs))
            return True

    return M()


def test_delete_unleased_requires_admin_token(monkeypatch):
    pytest.importorskip("fastapi")
    from server.app.errors import Refused as HTTPException  # the typed refusal (caller contract)
    from server.app.api.v1.routes.sessions import close_session as endpoint

    monkeypatch.setattr(Server, "ADMIN_TOKEN", "secret-token")
    mgr = _recording_manager()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            endpoint(
                "sid-1",
                x_lease_id=None,
                x_admin_token="wrong",
                session_manager=mgr,
            )
        )
    assert exc.value.status == 400
    assert mgr.calls == []


def test_delete_unleased_with_admin_token(monkeypatch):
    pytest.importorskip("fastapi")
    from server.app.api.v1.routes.sessions import close_session as endpoint

    monkeypatch.setattr(Server, "ADMIN_TOKEN", "secret-token")
    mgr = _recording_manager()
    out = asyncio.run(
        endpoint(
            "sid-1",
            x_lease_id=None,
            x_admin_token="secret-token",
            session_manager=mgr,
        )
    )
    assert out == {"success": True}
    assert mgr.calls == [("sid-1", {"require_lease": False})]
