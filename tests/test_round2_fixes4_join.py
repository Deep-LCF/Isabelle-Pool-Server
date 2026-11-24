"""Fourth fix round, where C1's two halves meet: the LSP's fill advice on REAL server bodies, one
per cause (the brief's C1 test: "the LSP's answer on real HEAD bodies for each cause"). The
bodies come from the server's own fill job on the fakes of its tests (the FILL helper's C1 tests,
``tests/test_round2_fixes4_c1.py``); the LSP reads only ``stopped_by`` and ``final_check.cause``.
The MCP helper's tests check the LSP's reading of each word on a body with that word set.

Replacement round (A5): the cause is worded on the line that says the lemmas were not checked
(``lemmas: null``, CONTRACT §2). A body from a server before the lemma verdicts gets ``lemmas:
null`` as the contract states it for a job whose final load gave no record; the server's own
``stopped_by`` and ``cause`` words are still checked as it wrote them."""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402
from server.app.services import fill_ends  # noqa: E402
from tests import test_isolation_round as tir  # noqa: E402
from tests import test_round2_fixes4_c1 as c1  # noqa: E402
from tests.test_fill_sorry_check import _run_job  # noqa: E402
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _chain  # noqa: E402

CALL_AGAIN = "call isabelle_fill_sorries again"
NOT_CHECKED = "The lemmas of patched_text were not checked"


def _advice(body: Dict[str, Any]) -> str:
    return " ".join(fill_tools.shape(body, continuing=False)["advice"])


def _ended(body: Dict[str, Any], stopped_by: Any, cause: str) -> Dict[str, Any]:
    assert (body["stopped_by"], body["final_check"]["cause"]) == (stopped_by, cause), (
        body["stopped_by"], body["final_check"])
    body.setdefault("lemmas", None)  # no lemma record: the final load did not run or failed
    return body


def test_join_a_final_load_that_timed_out_reads_the_plain_not_checked_line():
    body = _ended(_run_job(_chain({}, report=dict(THREE_PATCHED, timed_out=True)), tir.THREE,
                           tir.THREE_CMDS, try0_s=1).to_dict(), None, "load_failed")
    (line,) = [a for a in fill_tools.shape(body, continuing=False)["advice"]
               if a.startswith(NOT_CHECKED)]
    assert line.endswith(fill_advice.NOT_CHECKED.split("own place. ", 1)[1]), line
    assert "memory" not in line


def test_join_a_memory_error_at_critical_reads_no_call_again():
    sess = c1._OomSess({(0, "by simp"): c1._ans(proves=["a"]),  # pylint: disable=protected-access
                        (2, "using a by simp"): c1._ans(proves=["b"], rests=["a"])},
                       probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                       hammer=c1._hammer({2: "using a by simp"}))

    async def go() -> Any:
        mgr = c1._CriticalMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await c1._until(lambda: job.status in c1.TERMINAL)  # pylint: disable=protected-access
        return job.to_dict()

    body = _ended(asyncio.run(go()), "memory_error", "memory_error")
    text = _advice(body)
    assert CALL_AGAIN not in text and "unknown" in text and "isabelle_memory_status()" in text, text


def test_join_memory_critical_alone_is_worded_apart():
    sess = c1._chain({(2, "using a by simp"): c1._ans(), (5, "using b by simp"): c1._ans()})  # pylint: disable=protected-access
    plain, holder = sess.hammer, {}

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        out = plain(s, i, g, isar)
        if i == 4:
            holder["mgr"].memory.last_state = "critical"
        return out

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        holder["mgr"] = mgr
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await c1._until(lambda: job.status in c1.TERMINAL)  # pylint: disable=protected-access
        return job.to_dict()

    body = _ended(asyncio.run(go()), None, "memory_critical")
    text = _advice(body)
    assert "after a memory error" not in text and "no memory error happened" in text, text


@pytest.mark.parametrize("by", [fill_ends.StoppedBy.RELEASE, fill_ends.StoppedBy.CLOSE,
                                fill_ends.StoppedBy.REAP], ids=lambda b: b.value)
def test_join_a_release_a_close_and_the_reap_read_as_themselves(by):
    body = _ended(c1._stopped(False, stopped_by=by), by.value, by.value)  # pylint: disable=protected-access
    text = _advice(body)
    assert "after a memory error" not in text and "no memory error happened" not in text, text


def test_join_max_total_s_reads_as_the_budget():
    sess = c1._chain({(2, "using a by simp"): c1._ans(), (5, "using b by simp"): c1._ans()})  # pylint: disable=protected-access
    slow, clock = sess.hammer, c1.FakeClock()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            clock.advance(0.7)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1,  # pylint: disable=protected-access
                                    max_total_s=0.5))
        await c1._until(lambda: job.status in c1.TERMINAL)  # pylint: disable=protected-access
        return job.to_dict()

    with clock:
        body = _ended(asyncio.run(go()), None, "max_total_s")
    text = _advice(body)
    assert "max_total_s" in text and "memory error" not in text, text
