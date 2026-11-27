"""The row model under design A (round 2 fixes6 A3; owner, 2026-11-24, "Adapte A"; CONTRACT §1, §3).

A row's verdict is its step's: the found proof is proved when Isabelle accepts it at its place and
its own closed theorem holds no oracle (the check's JSON, CONTRACT §1, parsed once in
``fill_checks.step_verdict``). No row waits on another row: a proof that uses another target of the
job reads ``rests_on_sorry`` (that target still has ``sorry`` in the job's document). The final load
of ``patched_text`` re-reads no row; it says whether Isabelle accepts each kept proof where it now
stands (``confirmed``), and drops one it rejects, with Isabelle's error. Removed from every row:
``depends_on``, ``may_rest_on``, ``lemma_rests_on``, ``final_check_refused``, the ``awaiting_check``
outcome and candidates.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from server.app.sorry_check import fill_checks
from server.app.fill.fill_ends import StoppedBy
from tests import test_isolation_round as tir

TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
#: the one list of the row fields the contract removed (§3, §4); the MCP test imports it (RMV8-6)
REMOVED_ROW_FIELDS = ("depends_on", "may_rest_on", "lemma_rests_on", "prior", "final_check_refused")
REMOVED = REMOVED_ROW_FIELDS + ("awaiting_check",)


def clean(**kw: Any) -> Dict[str, Any]:
    """The check's answer for a proof Isabelle accepts whose own theorem holds no oracle (§1)."""
    out: Dict[str, Any] = {"checked": True, "skip_proof": False, "oracles": [], "rests_on": [], "error": None}
    out.update(kw)
    return out


def sorried(*names: str) -> Dict[str, Any]:
    return clean(skip_proof=True, oracles=["skip_proof"], rests_on=list(names))


def cmd(i: int, kind: str, line: int, col: int = 1, status: str = "ok",
        error: Optional[str] = None) -> Dict[str, Any]:
    c = tir._cmd(i, kind, line, col)  # pylint: disable=protected-access
    c["status"] = status
    c["messages"] = [{"sev": "error", "text": error}] if error else []
    return c


class Sess(tir._FSess):  # pylint: disable=protected-access
    """The isolation round's fill fake with a check table keyed by (host, text) (CONTRACT §1) and a
    report per load, in order (the job starts on its commands: no POST load here); the last one
    stands for any later load."""
    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(self, checks: Dict[Any, Dict[str, Any]], reports: List[Dict[str, Any]], **kw: Any) -> None:
        super().__init__(**kw)
        self.table, self.reports, self.checks = checks, reports, []  # type: ignore[var-annotated]

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        self.checks.append((index, text, len(self.loads)))
        return self.table.get((index, text)) or {"checked": False, "error": f"no answer for {text!r}"}

    def load_document(self, text: str, *a: Any, **k: Any) -> Any:
        out = super().load_document(text, *a, **k)
        n = len(self.loads)
        self.texts = getattr(self, "texts", []) + [text]
        self.last_chunk_report = {"report": self.reports[min(n, len(self.reports)) - 1] if self.reports
                                  else {"success": True, "commands": []}}
        return out


def hammer(table: Dict[int, str]) -> Any:
    def run(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        method = table.get(index)
        return {"found": True, "subgoals": 1,
                "results": [f"Try this: {method} (2 ms)"] if method else ["No proof found"]}
    return run


def slow_b(s: Any, index: int, g: int, isar: bool) -> Any:
    """a (host 0) is proved by ``by simp`` at once; b's step (host 2) is slow and finds nothing: an
    end that lands while it runs ends the job before its own end."""
    if index == 2:
        time.sleep(0.4)
    return hammer({0: "by simp"})(s, index, g, isar)


def run_job(sess: Sess, text: str, cmds: List[Dict[str, Any]], **kw: Any) -> Any:
    async def go() -> Any:
        job = tir._start(tir._FMgr(), sess, text, cmds, **kw)  # pylint: disable=protected-access
        while job.status not in TERMINAL:
            await asyncio.sleep(0.02)
        return job
    return asyncio.run(go())


TWO = 'lemma a: "A" sorry\nlemma b: "B" sorry\n'
TWO_CMDS = [cmd(0, "lemma", 1), cmd(1, "sorry", 1, 14), cmd(2, "lemma", 2), cmd(3, "sorry", 2, 14)]


# --- the step verdict: one parse of the check's answer (CONTRACT §1) -------------------------------


def test_a_proof_isabelle_accepts_with_no_oracle_is_proved() -> None:
    v = fill_checks.step_verdict(clean())
    assert v.proved and v.outcome == "proved" and v.rests_on == []


def test_skip_proof_is_rests_on_sorry_and_names_the_sorried_theorems() -> None:
    v = fill_checks.step_verdict(sorried("bad", "Foo.lem"))
    assert not v.proved and v.outcome == "rests_on_sorry" and v.rests_on == ["Foo.lem", "bad"]
    assert "bad" in v.why and "Foo.lem" in v.why


def test_skip_proof_with_no_name_says_the_walk_cannot_name_it() -> None:
    v = fill_checks.step_verdict(sorried())
    assert v.outcome == "rests_on_sorry" and v.rests_on == []
    assert "a sorry that Isabelle's record cannot name" in v.why and "which still contains" not in v.why  # ROW8-4


def test_another_oracle_is_a_proof_that_names_it() -> None:
    """Owner D3 (seventh round): Isabelle accepts it; the verdict names the oracle."""
    v = fill_checks.step_verdict(clean(oracles=["Code_Evaluation.eval"]))
    assert v.proved and v.outcome == "proved" and v.oracles == ["Code_Evaluation.eval"]


def test_an_error_is_not_proved_and_keeps_isabelles_line() -> None:
    v = fill_checks.step_verdict({"checked": False, "skip_proof": False, "oracles": [], "rests_on": [],
                                  "error": "could not be read: Failed to finish proof"})
    assert not v.proved and v.outcome == "error" and "could not be read: Failed to finish proof" in v.why


def test_an_answer_without_the_q1_fields_is_no_proof() -> None:
    """Fail closed: an answer that does not say ``skip_proof`` (an older backend) is not a verdict."""
    for answer in ({"checked": True, "sorry": [], "proves": []}, None, "x", {"checked": True}):
        v = fill_checks.step_verdict(answer)
        assert not v.proved and v.outcome == "error"


# --- a job: rows never wait ------------------------------------------------------------------------


def test_a_proof_whose_own_theorem_rests_on_sorry_is_not_proved_and_names_it() -> None:
    sess = Sess({(2, "using a by auto"): sorried("a")}, [], hammer=hammer({2: "using a by auto"}))
    job = run_job(sess, TWO, TWO_CMDS)
    body = job.to_dict()
    b = body["results"][1]
    assert b["outcome"] == "rests_on_sorry" and b["method"] is None and b["rests_on"] == ["a"]
    assert "a" in b["reason"] and "using a" not in body["patched_text"] and body["filled"] == 0


def test_a_proof_using_another_target_of_the_job_reads_rests_on_sorry_and_never_waits() -> None:
    """a is proved by try0; b's proof uses a, which still has ``sorry`` in the job's document: b's
    own theorem holds skip_proof, so b is not proved. No row ever reads ``awaiting_check``."""
    seen: List[str] = []
    final = {"success": True, "commands": [cmd(0, "lemma", 1), cmd(1, "by", 1, 14), cmd(2, "lemma", 2),
                                           cmd(3, "sorry", 2, 14)]}
    sess = Sess({(0, "by simp"): clean(), (2, "using a by simp"): sorried("a")},
                [final],
                probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM}, hammer=hammer({2: "using a by simp"}))

    async def go() -> Any:
        job = tir._start(tir._FMgr(), sess, TWO, TWO_CMDS, try0_s=1)  # pylint: disable=protected-access
        while job.status not in TERMINAL:
            seen.extend(r["outcome"] for r in job.to_dict()["results"])
            await asyncio.sleep(0.01)
        return job

    job = asyncio.run(go())
    a, b = job.to_dict()["results"]
    assert "awaiting_check" not in seen
    assert (a["outcome"], a["confirmed"]) == ("proved", True)
    assert b["outcome"] == "rests_on_sorry" and b["rests_on"] == ["a"] and b["confirmed"] is None


def test_the_row_body_carries_no_removed_field() -> None:
    sess = Sess({(0, "by simp"): clean()}, [{"success": True, "commands": [
        cmd(0, "lemma", 1), cmd(1, "by", 1, 14), cmd(2, "lemma", 2), cmd(3, "sorry", 2, 14)]}],
                probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM}, hammer=hammer({}))
    job = run_job(sess, TWO, TWO_CMDS, try0_s=1)
    for row in job.to_dict()["results"]:
        assert not set(REMOVED) & set(row), row
        assert {"rests_on", "confirmed", "tried", "cut_by"} <= set(row)
    assert not any(hasattr(r, f) for r in job.results for f in
                   ("depends_on", "may_links", "lemma_rests_on", "candidate", "pending", "final_check_refused"))


def test_an_oracle_other_than_skip_proof_makes_a_proved_row_that_names_it() -> None:
    """Owner D3 (seventh round): a row whose proof rests on `eval` is proved, ``oracles`` named."""
    sess = Sess({(2, "by eval"): clean(oracles=["Code_Evaluation.eval"])}, [],
                hammer=hammer({2: "by eval"}))
    b = run_job(sess, TWO, TWO_CMDS).to_dict()["results"][1]
    assert b["outcome"] == "proved" and b["method"] == "by eval" and b["oracles"] == ["Code_Evaluation.eval"]


def test_a_reading_that_raised_is_an_error_row_that_says_so() -> None:
    sess = Sess({(2, "by simp"): {"checked": False, "skip_proof": False, "oracles": [], "rests_on": [],
                                  "error": "could not be read: Failed to finish proof"}},
                [], hammer=hammer({2: "by simp"}))
    b = run_job(sess, TWO, TWO_CMDS).to_dict()["results"][1]
    assert b["outcome"] == "error" and "could not be read: Failed to finish proof" in b["reason"]


# --- the final load: confirmed, never a re-read ----------------------------------------------------


def test_the_final_load_confirms_each_kept_proof_and_rereads_none() -> None:
    final = {"success": True, "commands": [cmd(0, "lemma", 1), cmd(1, "by", 1, 14), cmd(2, "lemma", 2),
                                           cmd(3, "by", 2, 14)]}
    sess = Sess({(0, "by simp"): clean(), (2, "by simp"): clean()}, [final],
                hammer=hammer({0: "by simp", 2: "by simp"}))
    job = run_job(sess, TWO, TWO_CMDS)
    body = job.to_dict()
    assert [(r["outcome"], r["confirmed"]) for r in body["results"]] == [("proved", True), ("proved", True)]
    assert body["final_check"]["status"] == "confirmed" and body["final_check"]["loads"] == 1
    assert [n for _i, _t, n in sess.checks] == [0, 0]  # each in its step, none after a load


def test_a_proof_the_final_load_rejects_is_dropped_with_isabelles_error() -> None:
    """The final load marks b's ``by simp`` failed: b leaves patched_text (``confirmed: false``,
    Isabelle's error in its reason), and the text it leaves is loaded once more."""
    bad = {"success": False, "commands": [cmd(0, "lemma", 1), cmd(1, "by", 1, 14), cmd(2, "lemma", 2),
                                          cmd(3, "by", 2, 14, "failed", "Failed to finish proof")]}
    again = {"success": True, "commands": [cmd(0, "lemma", 1), cmd(1, "by", 1, 14), cmd(2, "lemma", 2),
                                           cmd(3, "sorry", 2, 14)]}
    sess = Sess({(0, "by simp"): clean(), (2, "by simp"): clean()},
                [bad, again], hammer=hammer({0: "by simp", 2: "by simp"}))
    job = run_job(sess, TWO, TWO_CMDS)
    body = job.to_dict()
    a, b = body["results"]
    assert (a["outcome"], a["confirmed"]) == ("proved", True)
    assert b["outcome"] == "error" and b["method"] is None and b["confirmed"] is False
    assert "Failed to finish proof" in b["reason"]
    assert body["patched_text"] == 'lemma a: "A" by simp\nlemma b: "B" sorry\n' == sess.texts[-1]
    assert body["final_check"]["status"] == "dropped" and body["final_check"]["loads"] == 2


def test_a_command_before_the_proof_on_its_line_is_not_the_proofs() -> None:
    """``lemma b: "B" sorry`` -> ``lemma b: "B" by simp``: a failed ``lemma`` command at column 1
    is not b's proof (it starts before column 14)."""
    final = {"success": False, "commands": [cmd(0, "lemma", 1), cmd(1, "by", 1, 14),
                                            cmd(2, "lemma", 2, 1, "failed", "Bad statement"), cmd(3, "by", 2, 14)]}
    sess = Sess({(0, "by simp"): clean(), (2, "by simp"): clean()}, [final],
                hammer=hammer({0: "by simp", 2: "by simp"}))
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    assert [(r["outcome"], r["confirmed"]) for r in body["results"]] == [("proved", True), ("proved", True)]


def test_an_end_with_no_final_load_leaves_confirmed_null() -> None:
    """A release ends the job with no load: the row keeps its step's verdict, ``confirmed: null``."""
    sess = Sess({(0, "by simp"): clean()}, [], hammer=slow_b)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, TWO, TWO_CMDS)  # pylint: disable=protected-access
        while not job.results[0].per_subgoal:
            await asyncio.sleep(0.01)
        await mgr.fill.cancel_job(sess.session_id, sess, stopped_by=StoppedBy.RELEASE)
        return job

    body = asyncio.run(go()).to_dict()
    a = body["results"][0]
    assert (a["outcome"], a["confirmed"]) == ("proved", None)
    assert body["final_check"]["status"] == "not_run" and body["final_check"]["cause"] == "release"


# --- a split leaf the final load rejects -----------------------------------------------------------

SPLIT = 'lemma s: "C & D" sorry\n'
SPLIT_CMDS = [cmd(0, "lemma", 1), cmd(1, "sorry", 1, 18)]
PASS2 = {"success": True, "commands": [cmd(0, "lemma", 1), cmd(1, "apply", 1, 18), cmd(2, "subgoal", 2),
                                       cmd(3, "sorry", 2, 9), cmd(4, "subgoal", 3), cmd(5, "sorry", 3, 9),
                                       cmd(6, "done", 4)]}


def test_a_leaf_the_final_load_rejects_is_dropped_and_its_split_closed_again() -> None:
    final = {"success": False, "commands": [
        cmd(0, "lemma", 1), cmd(1, "apply", 1, 18), cmd(2, "subgoal", 2), cmd(3, "by", 2, 9),
        cmd(4, "subgoal", 3), cmd(5, "by", 3, 9, "failed", "Failed to apply proof method"), cmd(6, "done", 4)]}
    again = {"success": True, "commands": [
        cmd(0, "lemma", 1), cmd(1, "apply", 1, 18), cmd(2, "subgoal", 2), cmd(3, "by", 2, 9),
        cmd(4, "subgoal", 3), cmd(5, "sorry", 3, 9), cmd(6, "done", 4)]}

    def ham(s: Any, i: int, _g: int, _isar: bool) -> Any:
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]} if s.pass2 else NONE

    sess = Sess({(2, "by simp"): clean(), (4, "by simp"): clean()},
                [PASS2, final, again],
                probes={0: tir.CONJ, ("p2", 2): tir.ATOM, ("p2", 4): tir.ATOM}, hammer=ham)
    job = run_job(sess, SPLIT, SPLIT_CMDS, split=True)
    body = job.to_dict()
    s = body["results"][0]
    first, second = s["leaves"]
    assert (first["outcome"], first["confirmed"]) == ("proved", True)
    assert second["outcome"] == "error" and second["confirmed"] is False
    assert "Failed to apply proof method" in second["reason"]
    assert s["outcome"] == "split" and "subgoal by simp\nsubgoal sorry\ndone" in body["patched_text"]
    assert body["final_check"]["status"] == "dropped"
