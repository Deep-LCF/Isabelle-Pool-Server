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
def test_the_admin_page_never_carries_the_token(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Server, "ADMIN_TOKEN", token, raising=False)
    r = TestClient(app).get("/admin")
    assert r.status_code == 200
    assert SECRET not in r.text and "__ADMIN_TOKEN__" not in r.text
    assert "sessionStorage" in r.text and 'id="admin-token"' in r.text
    assert 'type="password"' in r.text  # the field does not echo the token


def test_ir59_esc_escapes_single_quotes() -> None:
    """Values go into single-quoted JS strings in onclick: `esc` must escape `'` too."""
    import re
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    page = (Path(__file__).resolve().parents[2] / "server/app/static/admin.html").read_text(
        encoding="utf-8"
    )
    line = re.search(r"^const esc = .*$", page, re.M)
    assert line, "esc not found"
    out = subprocess.run(
        [node, "-e", line.group(0) + "\nprocess.stdout.write(esc(`a'b\"<&>`))"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    assert out == "a&#39;b&quot;&lt;&amp;&gt;"
