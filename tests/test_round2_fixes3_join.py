"""Third fix round, where Part A meets the LSP's side of A1: a real fill job's status (the fake
prover of the job tests) while its final check runs, read through the LSP's `shape`. A row that
waits for the final check is never advised as proved or as "prove by hand"; the advice says it
waits for the final check. The MCP helper built the LSP side against the contract with fakes;
this test reads the server's own body."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from mcp_servers.lsp import fill_tools
from tests import test_isolation_round as tir
from tests.test_fill_sorry_fix2 import _ans, _chain


def _bodies_during_the_final_check() -> List[Dict[str, Any]]:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.load_document

    def slow(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        return plain(text, *a, **k)

    sess.load_document = slow  # type: ignore[method-assign]

    async def go() -> List[Dict[str, Any]]:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        seen = []
        while job.status not in ("done", "cancelled", "error"):
            seen.append(job.to_dict())
            await asyncio.sleep(0.02)
        seen.append(job.to_dict())
        return seen

    return asyncio.run(go())


def test_the_lsp_reads_a_real_awaiting_check_body_as_waiting_not_proved():
    bodies = _bodies_during_the_final_check()
    waiting = [b for b in bodies if any(r["outcome"] == "awaiting_check" for r in b["results"])]
    assert waiting, [[r["outcome"] for r in b["results"]] for b in bodies[:3]]
    body = waiting[-1]
    out = fill_tools.shape(body, continuing=True)
    text = " ".join(out["advice"])
    lines = [r["line"] for r in out["results"] if r["outcome"] == "awaiting_check"]
    assert "final check" in text, out["advice"]
    assert "prove by hand" not in text and "were proved with this job's own proofs" not in text, out["advice"]
    assert out["filled"] == body["filled"] and all(str(n) in text for n in lines), out["advice"]
    final = fill_tools.shape(bodies[-1], continuing=False)  # confirmed: proved, written as usual
    assert [r["outcome"] for r in final["results"]] == ["proved"] * 3, final["results"]
    assert "Write patched_text" in " ".join(final["advice"]), final["advice"]
