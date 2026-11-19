"""Helpers shared by the live layer's fixtures and tests (see conftest.py)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import httpx

LIVE = os.environ.get("ISABELLE_LIVE_TESTS") == "1" and sys.platform.startswith("linux")
MAIN_URL = os.environ.get("ISABELLE_LIVE_URL", "http://localhost:8000")
REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
GUARD_LOG = Path(os.environ.get("ISABELLE_LIVE_LOG_DIR", tempfile.gettempdir())) / "ips_live_poly_guard.log"
SECOND_PORT = 8001
LIVE_HEAVY = os.environ.get("ISABELLE_LIVE_HEAVY") == "1"  # opt-in: second servers, builds
CLOSE_RETRY_S = 60.0  # how long a test's closing waits out a busy session (409 + Retry-After)

AUTO_MARKERS = ("Auto Quickcheck", "Auto solve_direct", "Quickcheck found",
                "could be solved directly")


# ---------------------------------------------------------------- processes


def poly_pids() -> Set[int]:
    """Pids of every poly process visible here (the container's own ps)."""
    out = subprocess.run(["ps", "-eo", "pid,comm"], capture_output=True, text=True,
                         check=False).stdout
    pids: Set[int] = set()
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1].startswith("poly"):
            pids.add(int(parts[0]))
    return pids


def cpu_seconds(pids: Set[int]) -> Dict[int, int]:
    """Cumulative CPU seconds per pid (missing pids are left out)."""
    if not pids:
        return {}
    out = subprocess.run(["ps", "-o", "pid=,times=", "-p", ",".join(map(str, pids))],
                         capture_output=True, text=True, check=False).stdout
    res: Dict[int, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            res[int(parts[0])] = int(parts[1])
    return res


def wait_for_new_polys_to_exit(before: Set[int], secs: float) -> Set[int]:
    """Wait up to ``secs`` for poly processes not in ``before`` to exit; return the rest."""
    deadline = time.monotonic() + secs
    left = poly_pids() - before
    while left and time.monotonic() < deadline:
        time.sleep(1.0)
        left = poly_pids() - before
    return left


def main_mode() -> Optional[str]:
    """The main server's ``ml_mode`` (``strict`` | ``permissive``), or None if it does not answer."""
    try:
        return str(httpx.get(MAIN_URL + "/", timeout=30).json().get("ml_mode"))
    except Exception:  # pylint: disable=broad-exception-caught
        return None


# ---------------------------------------------------------------- HTTP client


class Api:
    """The few REST calls the seeds need, synchronous, with explicit lease handling."""

    S = "/api/v1/sessions"

    def __init__(self, base: str, uds: Optional[str] = None) -> None:
        self.base = base
        transport = httpx.HTTPTransport(uds=uds) if uds else None  # SRV-32's socket
        self.http = httpx.Client(base_url=base, timeout=600.0, transport=transport)

    def close(self) -> None:
        self.http.close()

    def _h(self, lease: Optional[str]) -> Dict[str, str]:
        return {"X-Lease-Id": lease} if lease else {}

    def ready(self) -> bool:
        try:
            return self.http.get("/readyz", timeout=5).status_code == 200
        except httpx.HTTPError:
            return False

    def create(self, theories: Optional[List[str]] = None, field: str = "HOL",
               label: str = "live-test") -> httpx.Response:
        return self.http.post(self.S, json={"theories": theories or ["Main"], "field": field,
                                            "label": label})

    def session(self, theories: Optional[List[str]] = None, field: str = "HOL",
                label: str = "live-test") -> "LiveSession":
        r = self.create(theories, field, label)
        r.raise_for_status()
        body = r.json()
        return LiveSession(self, body["session_id"], body.get("lease_id"))


class LiveSession:
    """One leased session; use as a context manager so it is always closed."""

    def __init__(self, api: Api, sid: str, lease: Optional[str]) -> None:
        self.api, self.sid, self.lease = api, sid, lease

    def __enter__(self) -> "LiveSession":
        return self

    def __exit__(self, exc_type: Any, *exc: Any) -> None:
        """Close the session. When the test body succeeded, the close must work (audit F10:
        a swallowed failed close let the poly guard tidy up and the test pass); when the body
        raised, a failed close is only printed, so the test's own error stays the reported one."""
        problem = self.close_session()
        if problem and exc_type is None:
            raise AssertionError(problem)
        if problem:
            print(f"\nLiveSession: {problem}")

    def close_session(self) -> Optional[str]:
        """Close it: None when closed, or gone already (a 404: the test or the server ended it);
        a 409 is retried after its ``Retry-After`` for at most ``CLOSE_RETRY_S``; anything else
        is the problem, as text."""
        deadline = time.monotonic() + CLOSE_RETRY_S
        while True:
            try:
                r = self.api.http.delete(f"{Api.S}/{self.sid}", headers=self.api._h(self.lease),
                                         timeout=180)
            except httpx.HTTPError as exc:
                return f"close of session {self.sid} failed: {type(exc).__name__}: {exc}"
            if r.status_code in (200, 404):
                return None
            wait = float(r.headers.get("Retry-After") or 0)
            if r.status_code == 409 and wait > 0 and time.monotonic() + wait < deadline:
                time.sleep(wait)
                continue
            return f"close of session {self.sid} answered {r.status_code}: {r.text[:300]}"

    def _url(self, tail: str) -> str:
        return f"{Api.S}/{self.sid}/{tail}"

    def post(self, tail: str, body: Optional[Dict[str, Any]] = None,
             timeout: float = 600.0) -> httpx.Response:
        return self.api.http.post(self._url(tail), json=body, headers=self.api._h(self.lease),
                                  timeout=timeout)

    def get(self, tail: str, params: Optional[Dict[str, Any]] = None) -> httpx.Response:
        return self.api.http.get(self._url(tail), params=params, headers=self.api._h(self.lease))

    def info(self) -> httpx.Response:
        return self.api.http.get(f"{Api.S}/{self.sid}", headers=self.api._h(self.lease))

    def enter(self, name: str, imports: Optional[List[str]] = None) -> Dict[str, Any]:
        r = self.post(f"enter_theory/{name}", {"imports": imports or ["Main"]})
        r.raise_for_status()
        return r.json()

    def command(self, cmd: str, timeout: float = 60.0) -> Dict[str, Any]:
        r = self.post("commands", {"command": cmd, "timeout": timeout}, timeout=timeout + 120)
        r.raise_for_status()
        return r.json()

    def verify_chunk(self, chunk: str, timeout: float = 60.0) -> httpx.Response:
        return self.post("verify_chunk", {"chunk": chunk, "timeout": timeout},
                         timeout=timeout + 120)

    def document(self, text: str, timeout: float = 120.0, report: bool = True,
                 thy_name: Optional[str] = None) -> httpx.Response:
        body: Dict[str, Any] = {"text": text, "timeout": timeout, "report": report}
        if thy_name is not None:
            body["thy_name"] = thy_name
        return self.api.http.put(self._url("document"), json=body,
                                 headers=self.api._h(self.lease), timeout=timeout + 180)

    def sledgehammer(self, timeout_s: int = 3) -> httpx.Response:
        return self.post("sledgehammer", {"timeout_s": timeout_s}, timeout=timeout_s + 180)


def auto_lines(payload: Any) -> List[str]:
    """Lines of auto-tool output (Auto Quickcheck / Auto solve_direct) anywhere in a payload."""
    text = payload if isinstance(payload, str) else json.dumps(payload)
    text = text.replace("\\n", "\n")
    return [ln for ln in text.splitlines() if any(m in ln for m in AUTO_MARKERS)]
