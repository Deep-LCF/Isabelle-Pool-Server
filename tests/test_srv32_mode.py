"""SRV-32 (round 3, U15, flip commit; owner MD0, MD2): permissive is the server default, the
server reports its mode, and the evaluation scripts stop on a server that is not strict.
No Isabelle: the scripts run against a fake server on a Unix socket."""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from server.app.api.v1.routes import health
from server.app.api.v1.schemas.execution_models import ChunkVerifyResponse, CommandResponse
from server.app.core.config import Server

from evaluation.scripts import server_mode

ROOT = Path(__file__).resolve().parents[1]


def test_permissive_is_the_default() -> None:
    env = {k: v for k, v in os.environ.items() if k != "ISABELLE_ALLOW_ML_COMMANDS"}
    out = subprocess.run([sys.executable, "-c",
                          "from server.app.core.config import Server; "
                          "from server.app.strict.input_guards import ml_mode; "
                          "print(Server.ALLOW_ML_COMMANDS, ml_mode())"],
                         env={**env, "PYTHONPATH": str(ROOT)}, cwd=str(ROOT),
                         capture_output=True, text=True, timeout=120, check=True)
    assert out.stdout.split() == ["True", "permissive"]


@pytest.mark.parametrize("allow,mode", [(False, "strict"), (True, "permissive")])
def test_the_server_reports_its_mode(monkeypatch: pytest.MonkeyPatch, allow: bool, mode: str) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", allow)
    assert asyncio.run(health.root(object()))["ml_mode"] == mode  # type: ignore[arg-type]
    assert CommandResponse(success=True, subgoals=[], execution_time=0.0).ml_mode == mode
    assert ChunkVerifyResponse(success=True, timed_out=False, commands=[],
                               execution_time=0.0).ml_mode == mode


@pytest.mark.parametrize("ml_mode,allow,stops", [
    ("strict", False, False), ("permissive", False, True), (None, False, True),
    ("permissive", True, False), (None, True, False)])
def test_the_scripts_rule(ml_mode: Any, allow: bool, stops: bool) -> None:
    assert bool(server_mode.refusal(ml_mode, allow)) is stops


# ---------------------------------------------------------------- the scripts, end to end


class _Handler(http.server.BaseHTTPRequestHandler):
    mode: Any = "permissive"
    posts: List[str] = []

    def _send(self, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self._send({"service": "fake", "ml_mode": _Handler.mode} if _Handler.mode else {"service": "old"})

    def do_POST(self) -> None:  # noqa: N802
        _Handler.posts.append(self.path)
        self.send_response(500)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.fixture
def fake_server() -> Iterator[str]:
    d = Path(tempfile.mkdtemp(prefix="ips-", dir="/tmp"))
    path = str(d / "s")
    server = _UnixHTTPServer(path, _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Handler.posts = []
    try:
        yield path
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(d, ignore_errors=True)


SCRIPTS = ["eval_bigstep_server_client_ver", "eval_smallstep_server_client_1_worker_no_reuse",
           "eval_smallstep_server_client_with_reuse"]


def _run(script: str, sock: str, tmp: Path, *extra: str) -> subprocess.CompletedProcess:
    corpus = tmp / "corpus"
    corpus.mkdir(exist_ok=True)
    (corpus / "T.thy").write_text("theory T imports Main begin\nend\n")
    return subprocess.run([sys.executable, "-m", f"evaluation.scripts.{script}", "--corpus",
                           str(corpus), "--server", "http://ips", "--uds", sock,
                           "--output", str(tmp / "out.json"), *extra],
                          env={**os.environ, "PYTHONPATH": str(ROOT)}, cwd=str(ROOT),
                          capture_output=True, text=True, timeout=120, check=False)


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("mode", ["permissive", None])
def test_each_script_stops_before_its_first_theory(fake_server: str, tmp_path: Path, script: str,
                                                   mode: Any) -> None:
    _Handler.mode = mode
    proc = _run(script, fake_server, tmp_path)
    assert proc.returncode != 0 and "not running:" in proc.stderr, proc.stderr[-800:]
    assert "--allow-permissive" in proc.stderr
    assert _Handler.posts == [] and not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_strict_server_or_the_flag_lets_a_script_go_on(fake_server: str, tmp_path: Path,
                                                         script: str) -> None:
    for mode, extra in (("strict", ()), ("permissive", ("--allow-permissive",))):
        _Handler.mode, _Handler.posts = mode, []
        proc = _run(script, fake_server, tmp_path, *extra)
        assert "not running:" not in proc.stderr, proc.stderr[-800:]
        assert _Handler.posts, (mode, proc.stderr[-800:])  # it went on to the server's routes
