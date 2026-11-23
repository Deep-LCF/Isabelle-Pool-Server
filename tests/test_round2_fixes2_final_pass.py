"""Second fix round, where A2 meets MCP-4: the final check loads ``patched_text`` in the job's own
session, so from that load on the document is not the submitted text. The status says ``pass`` 2
from then on, as from the split pass's reload (round 2 fixes D1, MCP-4): the LSP MCP shows a read
of the file's session only while ``pass`` is 1 before and after it, so a read during the final
check would otherwise show ``patched_text``'s state as the file's."""
from __future__ import annotations

import asyncio
import time
from typing import Any, List, Tuple

from tests import test_isolation_round as tir
from tests.test_fill_sorry_fix2 import _ans, _chain


def test_the_status_says_pass_2_from_the_final_checks_load_on() -> None:
    sess = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain = sess.load_document

    def slow(text: str, *a: Any, **k: Any) -> Any:
        time.sleep(0.3)
        return plain(text, *a, **k)

    sess.load_document = slow  # type: ignore[method-assign]

    async def go() -> Tuple[List[Tuple[Any, Any]], Any]:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        seen = []
        while job.status not in ("done", "cancelled", "error"):
            body = job.to_dict()
            seen.append(((body["final_check"] or {}).get("status"), body["pass"]))
            await asyncio.sleep(0.02)
        return seen, job.to_dict()

    seen, body = asyncio.run(go())
    during = [p for status, p in seen if status == "running"]
    assert during and set(during) == {2}, seen  # the session holds patched_text, not the text
    assert body["final_check"]["status"] == "confirmed" and body["pass"] == 2  # it still does
