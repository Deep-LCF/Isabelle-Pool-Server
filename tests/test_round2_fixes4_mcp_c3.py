"""C3 of the fourth fix round (``BUILDER_BRIEF_ROUND2_FIXES4.md`` Part C; re-audit MCP5-3, a
regression of the third round's C4): a row the final check refused gets the right advice.

``final_check.status: not_confirmed`` covers two kinds of rows that read ``rests_on_sorry`` with
``confirmed: false``:

- rows the check could not confirm: their proofs rest on this job's own proofs (``depends_on``
  names them; ``rests_on`` stays empty, as ``fill_checks.mark_proved`` left it), or a candidate
  that waited for the check (``rests_on`` names the job's own targets it used, no
  ``depends_on``): "write patched_text and call again" is right for them;
- rows a check of patched_text REFUSED (``fill_final.drop``): their ``rests_on`` names a lemma
  that still contains sorry in patched_text, and ``depends_on`` keeps the job's proofs they also
  used. A new job on the written file refuses them again: they need those lemmas proved first.

The third round's C4 gave every such row the first advice and no lemma advice. Now a row whose
``rests_on`` names lemmas besides its ``depends_on`` keeps the lemma advice, worded for the
final check; the "rest on this job's own proofs" line lists only the others.

The reviewer's scratch test ``r5audit_MCP/tests/test_r5_lsp_advice.py::
test_r5_c4_rows_the_second_check_refused_get_the_job_s_own_proofs_line``, inverted (the server's
own job on fakes). Fakes only: no server."""
from __future__ import annotations

import copy
from typing import Any, Dict, List

import pytest

pytest.importorskip("mcp")
pytestmark = pytest.mark.usefixtures("c3_row_fields")  # the server's C3 row fields (tests/fixes5_row_fields.py)

from mcp_servers.lsp import fill_tools  # noqa: E402  (after the mcp check)
from tests import test_isolation_round as tir  # noqa: E402
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job  # noqa: E402
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _ans  # noqa: E402

OWN_PROOFS = "rest on this job's own proofs"
CALL_AGAIN = "call isabelle_fill_sorries again: the proofs they rested on are then in the file"


class _TwoLoads(_CheckSess):
    """a (try0, clean); b and c each from a. The final check's answers by load: ``plan`` maps
    (text, load number) to a check answer; a load listed in ``time_out`` times out."""

    def __init__(self, plan: Dict[Any, Any], time_out: List[int] = ()) -> None:  # type: ignore[assignment]
        super().__init__({(0, "by simp"): _ans(proves=["a"]),
                          (2, "using a by simp"): _ans(proves=["b"], rests=["a"]),
                          (4, "using a by auto"): _ans(proves=["c"], rests=["a"])},
                         probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
                         hammer=_hammer({2: "using a by simp", 4: "using a by auto"}),
                         reload_report=THREE_PATCHED)
        self.plan, self.time_out = plan, list(time_out)

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        n = len(self.loads) + 1
        self.reload_report = dict(THREE_PATCHED, timed_out=True) if n in self.time_out else THREE_PATCHED
        return super().load_document(text, *a, **k)

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        if not self.pass2:
            return super().fill_check_at_command(index, text, check_s)
        return self.plan.get((text, len(self.loads)), _ans())


def _job(plan: Dict[Any, Any], time_out: List[int] = ()) -> Dict[str, Any]:  # type: ignore[assignment]
    sess = _TwoLoads(plan, time_out)
    return _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()


def _shape(body: Dict[str, Any]) -> List[str]:
    return fill_tools.shape(body, continuing=False)["advice"]


def test_c3_rows_the_second_check_refused_keep_their_lemma_advice():
    """Reviewer's test, inverted: the first load refuses b (it rests on x), the second refuses c
    (it rests on y): both get the lemma advice naming x and y in patched_text, and no "rest on
    this job's own proofs ... call again" line."""
    body = _job({("using a by simp", 1): _ans(rests=["x"]), ("using a by auto", 2): _ans(rests=["y"])})
    advice = _shape(body)
    text = " ".join(advice)
    _a, b, c = body["results"]
    print("C3 second check:", body["final_check"], "|", advice)
    assert body["final_check"]["status"] == "not_confirmed" and body["final_check"]["loads"] == 2
    assert b["outcome"] == c["outcome"] == "rests_on_sorry" and not b["confirmed"] and not c["confirmed"]
    assert "x" in b["rests_on"] and "y" in c["rests_on"] and b["depends_on"] and c["depends_on"]
    refused = [a for a in advice if "refused" in a and "still contain(s) sorry" in a]
    assert len(refused) == 1 and "[2, 3]" in refused[0] and "x, y" in refused[0]
    assert "patched_text" in refused[0]
    assert OWN_PROOFS not in text and CALL_AGAIN not in text
    assert not [a for a in advice if "prove by hand" in a]


def test_c3_a_refused_row_and_an_unconfirmed_row_get_each_their_advice():
    """The first load refuses b (x); the second load, which would check c again, times out: c
    rests only on the job's proof of a and was not confirmed (call again); b keeps its lemma
    advice."""
    body = _job({("using a by simp", 1): _ans(rests=["x"])}, time_out=[2])
    advice = _shape(body)
    _a, b, c = body["results"]
    print("C3 mixed:", body["final_check"], "|", [(r["outcome"], r["rests_on"], r["depends_on"])
                                                  for r in body["results"]], "|", advice)
    assert body["final_check"]["status"] == "not_confirmed" and "timed out" in body["final_check"]["reason"]
    assert c["rests_on"] == [] and c["depends_on"] and "x" in b["rests_on"]
    own = [a for a in advice if OWN_PROOFS in a]
    refused = [a for a in advice if "refused" in a and "still contain(s) sorry" in a]
    assert len(own) == 1 and "[3]" in own[0] and "[2" not in own[0]
    assert len(refused) == 1 and "[2]" in refused[0] and "x" in refused[0]


def test_c3_a_candidate_the_check_did_not_confirm_gets_no_lemma_advice():
    """A candidate (a proof that rests on the job's own targets, held for the final check;
    ``fill_final.settle`` adds their labels to ``rests_on`` and keeps no ``depends_on``): the
    final check did not run, so the lemmas it names are the job's own: no "prove those first"
    (MCP4-5), the "rest on this job's own proofs" line."""
    body = _job({})
    body["results"].append({**copy.deepcopy(body["results"][2]), "index": 6, "line": 4,
                            "outcome": "rests_on_sorry", "method": None, "confirmed": False,
                            "rests_on": ["a"], "depends_on": [],
                            "reason": "sledgehammer found a proof (using a by blast) that rests on "
                                      "a, which still contains sorry; the job's final check did "
                                      "not run (max_total_s); it is not used"})
    body["final_check"] = {**body["final_check"], "status": "not_run", "loads": 0,
                           "reason": "max_total_s (60 s) ran out before its load"}
    advice = _shape(body)
    print("C3 candidate:", advice)
    assert not [a for a in advice if "still contain(s) sorry" in a]
    assert any(OWN_PROOFS in a and "4" in a for a in advice)


def test_c3_a_candidate_a_failed_load_did_not_confirm_gets_no_lemma_advice():
    """The same candidate after a check that loaded (``loads`` 1) and then failed: it was never
    refused (no ``depends_on``: ``fill_final.settle``), so it stays on the "rest on this job's own
    proofs" line, while the refused row b keeps its lemma advice (kills a refused-row rule that
    ignores ``depends_on``)."""
    body = _job({("using a by simp", 1): _ans(rests=["x"])}, time_out=[2])
    body["results"].append({**copy.deepcopy(body["results"][2]), "index": 6, "line": 4,
                            "outcome": "rests_on_sorry", "method": None, "confirmed": False,
                            "rests_on": ["a"], "depends_on": [],
                            "reason": "sledgehammer found a proof (using a by blast) that rests on "
                                      "a, which still contains sorry; the final check could not "
                                      "confirm it (the load timed out); it is not used"})
    advice = _shape(body)
    print("C3 candidate after a load:", advice)
    own = [a for a in advice if OWN_PROOFS in a]
    refused = [a for a in advice if "refused" in a and "still contain(s) sorry" in a]
    assert len(own) == 1 and "[3, 4]" in own[0]
    assert len(refused) == 1 and "[2]" in refused[0] and " a," not in refused[0]


def test_c3_a_memory_stop_whose_rows_were_all_refused_still_says_unknown():
    """Every unproved row was refused (lemma advice, no final-check line) and a memory error
    stopped the job: the memory line still says that whether a new job helps is unknown."""
    body = _job({("using a by simp", 1): _ans(rests=["x"]), ("using a by auto", 2): _ans(rests=["y"])})
    body["stopped_by"], body["final_check"]["cause"] = "memory_error", "memory_error"
    advice = _shape(body)
    assert fill_tools.MEMORY_STOP_LINE in advice and OWN_PROOFS not in " ".join(advice)
    body["stopped_by"], body["final_check"]["cause"] = None, "second_check"
    assert fill_tools.MEMORY_STOP_LINE not in _shape(body)


def test_c3_a_cancelled_job_does_not_call_a_refused_row_untried():
    """A DELETE ran the final check, which refused b; nothing was filled: the "cancelled before
    line(s) ... were tried" list names only the row never tried, not b (tried, refused) or c
    (tried, not confirmed)."""
    body = _job({("using a by simp", 1): _ans(rests=["x"])}, time_out=[2])
    body["results"][0].update(outcome="skipped", method=None, confirmed=None,
                              reason="not tried: the job was cancelled",
                              tried=False, cut_by="cancel")  # its C3 fields (fifth round)
    body.update(status="cancelled", filled=0)
    advice = _shape(body)
    print("C3 cancelled:", advice)
    (line,) = [a for a in advice if a.startswith("The job was cancelled before")]
    assert "[1]" in line
