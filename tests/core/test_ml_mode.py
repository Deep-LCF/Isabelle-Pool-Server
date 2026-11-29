"""SRV-32 (round 3, U15, flip commit; owner MD0, MD2): permissive is the server default and the
server reports its mode. The evaluation scripts' side (they stop on a server that is not strict)
is in the evaluation repository."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from server.app.api.v1.routes import health
from server.app.api.v1.schemas.execution_models import ChunkVerifyResponse, CommandResponse
from server.app.core.config import Server

ROOT = Path(__file__).resolve().parents[2]


def test_permissive_is_the_default() -> None:
    env = {k: v for k, v in os.environ.items() if k != "ISABELLE_ALLOW_ML_COMMANDS"}
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "from server.app.core.config import Server; "
            "from server.app.strict.input_guards import ml_mode; "
            "print(Server.ALLOW_ML_COMMANDS, ml_mode())",
        ],
        env={**env, "PYTHONPATH": str(ROOT)},
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert out.stdout.split() == ["True", "permissive"]


@pytest.mark.parametrize("allow,mode", [(False, "strict"), (True, "permissive")])
def test_the_server_reports_its_mode(
    monkeypatch: pytest.MonkeyPatch, allow: bool, mode: str
) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", allow)
    assert asyncio.run(health.root(object()))["ml_mode"] == mode  # type: ignore[arg-type]
    assert CommandResponse(success=True, subgoals=[], execution_time=0.0).ml_mode == mode
    assert (
        ChunkVerifyResponse(success=True, timed_out=False, commands=[], execution_time=0.0).ml_mode
        == mode
    )
