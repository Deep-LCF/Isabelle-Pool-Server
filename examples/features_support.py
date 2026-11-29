"""Helpers for examples/features.ipynb: raw HTTP calls that print what was sent and what came
back.

Raw HTTP on purpose (owner, 2026-11-17): the features are response fields and error words, so
the notebook shows the exact request and answer. Light on purpose (owner, 2026-11-19: "it is
just a feature demo"): it uses the one server it is pointed at (``IPS_URL``), never starts
one, and holds one session at a time.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

import httpx

URL = os.environ.get("IPS_URL", "http://127.0.0.1:8000")
SESSIONS = "/api/v1/sessions"


class Server:
    """One server: ``call`` sends a request and prints the request line, the status and the
    JSON answer (long values shortened), and returns the answer."""

    def __init__(self, base: str = URL, name: str = "server") -> None:
        self.base, self.name = base, name
        self.http = httpx.Client(base_url=base, timeout=300)

    def call(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        lease: Optional[str] = None,
        quiet: bool = False,
        **params: Any,
    ) -> "Answer":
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
        r = self.call(
            "POST",
            SESSIONS,
            {"theories": theories or ["Main"], "field": "HOL", "label": label},
            quiet=True,
        )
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
    """A leased session; ``s.call("POST", "commands", {...})`` targets
    ``/sessions/{id}/commands``."""

    def __init__(self, server: Server, sid: str, lease: str) -> None:
        self.server, self.sid, self.lease = server, sid, lease

    def call(
        self, method: str, tail: str, body: Optional[Dict[str, Any]] = None, **kw: Any
    ) -> Answer:
        return self.server.call(method, f"{SESSIONS}/{self.sid}/{tail}", body, self.lease, **kw)

    def step(self, command: str, timeout: float = 60, **kw: Any) -> Answer:
        return self.call("POST", "commands", {"command": command, "timeout": timeout}, **kw)

    def close(self) -> None:
        self.server.call("DELETE", f"{SESSIONS}/{self.sid}", lease=self.lease, quiet=True)


def _short(value: Any, limit: int = 600) -> str:
    text = (
        json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value
    )
    return text if len(text) <= limit else text[:limit] + f" … ({len(text)} chars)"
