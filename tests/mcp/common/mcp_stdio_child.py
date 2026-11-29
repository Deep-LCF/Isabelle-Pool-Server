"""A child process for tests/mcp/common/test_stdio_end.py (E1, re-audit MCP2-4): one MCP server of
this repository over stdio, started by its own ``main()``, with a fake prover-server client
(no IPS server). Not a test module (pytest collects ``test_*.py`` only).

argv: <server: lsp | stepwise> <log file> <busy_s> [<busy session ids, comma-separated>]

Every create, release and close the fake sees is appended to the log as a JSON line with a
monotonic time, so the parent can read what the MCP did before its process ended. ``busy_s`` >
0: the connection's session still runs an operation at the end; from the first refused release
or close, the server refuses both (409 ``session_busy``) for ``busy_s`` seconds, then accepts.
With the fourth argument only those sessions are busy (the others are free at once).
"""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)  # the repository root
# The root, not the script's own folder (Python puts it first): a folder of tests/ named like a
# library (tests/mcp) would hide the library.
sys.path[:] = [ROOT] + [p for p in sys.path if os.path.abspath(p or os.curdir) != HERE]

import httpx  # noqa: E402  pylint: disable=wrong-import-position

from tests.mcp.common.test_connections import _StepwiseFake  # noqa: E402  pylint: disable=wrong-import-position
from tests.mcp.lsp.test_lsp_connections import LspFake  # noqa: E402  pylint: disable=wrong-import-position

SERVER, LOG, BUSY_S = sys.argv[1], sys.argv[2], float(sys.argv[3])
BUSY_IDS = set(sys.argv[4].split(",")) if len(sys.argv) > 4 and sys.argv[4] else None


def log(what: str) -> None:
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": time.monotonic(), "what": what}) + "\n")


class _Busy:  # pylint: disable=too-few-public-methods
    """The session's last operation, which runs for ``BUSY_S`` s from the first refusal."""

    def __init__(self) -> None:
        self.until = None

    def refuse(self, sid: str, what: str) -> bool:
        if BUSY_S <= 0 or (BUSY_IDS is not None and sid not in BUSY_IDS):
            return False
        now = time.monotonic()
        if self.until is None:
            self.until = now + BUSY_S
        if now >= self.until:
            return False
        log(f"{what} {sid}: 409 session_busy")
        return True


BUSY = _Busy()


def _busy_error() -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://t/api/v1/sessions/x/release")
    resp = httpx.Response(
        409,
        json={
            "error": "session_busy",
            "detail": "busy",
            "state": "unchanged",
            "retry": "after_seconds",
            "retry_after_s": 5,
        },
        request=req,
    )
    return httpx.HTTPStatusError("409", request=req, response=resp)


class _Lsp(LspFake):
    async def create_session(self, *args, **kwargs):  # a scratch session (run_code, attempts)
        out = await super().create_session(*args, **kwargs)
        log(f"create {out['session_id']} label={kwargs.get('label')}")
        return out

    async def release_session(self, session_id, lease_id=None):
        if BUSY.refuse(session_id, "release"):
            raise _busy_error()
        log(f"release {session_id}: ok")
        return await super().release_session(session_id, lease_id)

    async def close_session(self, session_id, lease_id=None):
        if BUSY.refuse(session_id, "close"):
            raise _busy_error()
        log(f"close {session_id}: ok")
        return await super().close_session(session_id, lease_id)


class _Stepwise(_StepwiseFake):
    async def close_session(self, sid, lease_id=None):
        if BUSY.refuse(sid, "close"):
            raise _busy_error()
        log(f"close {sid}: ok")
        return await super().close_session(sid, lease_id)


def main() -> None:
    if SERVER == "lsp":
        from mcp_servers.lsp import (
            app,  # pylint: disable=import-outside-toplevel
            server,  # pylint: disable=import-outside-toplevel
        )

        server.pool._client = _Lsp()  # pylint: disable=protected-access
    else:
        from mcp_servers.stepwise import app  # type: ignore[no-redef]  # pylint: disable=import-outside-toplevel

        app.pool._client = _Stepwise()  # pylint: disable=protected-access
    log("child start")
    try:
        app.main()
    finally:
        log("child exit")


if __name__ == "__main__":
    main()
