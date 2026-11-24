"""C3 of the fifth fix round, the LSP side (``BUILDER_BRIEF_ROUND2_FIXES5.md`` Part C; owner Q8-4:
per-row fields now; re-audit MCP6-1, MCP6-3).

Every fill row and every split leaf carries ``tried`` (bool), ``cut_by`` (null, or an end word
of ``fill_ends``: what cut some of the row's work, the row untried, an untried leaf or a skipped
isar retry) and ``final_check_refused`` (bool). The LSP reads only these fields: the two row
phrases are gone (``max_total_s`` in a row's ``reason``; the "not tried" prefix), and so is the
inference of a refused row from ``final_check.loads``, ``rests_on`` and ``depends_on``. A row the
final check refused gets the refused advice (it rests on sorry in patched_text) and keeps its
lemma advice, on every path (MCP6-1's three). A "not tried" list names only rows never tried
(MCP6-3). A server older than the fields gets a neutral wording.

The reviewer's scratch tests ``r6audit_MCP/tests/test_r6_c3_inference.py``,
``test_r6_c5_cancelled_list.py`` and ``test_r6_c1_budget_rows.py``, inverted. The bodies are made
by the server's own fill job on fakes; the server side of C3 is another helper's, so each test
states the fields of its rows as the contract says (``tests/fixes5_row_fields.py``: a field the
server already writes wins). Fakes only: no server."""
from __future__ import annotations

import asyncio
import copy
import re
from typing import Any, Dict, List

import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402  (after the mcp check)
from tests import test_isolation_round as tir  # noqa: E402
from tests import test_round2_fixes4_c1 as c1  # noqa: E402
from tests.fixes5_row_fields import add_row_fields, set_row  # noqa: E402
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job  # noqa: E402
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _ans  # noqa: E402
from tests.test_round2_fixes3_a3 import (  # noqa: E402
    A3CMDS, A3PATCHED, A3TEXT, CASE_A, CONSIDER, CONSIDER_CMDS)

OWN_PROOFS = "rest on this job's own proofs"
REFUSED = "The server's final check of patched_text refused"
C = tir._cmd  # pylint: disable=protected-access


def _advice(body: Dict[str, Any]) -> List[str]:
    return fill_tools.shape(body, continuing=False)["advice"]


def _listed(line: str) -> List[int]:
    """Every line number the advice line lists (its ``line(s) [...]`` lists)."""
    return [int(n) for group in re.findall(r"line\(s\) \[([\d, ]*)\]", line)
            for n in group.split(",") if n.strip()]


def _refused_line(advice: List[str]) -> str:
    (line,) = [a for a in advice if a.startswith(REFUSED)]
    return line


# ------------------------------------------------- MCP6-1: rows the final check refused


class _RaiseOnLoad(_CheckSess):
    """a (try0, clean); b and c each from a. Load 1 of the final check refuses b (it rests on x);
    load 2 raises (a backend error that is no timeout and no memory error)."""

    def __init__(self, plan: Dict[Any, Any], raise_on: int) -> None:
        super().__init__({(0, "by simp"): _ans(proves=["a"]),
                          (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                          (4, "using a by auto"): _ans(proves=["c"], rests=["a"])},
                         probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                         hammer=_hammer({2: "using a by simp", 4: "using a by auto"}),
                         reload_report=THREE_PATCHED)
        self.plan, self.raise_on = plan, raise_on

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        if len(self.loads) + 1 == self.raise_on:
            self.loads.append(0.0)
            raise RuntimeError("py4j: an answer the backend could not give")
        return super().load_document(text, *a, **k)

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        if not self.pass2:
            return super().fill_check_at_command(index, text, check_s)
        return self.plan.get((text, len(self.loads)), _ans())


def test_c3_a_row_load_1_refused_gets_the_refused_advice_when_load_2_raises():
    """Path 1: load 1 refuses b (rests on x in patched_text), load 2 raises. b is on the refused
    line with its lemma x, not on the "rest on this job's own proofs ... call again" line, whatever
    ``final_check.loads`` says."""
    sess = _RaiseOnLoad({("using a by simp", 1): _ans(rests=["x"])}, raise_on=2)
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    _a, b, c = body["results"]
    set_row(b, tried=True, cut_by=None, final_check_refused=True)  # the server's word for b
    add_row_fields(body)
    advice = _advice(body)
    print("C3 path 1:", body["final_check"], "|", advice)
    assert len(sess.loads) == 2 and body["final_check"]["status"] == "not_confirmed"
    assert b["outcome"] == "rests_on_sorry" and "x" in b["rests_on"]
    assert fill_advice.refused_by_check(b) and not fill_advice.refused_by_check(c)
    line = _refused_line(advice)
    assert "[2]" in line and "x" in line and "still contain(s) sorry" in line
    own = [a for a in advice if OWN_PROOFS in a]
    assert own and _listed(own[0]) == [3]


class _CandSess(_CheckSess):
    """CONSIDER (third round's decision-4 fixture): t1 proves the consider, t2 uses its case fact
    a (a candidate), t3 is not proved. The final check's load 1 refuses t2 (a still rests on a
    sorry there, as the fake says: y); load 2 times out (``second_ok``: it confirms the rest)."""

    def __init__(self, second_ok: bool = False) -> None:
        hyp = _ans(hyps=[CASE_A], prior=["an unnamed sorry"])
        self.second_ok = second_ok
        self.patched = {"success": True, "commands": [
            C(0, "lemma", 1), C(1, "proof", 2), C(2, "consider", 3, 3), C(3, "by", 3, 45),
            C(4, "then", 4, 3), C(5, "show", 4, 8), C(6, "proof", 5, 3), C(7, "case", 6, 5),
            C(8, "show", 7, 5), C(9, "using", 7, 18), C(10, "by", 7, 26), C(11, "next", 8, 3),
            C(12, "case", 9, 5), C(13, "show", 10, 5), C(14, "sorry", 10, 18), C(15, "qed", 11, 3),
            C(16, "qed", 12)]}
        super().__init__({(2, "by blast"): _ans(), (8, "using a by simp"): hyp},
                         final={(8, "using a by simp"): _ans(rests=["y"])},
                         probes={2: dict(tir.ATOM, try0="by blast"),
                                 8: dict(tir.ATOM, try0="using a by simp"), 12: tir.ATOM},
                         hammer=_hammer({}), reload_report=self.patched)

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        late = len(self.loads) == 1 and not self.second_ok
        self.reload_report = dict(self.patched, timed_out=True) if late else self.patched
        return super().load_document(text, *a, **k)


def _candidate(second_ok: bool) -> Dict[str, Any]:
    """The refused candidate t2, its C3 fields as the server states them: refused, and (A2's
    contract, the server side) its ``rests_on`` holds the names the final check found (y)."""
    body = _run_job(_CandSess(second_ok), CONSIDER, CONSIDER_CMDS, try0_s=1).to_dict()
    t2 = body["results"][1]
    if "final_check_refused" not in t2:  # a server before C3: state it as the contract does
        t2["rests_on"] = sorted(set(t2["rests_on"]) - {"a"} | {"y"})
    set_row(t2, tried=True, cut_by=None, final_check_refused=True)
    return add_row_fields(body)


def test_c3_a_candidate_the_final_check_refused_gets_the_refused_advice():
    """Path 2: the candidate t2 that load 1 refused, load 2 timed out (``not_confirmed``): the
    refused line with its lemma, not the "own proofs ... call again" line."""
    body = _candidate(second_ok=False)
    t1, t2, _t3 = body["results"]
    advice = _advice(body)
    print("C3 path 2:", body["final_check"]["status"], "|", advice)
    assert t1["outcome"] == "proved" and body["final_check"]["status"] == "not_confirmed"
    assert t2["outcome"] == "rests_on_sorry" and t2["confirmed"] is False
    line = _refused_line(advice)
    assert str(t2["line"]) in line and "y" in line
    assert not [a for a in advice if OWN_PROOFS in a and str(t2["line"]) in a]


def test_c3_a_refused_candidate_under_dropped_names_what_the_check_found():
    """The same candidate when load 2 confirms the rest (``dropped``): the lemma advice names what
    the final check found (y), not the job's own proved label (a)."""
    body = _candidate(second_ok=True)
    t2 = body["results"][1]
    advice = _advice(body)
    print("C3 path 2, dropped:", t2["rests_on"], "|", advice)
    assert body["final_check"]["status"] == "dropped"
    line = _refused_line(advice)
    assert "rest on y," in line and " a," not in line


class _A3Sess(_CheckSess):
    """The third round's A3 fixture: t1 and t2 both proved clean in the first pass (t2's host
    goal rested on t1's sorry, ``prior``). The final check's load 1 re-reads t2 and finds it
    resting on x in patched_text; ``second`` decides load 2."""

    def __init__(self, second: str) -> None:
        super().__init__({(2, "by simp"): _ans(),
                          (3, "by simp"): _ans(proves=["a3"], prior=["an unnamed sorry"])},
                         final={(3, "by simp"): _ans(proves=["a3"], rests=["x"])},
                         probes={2: dict(tir.ATOM, try0="by simp"), 3: dict(tir.ATOM, try0="by simp")},
                         hammer=_hammer({}), reload_report=A3PATCHED)
        self.second = second

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        if len(self.loads) == 1 and self.second == "timeout":
            self.reload_report = dict(A3PATCHED, timed_out=True)
        return super().load_document(text, *a, **k)


@pytest.mark.parametrize("second", ["ok", "timeout"])
def test_c3_a_clean_row_the_final_reread_refused_keeps_its_lemma_advice(second):
    """Path 3: a clean row (no ``depends_on``) the final re-read refused (rests on x in
    patched_text). Load 2 ok (``dropped``) or timed out (``not_confirmed``): the same refused
    line with x, never the "own proofs" line."""
    body = _run_job(_A3Sess(second), A3TEXT, A3CMDS, try0_s=1).to_dict()
    t2 = body["results"][1]
    set_row(t2, tried=True, cut_by=None, final_check_refused=True)
    add_row_fields(body)
    advice = _advice(body)
    text = " ".join(advice)
    print(second, "C3 path 3:", body["final_check"]["status"], "|", advice)
    assert t2["outcome"] == "rests_on_sorry" and t2["depends_on"] == []
    assert body["final_check"]["status"] == ("dropped" if second == "ok" else "not_confirmed")
    assert "x" in _refused_line(advice) and OWN_PROOFS not in text


def test_c3_the_inference_is_gone():
    """A row shaped like one the old inference took for refused (a load ran, ``rests_on`` and
    ``depends_on`` both set) but that the server does not mark refused is unconfirmed, and one
    the server marks refused with none of those is refused."""
    final = {"status": "not_confirmed", "loads": 1, "cause": "load_failed", "reason": "timed out"}
    shaped = {"line": 5, "outcome": "rests_on_sorry", "confirmed": False, "rests_on": ["T.a"],
              "depends_on": [3], "tried": True, "cut_by": None, "final_check_refused": False}
    bare = dict(shaped, line=7, rests_on=[], depends_on=[], final_check_refused=True)
    assert not fill_advice.refused_by_check(shaped) and fill_advice.refused_by_check(bare)
    body = {"status": "done", "n": 2, "filled": 0, "results": [shaped, bare], "final_check": final,
            "stopped_by": None, "error": None, "patched_text": ""}
    advice = _advice(body)
    assert "[7]" in _refused_line(advice)
    assert [a for a in advice if a.startswith("The server's final check of patched_text did not "
                                              "confirm line(s) [5]")]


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
        await mgr.cancel_job(job.session_id, sess, final=True)
        while job.status not in ("done", "cancelled", "error"):
            await asyncio.sleep(0.02)
        return job.to_dict()

    body = add_row_fields(asyncio.run(go()))
    rows = body["results"]
    advice = _advice(body)
    print("C3 cancelled:", [(r["line"], r["outcome"], r["tried"]) for r in rows], "|", advice)
    assert body["status"] == "cancelled" and body["filled"] == 0
    assert rows[0]["outcome"] == "none" and rows[0]["tried"] is True
    never = [r["line"] for r in rows if r["tried"] is False]
    (line,) = [a for a in advice if a.startswith("The job was cancelled before")]
    assert _listed(line) == never and 1 not in never
    assert any("prove them by hand" in a and "[1]" in a for a in advice)


def test_c3_rows_the_budget_left_unconfirmed_are_not_called_untried():
    """MCP6-3 (b): the job's budget ran out before its final check; rows whose proofs were found
    and left unconfirmed are on the final check's budget line only, not on "max_total_s ran out
    before line(s) ... were tried" (the final check's cause text in their reason is no field)."""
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
        body = add_row_fields(asyncio.run(go()))
    advice = _advice(body)
    print("C3 budget rows:", [(r["line"], r["outcome"], r["tried"], r["cut_by"]) for r in
                              body["results"]], "|", advice)
    assert body["final_check"]["cause"] == "max_total_s"
    found = [r["line"] for r in body["results"] if r["outcome"] == "rests_on_sorry" and r["depends_on"]]
    assert found and all(r["tried"] for r in body["results"] if r["line"] in found)
    unconf = [a for a in advice if a.startswith("The server's final check of patched_text did not confirm")]
    assert unconf and all(str(ln) in unconf[0] for ln in found)
    budget = [a for a in advice if a.startswith("The job's max_total_s ran out before")]
    assert not [ln for b in budget for ln in _listed(b) if ln in found]


# ------------------------------------------------------------------ fields, never phrases


def _row(line: int, outcome: str, **kw: Any) -> Dict[str, Any]:
    row = {"index": line, "line": line, "outcome": outcome, "method": None, "reason": None,
           "rests_on": [], "depends_on": [], "confirmed": None,
           "tried": outcome not in ("skipped", "pending"), "cut_by": None,
           "final_check_refused": False}
    if outcome == "proved":
        row["method"] = "by simp"
    row.update(kw)
    return row


def _body(rows: List[Dict[str, Any]], status: str = "done", **kw: Any) -> Dict[str, Any]:
    body = {"status": status, "n": len(rows), "done": len(rows),
            "filled": sum(1 for r in rows if r["outcome"] == "proved"), "results": rows,
            "patched_text": "", "error": None, "stopped_by": None,
            "final_check": {"status": "not_needed", "loads": 0, "reason": None, "cause": None}}
    body.update(kw)
    return body


def test_c3_the_budget_reads_cut_by_never_the_reason():
    """A row whose reason names ``max_total_s`` but whose ``cut_by`` is null is tried and failed
    (by hand); a row cut by the budget whose reason does not name it is on the budget line; a
    tried row whose split leaf the budget cut is "part of the work"."""
    rows = [_row(2, "none", reason="the hammer found nothing in max_total_s"),
            _row(4, "skipped", reason="the step did not start", cut_by="max_total_s"),
            _row(6, "split", reason="split into 2 leaves, 1 proved; 1 not tried",
                 cut_by="max_total_s")]
    advice = _advice(_body(rows))
    print("C3 budget fields:", advice)
    (budget,) = [a for a in advice if a.startswith("The job's max_total_s ran out before")]
    assert "line(s) [4] were tried" in budget and "part of the work on line(s) [6]" in budget
    assert _listed(budget) == [4, 6]
    assert any("prove them by hand" in a and "[2]" in a for a in advice)


def test_c3_the_stop_reads_tried_never_the_prefix():
    """A job the server stopped: an untried row whose reason lacks the "not tried" prefix is on
    the stop's line (its ``cut_by``); a tried row whose reason starts with it is not."""
    rows = [_row(2, "skipped", reason="the session ended", cut_by="session_lost"),
            _row(4, "none", reason="not tried: a different text")]
    advice = _advice(_body(rows, status="error", stopped_by="session_lost",
                           error="the job's session was discarded"))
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
    """No ``tried``, ``cut_by``, ``final_check_refused``: no "were tried" claim, no "prove by
    hand", no "call isabelle_fill_sorries again", no "own proofs" claim; the rows are named."""
    rows = [_row(2, "none"), _row(4, "skipped", reason="max_total_s ran out before this step"),
            _row(6, "rests_on_sorry", confirmed=False, depends_on=[2],
                 reason="the final check of patched_text refused its proof")]
    older = _body(copy.deepcopy(rows), final_check={"status": "not_confirmed", "loads": 1,
                                                    "reason": "the load timed out",
                                                    "cause": "load_failed"})
    for r in older["results"]:
        for key in fill_advice.ROW_FIELDS:
            r.pop(key)
    advice = _advice(older)
    text = " ".join(advice)
    print("C3 older:", advice)
    assert "were tried" not in text and "prove by hand" not in text and "No sorry" not in text
    assert "call isabelle_fill_sorries again" not in text and OWN_PROOFS not in text
    assert any(a.startswith("Line(s) [2, 4] are not proved") for a in advice)
    assert any("did not confirm line(s) [6]" in a and "final_check_refused" in a for a in advice)


def test_c3_the_two_row_phrases_are_not_read():
    """By the source: the LSP's advice compares no row text with ``max_total_s`` or "not tried"."""
    import inspect  # pylint: disable=import-outside-toplevel
    src = inspect.getsource(fill_advice)
    assert 'startswith("not tried")' not in src
    assert '"max_total_s" in str(r.get("reason")' not in src
