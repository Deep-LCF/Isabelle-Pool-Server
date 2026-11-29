"""C3 of the replacement round, the MCP findings of the fifth re-audit (``BUILDER_BRIEF_ROUND2_
FIXES6.md`` §4; ``claude-work/2026-11-24-review-round2-fixes5/MCP.md`` §4), where their code
still exists after A5:

- MCP7-3: the budget line advised a new job ("call isabelle_fill_sorries again later … or with a
  larger max_total_s") next to a memory end; after a memory error no new job is advised (owner
  M3, Q5). The reviewer's scratch test ``r7audit_MCP/tests/test_r7_budget_beside_memory.py``,
  inverted.
- MCP7-4: the LSP README said a memory error is "either field" (``stopped_by``,
  ``final_check.cause``); a row's or leaf's ``cut_by`` counts too.
- MCP7-5: no MCP test read a ``cut_by`` the server wrote. Two joins on the server's own bodies:
  its fill job (``FakeClock``) leaves rows untried by the budget and the LSP lists them on the
  budget line, by their ``cut_by``; the real DELETE route's 404 record leaves a row untried and
  the LSP lists it on the stop line, with the ``cut_by`` the server wrote.

MCP7-1 and MCP7-2 went with A5 (their code is gone: the refused and unconfirmed rows, the
candidates' labels, ``may_rest_on``). Fakes only: no server."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402  (after the mcp check)
from tests.mcp.lsp.test_lsp_fill_ends import _lsp, _through  # noqa: E402,F401  (fixture lsp)

ROOT = Path(__file__).resolve().parents[3]
BUDGET_HEAD = "The job's max_total_s ran out before"


def _listed(line: str) -> List[int]:
    return [
        int(n)
        for group in re.findall(r"line\(s\) \[([\d, ]*)\]", line)
        for n in group.split(",")
        if n.strip()
    ]


def _row(line: int, outcome: str, **kw: Any) -> Dict[str, Any]:
    row = {
        "index": line,
        "line": line,
        "outcome": outcome,
        "method": None,
        "reason": None,
        "rests_on": [],
        "confirmed": None,
        "tried": True,
        "cut_by": None,
    }
    row.update(kw)
    return row


# ---------------------------------------------------------------------------------- MCP7-3
def _memory_ended_with_a_budget_row() -> Dict[str, Any]:
    """A ``parallel`` job: a helper's step whose slot wait passed ``max_total_s`` (cut by the
    budget) while the job's own step died of memory (by reading of ``fill_sorries.py``)."""
    rows = [
        _row(2, "error", reason="the job's prover ran out of memory and died"),
        _row(4, "skipped", reason="max_total_s while queued", tried=False, cut_by="max_total_s"),
        _row(
            6,
            "skipped",
            reason="not tried: a memory error stopped the job",
            tried=False,
            cut_by="memory_error",
        ),
    ]
    return {
        "status": "error",
        "n": 3,
        "done": 3,
        "filled": 0,
        "results": rows,
        "lemmas": None,
        "patched_text": "",
        "error": "a memory error stopped the job",
        "stopped_by": "memory_error",
        "final_check": {
            "status": "not_run",
            "loads": 0,
            "cause": "memory_error",
            "reason": "the job's prover ran out of memory and died",
        },
    }


def test_mcp7_3_a_budget_row_in_a_memory_ended_job_gets_no_call_again():
    body = _memory_ended_with_a_budget_row()
    assert fill_advice.memory_end(body)
    advice = fill_tools.shape(body, continuing=False)["advice"]
    print("MCP7-3:", advice)
    (budget,) = [a for a in advice if a.startswith(BUDGET_HEAD)]
    assert _listed(budget) == [4]
    assert "call isabelle_fill_sorries again" not in budget
    assert "larger max_total_s" not in budget
    assert "unknown" in budget and "isabelle_memory_status()" in budget
    text = " ".join(advice).replace("whether and when to call", "")
    assert "call isabelle_fill_sorries again" not in text


def test_mcp7_3_control_a_budget_row_with_no_memory_end_still_says_call_again():
    body = _memory_ended_with_a_budget_row()
    body["results"] = body["results"][:2]
    body.update(stopped_by=None, error=None)
    body["final_check"].update(cause="max_total_s", reason="max_total_s")
    assert not fill_advice.memory_end(body)
    (budget,) = [
        a for a in fill_tools.shape(body, continuing=False)["advice"] if a.startswith(BUDGET_HEAD)
    ]
    assert "call isabelle_fill_sorries again" in budget and "larger max_total_s" in budget


# ---------------------------------------------------------------------------------- MCP7-4
def test_mcp7_4_the_readme_counts_a_row_s_cut_by_as_a_memory_end():
    text = " ".join(
        (ROOT / "mcp_servers" / "lsp" / "README.md").read_text(encoding="utf-8").split()
    )
    assert "either field says `memory_error`" not in text
    assert "a row's or leaf's `cut_by` says `memory_error`" in text


# ---------------------------------------------------------------------------------- MCP7-5
def test_mcp7_5_the_server_s_budget_cut_rows_are_on_the_budget_line():
    """The server's own fill job: the first step uses the budget; the server writes ``cut_by:
    max_total_s`` on the two rows it never tried, and the LSP lists exactly those on the budget
    line (not as stopped, not by hand)."""
    from tests.fill import test_fill_isolation as tir  # pylint: disable=import-outside-toplevel
    from tests.fill.test_fill_sorry_check import _CheckSess  # pylint: disable=import-outside-toplevel
    from tests.fill.test_fill_isolation import FakeClock  # pylint: disable=import-outside-toplevel

    clock = FakeClock()
    none = {"found": True, "subgoals": 1, "results": ["No proof found"]}

    def hammer(_s: Any, i: int, _g: int, _isar: bool) -> Any:
        if i == 0:
            clock.advance(0.7)
        return none

    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=hammer)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, max_total_s=0.5))  # pylint: disable=protected-access
        t0 = time.monotonic()
        while job.status not in ("done", "cancelled", "error") and time.monotonic() - t0 < 10:
            await asyncio.sleep(0.005)
        return job.to_dict()

    with clock:
        body = asyncio.run(go())
    cut = [r["line"] for r in body["results"] if r["cut_by"] == "max_total_s" and not r["tried"]]
    assert len(cut) == 2, [(r["line"], r["tried"], r["cut_by"]) for r in body["results"]]
    advice = fill_tools.shape(body, continuing=False)["advice"]
    print("MCP7-5 budget:", advice)
    (budget,) = [a for a in advice if a.startswith(BUDGET_HEAD)]
    assert _listed(budget) == cut
    assert not [a for a in advice if "by hand" in a and any(str(ln) in a for ln in cut)]


def test_mcp7_5_the_real_delete_404_s_untried_rows_are_on_the_stop_line(
    monkeypatch: Any, lsp: Any, tmp_path: Any
) -> None:
    """The real DELETE route's 404 record (the session died of memory under the DELETE): the
    server writes ``tried: false`` and a ``cut_by`` on each row it never tried; the LSP's stop
    line lists exactly those rows, with the memory wording."""
    from tests.fill.test_fill_delete_memory_death import _delete_route  # pylint: disable=import-outside-toplevel

    _sess, deleted, _other = _delete_route(monkeypatch)
    record = deleted.json()["fill_job"]
    untried = [r for r in record["results"] if r["tried"] is False]
    assert untried and all(r["cut_by"] for r in untried), record["results"]
    out = _through(lsp, tmp_path, "isabelle_fill_cancel", record)
    print("MCP7-5 stop:", out["advice"])
    (stop,) = [a for a in out["advice"] if "were tried" in a]
    assert _listed(stop) == [r["line"] for r in untried]
    assert "unknown" in stop and "isabelle_memory_status()" in stop
