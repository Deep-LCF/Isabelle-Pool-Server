"""IR-26 (round 3 review; owner O17 (a)): `/admin` put ISABELLE_ADMIN_TOKEN into the page for
any caller, and the token opens the listing of every session's lease id. The page now never
carries it; the console asks for it and keeps it in the tab's sessionStorage."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server.app.core.config import Server
from server.app.main import app

SECRET = "ir26-secret-token-0123456789abcdef"


@pytest.mark.parametrize("token", [SECRET, ""], ids=["token set", "no token"])
def test_the_admin_page_never_carries_the_token(token: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ADMIN_TOKEN", token, raising=False)
    r = TestClient(app).get("/admin")
    assert r.status_code == 200
    assert SECRET not in r.text and "__ADMIN_TOKEN__" not in r.text
    assert "sessionStorage" in r.text and 'id="admin-token"' in r.text
    assert 'type="password"' in r.text  # the field does not echo the token
