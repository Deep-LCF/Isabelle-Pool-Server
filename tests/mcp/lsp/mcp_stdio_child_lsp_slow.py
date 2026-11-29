"""A child process for tests/mcp/lsp/test_lsp_stdio_end.py (C4, re-audit MCP4-6, mutant E1-m5b):
the LSP MCP under its own ``main()`` over stdio, with a fake prover-server client (no IPS
server) whose scratch loads take ``load_s`` seconds and whose create takes ``create_s``. Not a
test module. The reviewer's ``r4audit_MCP/tests/r4_lsp_child.py``.

argv: <log file> <load_s> <create_s>

Every create, load start, release and close is appended to the log as a JSON line with a
monotonic time.
"""

import asyncio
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

from tests.mcp.lsp.test_lsp_connections import LspFake  # noqa: E402  pylint: disable=wrong-import-position

LOG, LOAD_S, CREATE_S = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])


def log(what: str) -> None:
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": time.monotonic(), "what": what}) + "\n")


class _Lsp(LspFake):
    async def create_session(self, *args, **kwargs):
        if CREATE_S:
            log("create start")
            await asyncio.sleep(CREATE_S)
        out = await super().create_session(*args, **kwargs)
        log(f"create {out['session_id']}")
        return out

    async def load_document(self, session_id, text, **kw):
        log(f"load {session_id} start")
        await asyncio.sleep(LOAD_S)
        return await super().load_document(session_id, text, **kw)

    async def release_session(self, session_id, lease_id=None):
        await asyncio.sleep(0.05)
        log(f"release {session_id}")
        return await super().release_session(session_id, lease_id)

    async def close_session(self, session_id, lease_id=None):
        await asyncio.sleep(0.05)
        log(f"close {session_id}")
        return await super().close_session(session_id, lease_id)


def main() -> None:
    from mcp_servers.lsp import app, server  # pylint: disable=import-outside-toplevel

    server.pool._client = _Lsp()  # pylint: disable=protected-access
    log("child start")
    try:
        app.main()
    finally:
        log("child exit")


if __name__ == "__main__":
    main()
