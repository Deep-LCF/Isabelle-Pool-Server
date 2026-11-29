"""The lemma verdicts (round 2 fixes6 A2; owner, 2026-11-24, "Adapte A", decision 3; CONTRACT §2).

The final load of ``patched_text`` reads Isabelle's own record of every fact the text stored (the
oracles of each fact, the sorried theorems the walk names, a failed proof's error;
``fill_lemmas.lemma_records``, the one backend call), and the report's commands say, by Isabelle's
keyword kinds, which commands are theory-level goal statements and how far each one's text runs.
One verdict per statement: ``proved`` (no oracle in its record and no ``sorry`` left in its text),
``rests_on_sorry`` (``skip_proof`` in its record, or a ``sorry`` left in its text, even when the
record is clean: an Isabelle build rejects it), ``cannot_be_read`` (a failed proof, Isabelle's
error; or no record to read). ``lemmas`` is on the job body, in the 404 record, and null when no
final load ran (``final_check.cause`` says why).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace  # noqa: E402
from typing import Any, Dict, List, Optional

from server.app.fill import fill_final  # noqa: E402
from server.app.fill.fill_ends import StoppedBy
from server.app.sorry_check import fill_lemmas
from server.app.sorry_check.fill_lemmas import Fact, Records  # noqa: E402

from tests.fill import test_fill_isolation as tir  # noqa: E402
from tests.fill.test_fill_row_model import NONE, Sess, clean, hammer, run_job, slow_b, sorried


GOAL = "thy_goal_stmt"


def cmd(
    i: int,
    kind: str,
    line: int,
    kw: str,
    col: int = 1,
    status: str = "ok",
    error: Optional[str] = None,
) -> Dict[str, Any]:
    c = tir._cmd(i, kind, line, col)  # pylint: disable=protected-access
    c.update(
        status=status, keyword_kind=kw, messages=[{"sev": "error", "text": error}] if error else []
    )
    return c


# lemma a: "A" by simp            (1)
# lemma b: "B"                   (2)
# proof -                        (3)
#   have h: "H" sorry            (4)
#   show ?thesis by simp         (5)
# qed                            (6)
# definition f where "f = 0"     (7)
# lemma "C" by simp              (8)  an unnamed lemma
# lemma d: "D" by (rule x)       (9)  a failed proof
REPORT = [
    cmd(0, "lemma", 1, GOAL),
    cmd(1, "by", 1, "qed", 14),
    cmd(2, "lemma", 2, GOAL),
    cmd(3, "proof", 3, "prf_block"),
    cmd(4, "have", 4, "prf_goal", 3),
    cmd(5, "sorry", 4, "qed", 15),
    cmd(6, "show", 5, "prf_asm_goal", 3),
    cmd(7, "by", 5, "qed", 16),
    cmd(8, "qed", 6, "qed_block"),
    cmd(9, "definition", 7, "thy_defn"),
    cmd(10, "lemma", 8, GOAL),
    cmd(11, "by", 8, "qed", 11),
    cmd(12, "lemma", 9, GOAL),
    cmd(13, "by", 9, "qed", 14, "failed", "Failed to apply initial proof method"),
]


#: each goal statement's names as Isabelle's grammar reads them (Scala's `statements`), by report index
NAMES = {0: ["a"], 2: ["b"], 10: [], 12: ["d"]}


def facts(*rows: Fact, complete: bool = True) -> Records:
    return Records(list(rows), complete, None, NAMES)


def by_name(lemmas: Optional[List[Dict[str, Any]]]) -> Dict[Any, Dict[str, Any]]:
    assert lemmas is not None
    return {lem["name"] if lem["name"] is not None else lem["line"]: lem for lem in lemmas}


def test_one_verdict_per_goal_statement_by_isabelles_keyword_kinds() -> None:
    recs = facts(
        Fact("a", 0, [], [], None),
        Fact("b", 2, [], [], None),
        Fact("f_def", 9, [], [], None),
        Fact("d", 12, [], [], "Failed to apply initial proof method"),
    )
    lemmas = fill_lemmas.verdicts(REPORT, recs)
    assert [(lem["name"], lem["line"]) for lem in lemmas or []] == [
        ("a", 1),
        ("b", 2),
        (None, 8),
        ("d", 9),
    ]
    got = by_name(lemmas)
    assert got["a"] == {
        "name": "a",
        "line": 1,
        "verdict": "proved",
        "cause": None,
        "rests_on": [],
        "sorry_lines": [],
        "oracles": [],
        "error": None,
    }
    # an unused `have … sorry`: Isabelle's record is clean, the text still holds sorry (decision 3)
    assert (got["b"]["verdict"], got["b"]["sorry_lines"]) == ("rests_on_sorry", [4])
    assert (
        got["d"]["verdict"] == "cannot_be_read"
        and "Failed to apply initial proof method" in got["d"]["error"]
    )
    assert got["d"]["cause"] == "failed_proof"
    assert (
        got[8]["verdict"] == "cannot_be_read" and "no fact" in got[8]["error"]
    )  # unnamed: no record
    assert got[8]["cause"] == "unnamed"  # owner D4 (seventh round)


def test_a_lemma_whose_record_holds_skip_proof_rests_on_sorry_and_names_what_the_walk_names() -> (
    None
):
    recs = facts(Fact("a", 0, ["skip_proof"], ["s"], None), Fact("b", 2, [], [], None))
    got = by_name(fill_lemmas.verdicts(REPORT, recs))
    assert (got["a"]["verdict"], got["a"]["rests_on"], got["a"]["sorry_lines"]) == (
        "rests_on_sorry",
        ["s"],
        [],
    )


def test_a_lemma_resting_on_another_oracle_is_proved_and_names_it() -> None:
    """Owner D3 (seventh round): Isabelle accepts a proof by `eval`, so the lemma is proved and
    ``oracles`` names the oracle (it was ``cannot_be_read`` before)."""
    recs = facts(Fact("a", 0, ["Code_Evaluation.eval"], [], None))
    got = by_name(fill_lemmas.verdicts(REPORT, recs))
    assert got["a"]["verdict"] == "proved" and got["a"]["oracles"] == ["Code_Evaluation.eval"]


def test_a_record_that_could_not_be_read_proves_nothing_but_a_sorry_in_the_text_still_counts() -> (
    None
):
    got = by_name(
        fill_lemmas.verdicts(REPORT, Records([], False, "the query timed out"))
    )  # by line: no names
    assert got[1]["verdict"] == "cannot_be_read" and "the query timed out" in got[1]["error"]
    assert got[2]["verdict"] == "rests_on_sorry" and got[2]["sorry_lines"] == [4]


def test_a_report_without_keyword_kinds_gives_no_lemmas() -> None:
    plain = [dict(c) for c in REPORT]
    for c in plain:
        c.pop("keyword_kind")
    assert fill_lemmas.verdicts(plain, facts()) is None


class _Recorded:
    """A session whose backend answers ``fact_records`` as the Scala query does (CONTRACT §2;
    the SORRY helper's CONTRACT_NOTES sample)."""

    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(self, answer: Any) -> None:
        self.answer, self.budgets = answer, []

    def fact_records(self, budget_s: float) -> Any:
        self.budgets.append(budget_s)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_join_the_records_come_from_isabelles_fact_records_placed_by_index() -> None:
    """The join of design A's two halves: ``lemma_records`` reads ``fact_records`` (every stored
    fact, clean ones too, each with the report index of the command that bound it) and keeps its
    ``complete`` flag; a failed read or a reply that says not ok proves nothing."""
    sess = _Recorded(
        {
            "ok": True,
            "complete": True,
            "facts": [
                {
                    "fact": "Scratch.hc",
                    "name": "hc",
                    "index": 9,
                    "oracles": ["skip_proof"],
                    "rests_on": ["ha"],
                    "error": None,
                },
                {
                    "fact": "Scratch.ok",
                    "name": "ok",
                    "index": 11,
                    "oracles": [],
                    "rests_on": [],
                    "error": None,
                },
            ],
            "statements": [
                {"index": 9, "line": 10, "kind": "thy_goal_stmt", "names": ["hc"]},
                {"index": 11, "line": 12, "kind": "thy_goal_stmt", "names": ["ok"]},
            ],
        }
    )
    recs = fill_lemmas.lemma_records(sess)
    assert recs == Records(
        [Fact("hc", 9, ["skip_proof"], ["ha"], None), Fact("ok", 11, [], [], None)],
        True,
        None,
        {9: ["hc"], 11: ["ok"]},
    )
    assert sess.budgets and sess.budgets[0] > 0
    assert fill_lemmas.lemma_records(_Recorded({"ok": False, "error": "timeout"})) == Records(
        [], False, "timeout"
    )
    assert fill_lemmas.lemma_records(_Recorded(RuntimeError("the query timed out"))) == Records(
        [], False, "the query timed out"
    )


# --- the job's body ---------------------------------------------------------------------------------

TWO = 'lemma a: "A" sorry\nlemma b: "B" sorry\n'


TWO_CMDS = [
    cmd(0, "lemma", 1, GOAL),
    cmd(1, "sorry", 1, "qed", 14),
    cmd(2, "lemma", 2, GOAL),
    cmd(3, "sorry", 2, "qed", 14),
]


FINAL = {
    "success": True,
    "commands": [
        cmd(0, "lemma", 1, GOAL),
        cmd(1, "by", 1, "qed", 14),
        cmd(2, "lemma", 2, GOAL),
        cmd(3, "sorry", 2, "qed", 14),
    ],
}


def _records(monkeypatch: Any, recs: Records) -> List[Any]:
    read: List[Any] = []

    def lemma_records(session: Any) -> Records:
        read.append(session)
        return recs

    monkeypatch.setattr(fill_lemmas, "lemma_records", lemma_records)
    return read


def test_the_job_body_carries_one_verdict_per_lemma_after_the_final_load(monkeypatch: Any) -> None:
    read = _records(
        monkeypatch, facts(Fact("a", 0, [], [], None), Fact("b", 2, ["skip_proof"], ["b"], None))
    )
    sess = Sess({(0, "by simp"): clean()}, [FINAL], hammer=hammer({0: "by simp"}))
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    assert read == [sess] and body["final_check"]["status"] == "confirmed"
    got = by_name(body["lemmas"])
    assert got["a"]["verdict"] == "proved"
    assert (got["b"]["verdict"], got["b"]["sorry_lines"]) == ("rests_on_sorry", [2])


def test_no_final_load_no_lemmas(monkeypatch: Any) -> None:
    read = _records(monkeypatch, facts())
    sess = Sess({(0, "by simp"): clean()}, [FINAL], hammer=slow_b)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, TWO, TWO_CMDS)  # pylint: disable=protected-access
        while not job.results[0].per_subgoal:
            await asyncio.sleep(0.01)
        await mgr.fill.cancel_job(sess.session_id, sess, stopped_by=StoppedBy.RELEASE)
        return job

    body = asyncio.run(go()).to_dict()
    assert body["lemmas"] is None and read == []
    assert (body["final_check"]["status"], body["final_check"]["cause"]) == ("not_run", "release")


def test_a_load_that_rejected_a_proof_reads_the_record_of_the_second_load(monkeypatch: Any) -> None:
    """The lemma verdicts describe the patched_text the caller gets: the load that rejected b's
    proof reads no record; the second load (b back to sorry) does."""
    read = _records(
        monkeypatch, facts(Fact("a", 0, [], [], None), Fact("b", 2, ["skip_proof"], [], None))
    )
    bad = {
        "success": False,
        "commands": [
            cmd(0, "lemma", 1, GOAL),
            cmd(1, "by", 1, "qed", 14),
            cmd(2, "lemma", 2, GOAL),
            cmd(3, "by", 2, "qed", 14, "failed", "Failed"),
        ],
    }
    sess = Sess(
        {(0, "by simp"): clean(), (2, "by simp"): clean()},
        [bad, FINAL],
        hammer=hammer({0: "by simp", 2: "by simp"}),
    )
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    assert len(read) == 1 and body["final_check"]["status"] == "dropped"
    got = by_name(body["lemmas"])
    assert got["a"]["verdict"] == "proved" and got["b"]["sorry_lines"] == [2]


def test_a_second_load_that_still_rejects_gives_no_lemmas(monkeypatch: Any) -> None:
    _records(monkeypatch, facts())
    bad = {
        "success": False,
        "commands": [
            cmd(0, "lemma", 1, GOAL),
            cmd(1, "by", 1, "qed", 14, "failed", "F"),
            cmd(2, "lemma", 2, GOAL),
            cmd(3, "by", 2, "qed", 14, "failed", "F"),
        ],
    }
    bad2 = {
        "success": False,
        "commands": [
            cmd(0, "lemma", 1, GOAL),
            cmd(1, "by", 1, "qed", 14, "failed", "F"),
            cmd(2, "lemma", 2, GOAL),
            cmd(3, "sorry", 2, "qed", 14),
        ],
    }
    sess = Sess(
        {(0, "by simp"): clean(), (2, "by simp"): clean()},
        [_only_b(bad), bad2],
        hammer=hammer({0: "by simp", 2: "by simp"}),
    )
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    assert body["final_check"]["cause"] == "second_check" and body["lemmas"] is None


def _only_b(report: Dict[str, Any]) -> Dict[str, Any]:
    """``report`` with a's command ok: the first load rejects only b."""
    out = [dict(c) for c in report["commands"]]
    out[1].update(status="ok", messages=[])
    return dict(report, commands=out)


def test_the_404_record_of_a_running_job_says_no_lemma_was_checked() -> None:
    from server.app.fill import fill_rows  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel

    job = fs.FillJob(
        session_id="s",
        text=TWO,
        timeout_s=5,
        max_total_s=60.0,
        provers="",
        targets=fs.extract_targets(TWO_CMDS),
    )
    job.status = "running"
    record = fill_rows.ended_record(job.to_dict(), "the job stopped: its prover died")
    assert "lemmas" in record and record["lemmas"] is None


def test_a_prover_that_dies_of_memory_while_the_record_is_read_is_a_memory_error(
    monkeypatch: Any,
) -> None:
    """The record is read in the load's own operation, under the memory hooks with the load's watch
    (FILLEND6-4's rule, now for the record read): a prover that runs out of store and dies there is a
    memory error, read from the load's start."""
    import time  # pylint: disable=import-outside-toplevel
    from server.app.memory import memory_hooks  # pylint: disable=import-outside-toplevel
    from tests.fill.test_fill_end_record import _GoneMgr, _register, _until  # pylint: disable=import-outside-toplevel

    store = "Run out of store - interrupting threads"
    lines: List[Any] = []
    sess = Sess({(0, "by simp"): clean()}, [FINAL], hammer=hammer({0: "by simp"}))
    sess.dying, sess.since = False, []

    def store_lines_since(since: float) -> List[str]:
        sess.since.append(since)
        return [t for at, t in lines if at >= since]

    def dies(_session: Any) -> Records:
        lines.append((time.time(), store))
        sess.dying = True
        raise RuntimeError("Isabelle session terminated")

    sess.prover.store_lines_since = store_lines_since  # type: ignore[method-assign]
    monkeypatch.setattr(fill_lemmas, "lemma_records", dies)
    real = memory_hooks.check_prover_dead
    monkeypatch.setattr(
        memory_hooks, "check_prover_dead", lambda s: bool(getattr(s, "dying", False)) or real(s)
    )
    monkeypatch.setattr(memory_hooks, "prover_dead", lambda s: bool(getattr(s, "dying", False)))

    class _CritGone(_GoneMgr):
        def memory_facts(self, snap: Any = None) -> Dict[str, Any]:
            return {"state": "critical", "retry_after_s": 5}

    async def go() -> Any:
        mgr = _CritGone()
        _register(mgr, sess)
        job = tir._start(mgr, sess, TWO, TWO_CMDS)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        await asyncio.sleep(0.1)
        return mgr, job

    mgr, _job = asyncio.run(go())
    rec = mgr.missing(sess.session_id, "L").extra()["fill_job"]
    assert lines and len(sess.loads) == 1
    assert rec["final_check"]["cause"] == "memory_error" and rec["lemmas"] is None
    assert getattr(mgr, "memory_suspension", None) is None  # the load's own error (①)


def test_none_proved_the_hammer_is_still_asked() -> None:
    """A control on the fakes: a job where nothing is proved runs no final load (``not_needed``)
    and gives no lemma verdicts."""
    sess = Sess({}, [FINAL], hammer=lambda *_a: NONE)
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    assert (
        body["final_check"]["status"] == "not_needed"
        and body["lemmas"] is None
        and sess.loads == []
    )


def test_join_the_job_body_reads_the_real_record_call() -> None:
    """End to end, with no stand-in: the final load's report carries keyword kinds, the session
    answers ``fact_records`` as the Scala query does, and the body holds one verdict per lemma."""

    class _Sess(Sess):  # type: ignore[misc,valid-type]
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

        def fact_records(self, budget_s: float) -> Any:
            return {
                "ok": True,
                "complete": True,
                "facts": [
                    {
                        "fact": "T.a",
                        "name": "a",
                        "index": 0,
                        "oracles": [],
                        "rests_on": [],
                        "error": None,
                    },
                    {
                        "fact": "T.b",
                        "name": "b",
                        "index": 2,
                        "oracles": ["skip_proof"],
                        "rests_on": ["b"],
                        "error": None,
                    },
                ],
            }

    sess = _Sess({(0, "by simp"): clean()}, [FINAL], hammer=hammer({0: "by simp"}))
    got = by_name(run_job(sess, TWO, TWO_CMDS).to_dict()["lemmas"])
    assert got["a"]["verdict"] == "proved"
    assert (got["b"]["verdict"], got["b"]["rests_on"], got["b"]["sorry_lines"]) == (
        "rests_on_sorry",
        ["b"],
        [2],
    )


# The seventh round (round 2): the replacement round's re-audit findings, fixed test first
# (`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
# build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`).

ROOT = Path(__file__).resolve().parents[2]


# ---- item 1, LEMMA8-2 / MCPREC8-6: Isabelle's skip-proof commands, not the word `sorry` alone ----

# lemma p: "(2::nat) + 2 = 4"   (1)
# proof -                        (2)
#   have u: "False" \<proof>     (3)   unused: the lemma's record is clean (harness LEMMA8 P1)
#   show ?thesis by simp         (4)
# qed                            (5)
PROOF_SYMBOL = [
    cmd(0, "lemma", 1, GOAL),
    cmd(1, "proof", 2, "prf_block"),
    cmd(2, "have", 3, "prf_goal", 3),
    cmd(3, "\\<proof>", 3, "qed", 19),
    cmd(4, "show", 4, "prf_asm_goal", 3),
    cmd(5, "by", 4, "qed", 16),
    cmd(6, "qed", 5, "qed_block"),
]


def test_an_unused_proof_symbol_leaves_its_lemma_resting_on_sorry() -> None:
    """`\\<proof>` is the same skip-proof command as `sorry` (Pure.thy); the report names it
    `\\<proof>` (live, 2026-11-24). An Isabelle build rejects it (method.ML:155-158), so the lemma is
    not proved although its record is clean."""
    got = by_name(
        fill_lemmas.verdicts(PROOF_SYMBOL, _recs(Fact("p", 0, [], [], None), names={0: ["p"]}))
    )
    assert got["p"]["verdict"] == fill_lemmas.RESTS
    assert got["p"]["sorry_lines"] == [3]


def test_a_lemma_resting_on_eval_is_proved_and_names_the_oracle() -> None:
    got = by_name(
        fill_lemmas.verdicts(
            PROOF_SYMBOL[:1] + [cmd(1, "by", 1, "qed", 14)],
            _recs(
                Fact("p", 0, ["Code_Evaluation.holds_by_evaluation"], [], None), names={0: ["p"]}
            ),
        )
    )
    assert got["p"]["verdict"] == fill_lemmas.PROVED
    assert got["p"]["oracles"] == ["Code_Evaluation.holds_by_evaluation"]
    assert got["p"]["error"] is None


def _ended_job() -> SimpleNamespace:
    return SimpleNamespace(
        final_check={
            "status": "confirmed",
            "loads": 1,
            "reason": None,
            "cause": None,
            "document_holds_patched_text": True,
            "note": "holds",
        },
        lemmas=[
            {
                "name": "a",
                "line": 1,
                "verdict": "proved",
                "rests_on": [],
                "sorry_lines": [],
                "oracles": [],
                "error": None,
            }
        ],
    )


def test_a_late_proof_nulls_the_lemmas_with_a_cause_the_lsp_words() -> None:
    pytest = __import__("pytest")
    pytest.importorskip("mcp")
    from mcp_servers.lsp import fill_advice  # pylint: disable=import-outside-toplevel

    job = _ended_job()
    fill_final.after_end(
        job,
        SimpleNamespace(outcome="proved", replacement="by simp", target=SimpleNamespace(line=2)),
    )
    fc = job.final_check
    assert job.lemmas is None and fc["document_holds_patched_text"] is False
    assert fc["cause"] == "late_proof" and "line 2" in fc["reason"]
    said = " ".join(
        fill_advice._lemma_advice(
            {"status": "done", "lemmas": None, "final_check": fc},  # pylint: disable=protected-access
            fc,
        )[0]
    )
    assert "no reason given" not in said and "line 2" in said


def _recs(*rows: Fact, names: Any, complete: bool = True) -> Records:
    """A record as ``lemma_records`` reads it: the facts, and each goal statement's names as
    Isabelle's statement grammar reads them (by the report index of the statement's command)."""
    return Records(list(rows), complete, None, names)


def _advice(lemmas: Any) -> str:
    pytest = __import__("pytest")
    pytest.importorskip("mcp")
    from mcp_servers.lsp import fill_advice  # pylint: disable=import-outside-toplevel

    body = {
        "status": "done",
        "lemmas": lemmas,
        "final_check": {"status": "confirmed", "cause": None},
    }
    return " ".join(fill_advice._lemma_advice(body, body["final_check"])[0])  # pylint: disable=protected-access


# lemma fa: "A & B"           (1)
#   apply (rule conjI)        (2)
#   apply simp                (3)
#   done                      (4)   fails: a goal is left; `done` never forks, so no fact is stored
# lemma ok: "C" by simp       (5)
DONE_FAILS = [
    cmd(0, "lemma", 1, GOAL),
    cmd(1, "apply", 2, "prf_script"),
    cmd(2, "apply", 3, "prf_script"),
    cmd(3, "done", 4, "qed_script", 3, "failed", 'Failed to finish proof\nAt command "done"'),
    cmd(4, "lemma", 5, GOAL),
    cmd(5, "by", 5, "qed", 18),
]


def test_a_named_lemma_whose_proof_failed_is_named_and_says_failed_proof() -> None:
    """LEMMA8-3: `fa` stores no fact (its `done` failed). Isabelle's grammar names it, and its
    report holds the failed command: `cannot_be_read`, cause `failed_proof`, Isabelle's error."""
    got = by_name(
        fill_lemmas.verdicts(
            DONE_FAILS, _recs(Fact("ok", 4, [], [], None), names={0: ["fa"], 4: ["ok"]})
        )
    )
    fa = got["fa"]
    assert (fa["line"], fa["verdict"], fa["cause"]) == (1, "cannot_be_read", "failed_proof")
    assert fa["error"] == "Failed to finish proof"
    assert (got["ok"]["verdict"], got["ok"]["cause"]) == ("proved", None)
    said = _advice(list(got.values()))
    assert "`fa` (line 1)" in said and "unnamed" not in said


def test_a_lemma_given_up_by_oops_says_failed_proof() -> None:
    """LEMMA8-3: `oops` (Isabelle's `qed_global` kind) forgets the proof: no fact, no error."""
    oops = [
        cmd(0, "lemma", 1, GOAL),
        cmd(1, "apply", 2, "prf_script"),
        cmd(2, "oops", 3, "qed_global"),
    ]
    (got,) = fill_lemmas.verdicts(oops, _recs(names={0: ["g"]})) or []
    assert (got["name"], got["verdict"], got["cause"]) == ("g", "cannot_be_read", "failed_proof")
    assert "oops" in got["error"]


def test_an_unnamed_lemma_says_unnamed_and_the_lsp_says_name_it() -> None:
    """LEMMA8-5 / MCPREC8-1: an unnamed lemma stores no fact; the LSP must not tell the agent a
    proof failed (it would loop), but to name it."""
    unnamed = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 20)]
    (got,) = fill_lemmas.verdicts(unnamed, _recs(names={0: []})) or []
    assert (got["name"], got["verdict"], got["cause"]) == (None, "cannot_be_read", "unnamed")
    said = _advice([got])
    assert "name it" in said.lower() and "Fix that proof" not in said and "failed" not in said


def test_a_record_that_could_not_be_read_says_read_failed() -> None:
    unnamed = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 20)]
    (got,) = fill_lemmas.verdicts(unnamed, Records([], False, "the query timed out", None)) or []
    assert (got["verdict"], got["cause"]) == ("cannot_be_read", "read_failed")
    assert "the query timed out" in got["error"]
    (cut,) = fill_lemmas.verdicts(unnamed, _recs(names={0: ["k"]}, complete=False)) or []
    assert (cut["name"], cut["cause"]) == ("k", "read_failed") and "incomplete" in cut["error"]
    said = _advice([got])
    assert "could not read" in said and "Fix that proof" not in said


def test_a_failed_proof_inside_a_stored_lemma_says_failed_proof() -> None:
    recs = _recs(Fact("d", 0, [], [], "Failed to apply initial proof method"), names={0: ["d"]})
    (got,) = (
        fill_lemmas.verdicts([cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 14)], recs) or []
    )
    assert (got["cause"], got["error"]) == ("failed_proof", "Failed to apply initial proof method")
    said = _advice([got])
    assert "Fix that proof" in said


def test_a_statement_is_called_by_the_names_isabelles_grammar_reads() -> None:
    """`lemma foo: shows a: … and b: …`: the names in Isabelle's order, not the facts' sorted."""
    report = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 40)]
    recs = _recs(
        Fact("a", 0, [], [], None),
        Fact("b", 0, [], [], None),
        Fact("foo", 0, [], [], None),
        names={0: ["foo", "a", "b"]},
    )
    (got,) = fill_lemmas.verdicts(report, recs) or []
    assert (got["name"], got["verdict"]) == ("foo, a, b", "proved")


def test_a_fact_with_no_binding_place_is_never_placed_by_matching_the_text() -> None:
    """RMV8-1: the stand-in that placed a fact on a statement by its name in the text is gone; a
    fact is placed only by the report index of the command that bound it (Isabelle's record)."""
    import inspect  # pylint: disable=import-outside-toplevel

    assert not hasattr(fill_lemmas, "_placed") and not hasattr(fill_lemmas, "_source")
    assert list(inspect.signature(fill_lemmas.verdicts).parameters) == ["commands", "records"]
    report = [cmd(0, "lemma", 1, GOAL), cmd(1, "by", 1, "qed", 14)]
    (got,) = (
        fill_lemmas.verdicts(
            report, _recs(Fact("a", None, ["skip_proof"], [], None), names={0: ["a"]})
        )
        or []
    )
    assert got["verdict"] == "cannot_be_read" and got["rests_on"] == []


def test_the_record_carries_each_statements_names() -> None:
    class _S:
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

        def fact_records(self, _budget: float) -> Any:
            return {
                "ok": True,
                "complete": True,
                "facts": [
                    {
                        "fact": "Scratch.a",
                        "name": "a",
                        "index": 0,
                        "oracles": [],
                        "rests_on": [],
                        "error": None,
                    }
                ],
                "statements": [
                    {"index": 0, "line": 1, "kind": GOAL, "names": ["a"]},
                    {"index": 2, "line": 2, "kind": GOAL, "names": []},
                ],
            }

    recs = fill_lemmas.lemma_records(_S())
    assert recs == Records([Fact("a", 0, [], [], None)], True, None, {0: ["a"], 2: []})


def test_one_goal_kind_isabelles_goal_statement_kind() -> None:
    """RMV8-2: Scala lists the statements by Isabelle's goal-statement kind (Keyword.THY_GOAL_STMT),
    the kind the Python verdicts read from the report; no field nobody reads."""
    scala = (ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala").read_text(
        encoding="utf-8"
    )
    json_ = scala[scala.index("def fact_records_json(") : scala.index("def fill_check_budget_ms(")]
    assert "Keyword.THY_GOAL_STMT" in json_ and "theory_goal_kinds" not in json_
    assert fill_lemmas.GOAL_KIND == "thy_goal_stmt"
    for gone in ('"command" ->',):
        assert gone not in json_


def test_f1_a_proof_that_lands_during_the_final_load_keeps_the_lemmas_null() -> None:
    """The final load read the text before a late result changed patched_text: its record is not
    the record of patched_text, so no lemma verdict is given from it."""
    box: dict = {}

    class _Late(Sess):  # type: ignore[misc,valid-type]
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            out = super().load_document(text, *a, **k)
            box["job"].results[1].replacement = "by auto"  # a late result lands meanwhile
            return out

        def fact_records(self, budget_s: float) -> Any:
            return {
                "ok": True,
                "complete": True,
                "facts": [
                    {
                        "fact": "T.a",
                        "name": "a",
                        "index": 0,
                        "oracles": [],
                        "rests_on": [],
                        "error": None,
                    }
                ],
                "statements": [{"index": 0, "names": ["a"]}, {"index": 2, "names": ["b"]}],
            }

    sess = _Late({(0, "by simp"): clean()}, [FINAL], hammer=hammer({0: "by simp"}))

    async def go() -> Any:
        job = tir._start(tir._FMgr(), sess, TWO, TWO_CMDS)  # pylint: disable=protected-access
        box["job"] = job
        while job.status not in ("done", "cancelled", "error"):
            await __import__("asyncio").sleep(0.02)
        return job

    job = __import__("asyncio").run(go())
    assert sess.loads and job.to_dict()["lemmas"] is None
