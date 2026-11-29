"""A child process for tests/mcp/stepwise/test_stepwise_stdio_end.py (C2, re-audit MCP4-2): the stepwise
MCP under its own ``main()`` over stdio, with a fake prover-server client (no IPS server). Not a
test module (pytest collects ``test_*.py`` only). The reviewer's ``r4audit_MCP/tests/r4_child.py``.

argv: <log file> <chunk_s> [<enter_s>]

``verify_chunk`` runs ``chunk_s`` seconds, ``enter_theory`` ``enter_s`` seconds, and a close
takes one network round trip (an await). Every acquire, chunk and close is appended to the log
as a JSON line with a monotonic time, so the parent can read what the MCP did before its process
ended.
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

from tests.mcp.common.test_connections import _StepwiseFake  # noqa: E402  pylint: disable=wrong-import-position

LOG, CHUNK_S = sys.argv[1], float(sys.argv[2])
ENTER_S = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0


def log(what: str) -> None:
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": time.monotonic(), "what": what}) + "\n")


class _Sw(_StepwiseFake):
    async def acquire_session(self, theories, field, reuse_dirty=True, **kw):
        await asyncio.sleep(0.02)
        out = await super().acquire_session(theories, field, reuse_dirty, **kw)
        log(f"acquire {out['session_id']}")
        return out

    async def enter_theory(self, sid, name, imports=None, lease_id=None):
        if ENTER_S:
            log(f"enter {sid} start")
            await asyncio.sleep(ENTER_S)
        return await super().enter_theory(sid, name, imports=imports, lease_id=lease_id)

    async def verify_chunk(self, sid, chunk, timeout=None, lease_id=None):
        log(f"chunk {sid} start")
        await asyncio.sleep(CHUNK_S)
        log(f"chunk {sid} end")
        return {"success": True, "commands": [], "proof_open": False}

    async def close_session(self, sid, lease_id=None):
        await asyncio.sleep(0.05)  # an HTTP round trip
        log(f"close {sid}")
        return await super().close_session(sid, lease_id)


def main() -> None:
    from mcp_servers.stepwise import app  # pylint: disable=import-outside-toplevel

    app.pool._client = _Sw()  # pylint: disable=protected-access
    log("child start")
    try:
        app.main()
    finally:
        log("child exit")


if __name__ == "__main__":
    main()
