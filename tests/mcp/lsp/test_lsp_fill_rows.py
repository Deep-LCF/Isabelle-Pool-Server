"""C3 of the fifth fix round, the LSP side (``BUILDER_BRIEF_ROUND2_FIXES5.md`` Part C; owner Q8-4:
per-row fields now; re-audit MCP6-3).

Every fill row and every split leaf carries ``tried`` (bool) and ``cut_by`` (null, or an end word
of ``fill_ends``: what cut some of the row's work, the row untried, an untried leaf or a skipped
isar retry). The LSP reads only these fields: the two row phrases are gone (``max_total_s`` in a
row's ``reason``; the "not tried" prefix). A "not tried" list names only rows never tried
(MCP6-3). A server older than the fields gets a neutral wording.

Its tests of the rows the final check refused (MCP6-1, ``final_check_refused``) and of the rows the
budget left unconfirmed went with those rules in the replacement round: no row waits on another
row, and ``tests/test_round2_fixes6_mcp_a5.py`` states the row and lemma verdicts that replace
them.

The reviewer's scratch tests ``r6audit_MCP/tests/test_r6_c5_cancelled_list.py`` and
``test_r6_c1_budget_rows.py``, inverted; the cancelled job is the server's own fill job on fakes.
Fakes only: no server."""

from __future__ import annotations

import asyncio
import copy
import re
from typing import Any, Dict, List

import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402  (after the mcp check)
from tests.fill import test_fill_isolation as tir  # noqa: E402
from tests.fill.test_fill_sorry_check import _CheckSess  # noqa: E402


def _advice(body: Dict[str, Any]) -> List[str]:
    return fill_tools.shape(body, continuing=False)["advice"]


def _listed(line: str) -> List[int]:
    """Every line number the advice line lists (its ``line(s) [...]`` lists)."""
    return [
        int(n)
        for group in re.findall(r"line\(s\) \[([\d, ]*)\]", line)
        for n in group.split(",")
        if n.strip()
    ]


# ------------------------------------------------ MCP6-3: "not tried" lists name untried rows


def test_c3_a_cancelled_job_lists_only_rows_never_tried():
    """MCP6-3 (a): row 1 was tried (the hammer found nothing), the DELETE landed while row 2's
    hammer ran. The cancelled line names only the rows never tried; row 1 is "prove by hand"."""
    holder: dict = {}

    def hammer(s: Any, index: int, g: int, isar: bool) -> Any:
        if index == 2:  # row 2: the DELETE arrives while this step runs
            holder["cancel"].set()
        return {"found": True, "subgoals": 1, "results": ["No proof found"]}

    sess = _CheckSess({}, probes={0: tir.ATOM, 2: tir.ATOM, 4: tir.ATOM}, hammer=hammer)

    async def go() -> Any:
        holder["cancel"] = asyncio.Event()
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1, isar=False, split=False)  # pylint: disable=protected-access
        await holder["cancel"].wait()
        await mgr.fill.cancel_job(job.session_id, sess, final=True)
        while job.status not in ("done", "cancelled", "error"):
            await asyncio.sleep(0.02)
        return job.to_dict()

    body = asyncio.run(go())
    rows = body["results"]
    advice = _advice(body)
    print("C3 cancelled:", [(r["line"], r["outcome"], r["tried"]) for r in rows], "|", advice)
    assert body["status"] == "cancelled" and body["filled"] == 0
    assert rows[0]["outcome"] == "none" and rows[0]["tried"] is True
    never = [r["line"] for r in rows if r["tried"] is False]
    (line,) = [a for a in advice if a.startswith("The job was cancelled before")]
    assert _listed(line) == never and 1 not in never
    assert any("prove them by hand" in a and "[1]" in a for a in advice)


# ------------------------------------------------------------------ fields, never phrases


def _row(line: int, outcome: str, **kw: Any) -> Dict[str, Any]:
    row = {
        "index": line,
        "line": line,
        "outcome": outcome,
        "method": None,
        "reason": None,
        "rests_on": [],
        "confirmed": None,
        "tried": outcome not in ("skipped", "pending"),
        "cut_by": None,
    }
    if outcome == "proved":
        row["method"] = "by simp"
    row.update(kw)
    return row


def _body(rows: List[Dict[str, Any]], status: str = "done", **kw: Any) -> Dict[str, Any]:
    body = {
        "status": status,
        "n": len(rows),
        "done": len(rows),
        "filled": sum(1 for r in rows if r["outcome"] == "proved"),
        "results": rows,
        "patched_text": "",
        "error": None,
        "stopped_by": None,
        "final_check": {"status": "not_needed", "loads": 0, "reason": None, "cause": None},
    }
    body.update(kw)
    return body


def test_c3_the_budget_reads_cut_by_never_the_reason():
    """A row whose reason names ``max_total_s`` but whose ``cut_by`` is null is tried and failed
    (by hand); a row cut by the budget whose reason does not name it is on the budget line; a
    tried row whose split leaf the budget cut is "part of the work"."""
    rows = [
        _row(2, "none", reason="the hammer found nothing in max_total_s"),
        _row(4, "skipped", reason="the step did not start", cut_by="max_total_s"),
        _row(6, "split", reason="split into 2 leaves, 1 proved; 1 not tried", cut_by="max_total_s"),
    ]
    advice = _advice(_body(rows))
    print("C3 budget fields:", advice)
    (budget,) = [a for a in advice if a.startswith("The job's max_total_s ran out before")]
    assert "line(s) [4] were tried" in budget and "part of the work on line(s) [6]" in budget
    assert _listed(budget) == [4, 6]
    assert any("prove them by hand" in a and "[2]" in a for a in advice)


def test_c3_the_stop_reads_tried_never_the_prefix():
    """A job the server stopped: an untried row whose reason lacks the "not tried" prefix is on
    the stop's line (its ``cut_by``); a tried row whose reason starts with it is not."""
    rows = [
        _row(2, "skipped", reason="the session ended", cut_by="session_lost"),
        _row(4, "none", reason="not tried: a different text"),
    ]
    advice = _advice(
        _body(
            rows, status="error", stopped_by="session_lost", error="the job's session was discarded"
        )
    )
    print("C3 stop fields:", advice)
    (stop,) = [a for a in advice if "were tried" in a]
    assert _listed(stop) == [2] and "session_lost" in stop


def test_c3_a_memory_cut_row_gets_the_memory_wording():
    """``cut_by: memory_error`` on an untried row: no "call again", whatever ``stopped_by`` says
    (a DELETE first, then the memory death: FILLEND6-1)."""
    rows = [_row(2, "skipped", cut_by="memory_error")]
    advice = " ".join(_advice(_body(rows, status="error", stopped_by="cancel")))
    assert "unknown" in advice and "isabelle_memory_status()" in advice
    assert "tries them if you call" not in advice


def test_c3_an_older_server_gets_the_neutral_wording():
    """No ``tried``, ``cut_by``: no "were tried" claim, no "prove by hand", no "call
    isabelle_fill_sorries again"; the rows are named. (Its row the final check refused, and the
    neutral line for ``final_check_refused``, went with that field in the replacement round.)"""
    rows = [_row(2, "none"), _row(4, "skipped", reason="max_total_s ran out before this step")]
    older = _body(copy.deepcopy(rows))
    for r in older["results"]:
        for key in fill_advice.ROW_FIELDS:
            r.pop(key)
    advice = _advice(older)
    text = " ".join(advice)
    print("C3 older:", advice)
    assert "were tried" not in text and "prove by hand" not in text and "No sorry" not in text
    assert "call isabelle_fill_sorries again" not in text
    assert any(a.startswith("Line(s) [2, 4] are not proved") for a in advice)


def test_c3_the_two_row_phrases_are_not_read():
    """By the source: the LSP's advice compares no row text with ``max_total_s`` or "not tried"."""
    import inspect  # pylint: disable=import-outside-toplevel

    src = inspect.getsource(fill_advice)
    assert 'startswith("not tried")' not in src
    assert '"max_total_s" in str(r.get("reason")' not in src
