"""Helpers for examples/features.ipynb: raw HTTP calls that print what was sent and what came
back, and a strict-mode server beside the main one (the mode is server-wide).

Raw HTTP on purpose (owner, 2026-11-17): the features are response fields and error words, so
the notebook shows the exact request and answer. Local container only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

MAIN_URL = os.environ.get("IPS_MAIN_URL", "http://127.0.0.1:8000")
STRICT_PORT = int(os.environ.get("IPS_STRICT_PORT", "8001"))
STRICT_URL = f"http://127.0.0.1:{STRICT_PORT}"
CONTAINER = os.environ.get("IPS_CONTAINER", "isabelle-pool-server")
SESSIONS = "/api/v1/sessions"
REPO = Path(__file__).resolve().parent.parent


class Server:
    """One server: ``call`` sends a request and prints the request line, the status and the
    JSON answer (long values shortened), and returns the answer."""

    def __init__(self, base: str, name: str) -> None:
        self.base, self.name = base, name
        self.http = httpx.Client(base_url=base, timeout=900)

    def call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None,
             lease: Optional[str] = None, quiet: bool = False, **params: Any) -> "Answer":
        headers = {"X-Lease-Id": lease} if lease else {}
        r = self.http.request(method, path, json=body, headers=headers, params=params or None)
        answer = Answer(r)
        if not quiet:
            print(f"[{self.name}] {method} {path} -> {r.status_code}")
            if body is not None:
                print("  sent:", _short(body))
            print("  got: ", _short(answer.body))
        return answer

    def session(self, label: str, theories: Optional[list] = None) -> "Session":
        r = self.call("POST", SESSIONS, {"theories": theories or ["Main"], "field": "HOL",
                                         "label": label}, quiet=True)
        assert r.status == 200, r.body
        return Session(self, r.body["session_id"], r.body["lease_id"])


class Answer:
    def __init__(self, r: httpx.Response) -> None:
        self.status, self.headers = r.status_code, r.headers
        try:
            self.body: Any = r.json()
        except ValueError:
            self.body = r.text

    def __getitem__(self, key: str) -> Any:
        return self.body[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.body.get(key, default) if isinstance(self.body, dict) else default


class Session:
    """A leased session; ``s.call("POST", "commands", {...})`` targets ``/sessions/{id}/commands``."""

    def __init__(self, server: Server, sid: str, lease: str) -> None:
        self.server, self.sid, self.lease = server, sid, lease

    def call(self, method: str, tail: str, body: Optional[Dict[str, Any]] = None, **kw: Any) -> Answer:
        return self.server.call(method, f"{SESSIONS}/{self.sid}/{tail}", body, self.lease, **kw)

    def step(self, command: str, timeout: float = 60, **kw: Any) -> Answer:
        return self.call("POST", "commands", {"command": command, "timeout": timeout}, **kw)

    def close(self) -> None:
        self.server.call("DELETE", f"{SESSIONS}/{self.sid}", lease=self.lease, quiet=True)


def _short(value: Any, limit: int = 600) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value
    return text if len(text) <= limit else text[:limit] + f" … ({len(text)} chars)"


def _ready(base: str) -> Optional[str]:
    try:
        return str(httpx.get(base + "/", timeout=5).json().get("ml_mode"))
    except Exception:  # pylint: disable=broad-exception-caught
        return None


_STOP: list = []


def start_strict() -> Server:
    """A strict server (``ISABELLE_ALLOW_ML_COMMANDS=false``) on ``STRICT_PORT``: reused if one
    answers there; else started in the container (``docker exec``; the port is published by
    docker-compose.yml) or, inside the container, as a child process. ``stop_strict`` ends it."""
    if _ready(STRICT_URL) == "strict":
        return Server(STRICT_URL, "strict")
    env = {"ISABELLE_ALLOW_ML_COMMANDS": "false", "ISABELLE_SERVER_PORT": str(STRICT_PORT),
           "ISABELLE_SERVER_HOST": "0.0.0.0", "ISABELLE_INITIAL_SESSIONS": "0",
           "ISABELLE_POOL_SIZE": "2", "ISABELLE_SERVER_LOG_DIR": "/tmp/ips_strict_logs"}
    if shutil.which("docker") and not Path("/.dockerenv").exists():
        exports = " ".join(f"{k}={v}" for k, v in env.items())
        subprocess.run(["docker", "exec", "-d", CONTAINER, "bash", "-lc",
                        # `;`, not `&&`: only the server is backgrounded, so $! is its pid
                        f"mkdir -p /tmp/ips_strict_logs; cd /app; {exports} python -m "
                        "server.app.main > /tmp/ips_strict_logs/stdout.log 2>&1 & echo $! > "
                        "/tmp/ips_strict.pid"], check=True)
        _STOP.append(lambda: subprocess.run(["docker", "exec", CONTAINER, "bash", "-lc",
                                             "kill -TERM $(cat /tmp/ips_strict.pid)"], check=False))
    else:
        Path(env["ISABELLE_SERVER_LOG_DIR"]).mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen([sys.executable, "-m", "server.app.main"], cwd=str(REPO),
                                env={**os.environ, **env}, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        _STOP.append(proc.terminate)
    deadline = time.monotonic() + 300
    while _ready(STRICT_URL) != "strict":
        if time.monotonic() > deadline:
            stop_strict()
            raise RuntimeError(f"no strict server on {STRICT_URL} after 300 s")
        time.sleep(3)
    return Server(STRICT_URL, "strict")


def stop_strict(wait_s: float = 180) -> None:
    """Stop the strict server ``start_strict`` started (one it reused keeps running), and wait
    until it no longer answers (a graceful stop also stops its gateway)."""
    started = bool(_STOP)
    while _STOP:
        _STOP.pop()()
    deadline = time.monotonic() + wait_s
    while started and _ready(STRICT_URL) is not None and time.monotonic() < deadline:
        time.sleep(2)
