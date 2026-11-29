"""``GET /readyz``: 200 when the gateway is alive; otherwise 503 ``not_ready`` with the caller
contract's four parts, ``Retry-After`` and the probe's own two fields (SRV-130: it answered 500,
since ``status`` was passed where ``failure_response`` takes the HTTP status)."""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.app.api.v1.routes import health


def _client(session_manager: Any) -> TestClient:
    app = FastAPI()
    app.include_router(health.router)
    app.state.session_manager = session_manager
    return TestClient(app, raise_server_exceptions=False)


def _pool(alive: bool) -> Any:
    return SimpleNamespace(gateway_life=SimpleNamespace(alive=lambda: alive))


def test_a_live_gateway_is_ready() -> None:
    r = _client(_pool(True)).get("/readyz")
    assert r.status_code == 200 and r.json() == {"status": "ready", "gateway_alive": True}


@pytest.mark.parametrize("pool", [_pool(False), None], ids=["gateway_down", "no_pool"])
def test_a_gateway_not_alive_answers_503_not_ready(pool: Any) -> None:
    r = _client(pool).get("/readyz")
    assert r.status_code == 503, r.text
    assert r.headers["Retry-After"] == "10"
    body = r.json()
    assert body["error"] == "not_ready" and "gateway is not alive" in body["detail"]
    assert body["state"] == "unchanged" and body["retry"] == "after_seconds"
    assert body["retry_after_s"] == 10
    assert body["status"] == "not_ready" and body["gateway_alive"] is False
