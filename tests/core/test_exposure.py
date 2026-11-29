"""SRV-32 (round 3, U15, first commit; IR-17, owner O11, O12): before the default becomes
permissive, the API is no longer open to a web page, the network or a Docker client's
writes to the host checkout. No Isabelle."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


PREFLIGHT = """
from fastapi.testclient import TestClient
from server.app.main import app
c = TestClient(app, raise_server_exceptions=False)
r = c.options("/healthz", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET"})
g = c.get("/healthz", headers={"Origin": ORIGIN})
print(r.headers.get("access-control-allow-origin"), g.headers.get("access-control-allow-origin"))
"""


def _run(code: str, **env: str) -> str:
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in ("ISABELLE_CORS_ORIGINS", "ISABELLE_SERVER_HOST")
    }
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env={**base, "PYTHONPATH": str(ROOT), **env},
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return proc.stdout.strip().splitlines()[-1]


def test_no_origin_is_admitted_by_default() -> None:
    out = _run('ORIGIN = "https://attacker.example"\n' + PREFLIGHT)
    assert out == "None None", out


def test_a_listed_origin_is_admitted_and_others_are_not() -> None:
    allowed = _run(
        'ORIGIN = "https://lab.example"\n' + PREFLIGHT,
        ISABELLE_CORS_ORIGINS="https://lab.example, https://other.example",
    )
    assert allowed.split()[1] == "https://lab.example", allowed
    other = _run(
        'ORIGIN = "https://attacker.example"\n' + PREFLIGHT,
        ISABELLE_CORS_ORIGINS="https://lab.example",
    )
    assert other == "None None", other


def test_the_tcp_bind_defaults_to_localhost() -> None:
    assert _run("from server.app.core.config import Server; print(Server.HOST)") == "127.0.0.1"
