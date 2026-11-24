"""Fifth fix round A2 (SORRY6-4, RV6-1; owner, 2026-11-24, Q2 (a), Q8-3 (i) and the first priority:
"stick to the behaviour match the Isabelle"): IPS refuses only what Isabelle's own records show.

- Trace (SORRY6-4): a fact that an ``obtain`` or a ``consider`` derives from an assumption resting on
  sorry rests on it too, where Isabelle records the link (the rule's node holds the assumption as a
  hypothesis, proofterm.ML:2093): refused, as the same fact by ``have`` is.
- Tell the links apart (RV6-1): a theorem Isabelle proved in parallel (Goal.future_result,
  goal.ML:112-147) lists every assumption of its block. An assumption resting on sorry that reaches
  the proof only through such theorems is named (``may_rest_on``), and the proof is used: the fill
  row is ``proved``, the interactive suggestion is offered. A direct use by the proof, a theorem not
  proved in parallel, and an oracle (``have … sorry``) are refused as before.

The offline harness records REPL.ML's answers in both modes (``[forked]`` as a session's document,
``[not forked]``); these tests read the record, so they fail until REPL.ML answers so.
"""
from __future__ import annotations

from typing import Any, Dict, List

from server.app.services import fill_checks
from server.app.services import success_checker as sc
from tests import test_isolation_round as tir
from tests.test_fill_check_walk import _record
from tests.test_fill_sorry_check import _CheckSess, _hammer, _run_job
from tests.test_round2_fixes4_a3 import answer_of

C = tir._cmd  # pylint: disable=protected-access
F, N = " [forked]", " [not forked]"
UNKNOWN = ("unknown: Isabelle proved {via} in parallel, so its theorem lists every assumption of its "
           "block, including {name}")


def answer_with_may(line: str) -> Dict[str, Any]:
    """The JSON that ``Document_Utils.fill_check_at_command_json`` makes of a record line, with its
    ``may_rest_on: [{name, key, via}]`` (Scala: ``values("may_rest_on")``, tab-separated)."""
    ans = answer_of(line)
    if ans.get("checked"):
        mays = [p.partition("=")[2].split("\t") for p in line.split(" | ") if p.startswith("may_rest_on=")]
        ans["may_rest_on"] = [{"name": f[0], "key": f[1], "via": "\t".join(f[2:])} for f in mays]
    return ans


def _rec(label: str) -> str:
    return _record()[label]


# --- the record: REPL.ML's own answers, both modes ----------------------------------------------

def test_rv6_1_an_unrelated_have_under_an_obtain_sorry_is_named_not_refused() -> None:
    """Forked, h5's theorem lists hk (proved in parallel): proved, hk named via h5. Not forked: h5
    holds nothing, clean. The interactive check offers it with the same note."""
    label = "RV6-1 obtain sorry, an unrelated have h5 used"
    assert _rec(label + F) == "check=ok | may_rest_on=hk\tline:7\th5 | prior=an unnamed sorry"
    assert _rec(label + N) == "check=ok | prior=an unnamed sorry"
    assert _rec(f"checked {label}{F}") == "may_rest_on=hk\th5\tusing h5 by simp"
    assert _rec(f"checked {label}{N}") == "clean=\tusing h5 by simp"


def test_rv6_1_under_a_sorry_rule_s_case_the_hypothesis_is_named_not_refused() -> None:
    """The reviewer's live Rv63Over shape: an unrelated ``have`` in ``case (2 n)`` of a sorry rule."""
    label = "RV6-1 sorry rule, an unrelated have used"
    assert _rec(label + F) == "check=ok | may_rest_on=2\tline:10\thk | prior=my_ind"
    assert _rec(label + N) == "check=ok | prior=my_ind"
    assert _rec(f"checked {label}{F}") == "may_rest_on=2\thk\tusing hk by simp"


def test_rv6_1_a_have_derived_from_the_assumption_is_named_forked_and_refused_not_forked() -> None:
    """The owner's accepted cost: forked, a fact really derived from hk reads proved, hk named as
    unknown; not forked, Isabelle records the link, and it is refused (naming hk, the assumption,
    never the derived fact)."""
    label = "RV6-1 obtain sorry, h5 derived from hk"
    assert _rec(label + F) == "check=ok | may_rest_on=hk\tline:7\th5 | prior=an unnamed sorry"
    assert _rec(label + N) == "sorry_hyp=hk\tline:7\t?\t? | prior=an unnamed sorry"
    assert _rec("RV6-1 sorry rule, a have derived from the hypothesis" + N).startswith(
        "sorry_hyp=2\tline:10\tScratch.my_ind\tmy_ind")
    assert _rec("SORRY6-4 the same fact by have" + N).startswith("sorry_hyp=hk\tline:7\t?\t?")


def test_rv6_1_a_direct_use_and_an_oracle_are_refused_in_both_modes() -> None:
    for mode in (F, N):
        assert _rec("RV6-1 obtain sorry, hk used directly" + mode).startswith("sorry_hyp=hk\tline:7")
        # hk named as the proof's own use although h5 also lists it (the assumption fact is renamed)
        assert _rec("RV6-1 obtain sorry, hk used directly beside h5" + mode).startswith("sorry_hyp=hk\tline:7")
        assert _rec("checked RV6-1 obtain sorry, hk used directly beside h5" + mode) == (
            "rests_on_sorry=assumption hk\tusing hk h5 by simp")
        assert _rec("RV6-1 sorry rule, the hypothesis used directly" + mode).startswith("sorry_hyp=2\t")
        # the `have … sorry` counterparts: an oracle, whatever the mode
        assert _rec("RV6-1 have sorry, h5 derived from hk" + mode) == "sorry_local=h5\tline:8"
        assert _rec("RV6-1 have sorry, hk used directly" + mode) == "sorry_local=hk\tline:7"
        assert _rec("RV6-1 have sorry, an unrelated have h5 used" + mode) == "check=ok"


def test_sorry6_4_the_obtain_chain_is_traced_where_isabelle_records_it() -> None:
    """Owner Q2 (a): not forked, the nested obtain's rule holds hk, so hj rests on it: refused. Forked
    (a live document), the obtain was proved in parallel: proved, hk named via the obtain."""
    label = "SORRY6-4 obtain chain: a nested obtain uses hk, the target uses hj"
    assert _rec(label + N) == "sorry_hyp=hj\tline:10\t?\t? | prior=an unnamed sorry"
    assert _rec(label + F) == "check=ok | may_rest_on=hk\tline:7\tthe obtain of hj | prior=an unnamed sorry"
    assert _rec(f"checked {label}{N}") == "rests_on_sorry=assumption hj\tusing hj by blast"
    assert _rec(f"checked {label}{F}") == "may_rest_on=hk\tthe obtain of hj\tusing hj by blast"
    # a consider derived from hk, and an obtain in the case that uses the sorry rule's hypothesis
    assert _rec("SORRY6-4 a consider derived from hk, its case fact used" + N).startswith("sorry_hyp=a\t")
    assert "may_rest_on=hk\tline:7\tthe rule behind a" in _rec(
        "SORRY6-4 a consider derived from hk, its case fact used" + F)
    d4 = "SORRY6-4 decision 4: an obtain in the case uses the hypothesis, the target uses its fact"
    assert _rec(d4 + N).startswith("sorry_hyp=hj\tline:11\tScratch.my_ind\tmy_ind")
    assert "may_rest_on=2\tline:10\tthe obtain of hj" in _rec(d4 + F)
    # the control: a nested obtain that does not use hk is clean, unless forked (its list holds hk)
    assert _rec("SORRY6-4 a nested obtain that does not use hk" + N) == "check=ok | prior=an unnamed sorry"
    assert "may_rest_on=hk" in _rec("SORRY6-4 a nested obtain that does not use hk" + F)


def test_the_fourth_round_s_a4_lines_forked_keep_their_verdicts() -> None:
    """Re-recorded in the forked mode (the brief): every refusal stays; the one clean line names the
    sorry rule's hypothesis, which the obtain's parallel proof lists."""
    rec = _record()
    a4 = [label for label in rec if label.endswith(F) and label[:-len(F)] in rec]
    assert len(a4) == 12, a4
    obtained = "a sorry induction rule, an obtained fact of the case is no case premise"
    for label in a4:
        plain = rec[label[:-len(F)]]
        if label != obtained + F:
            assert rec[label] == plain, label  # refusals and clean answers alike
    assert rec[obtained + F] == "check=ok | may_rest_on=2\tline:10\tthe obtain of hk | prior=my_ind"
    assert rec[obtained] == "check=ok | prior=my_ind"


def test_a_by_inside_a_found_isar_proof_is_proved_in_parallel_when_the_check_runs_in_a_worker() -> None:
    """Known limit 6: the server's query is a print function of the document, so the check's own
    replay forks a `by` too; its fact is judged as any theorem proved in parallel."""
    unrel = "RV6-1 obtain sorry, a found Isar proof whose have is unrelated"
    uses = "RV6-1 obtain sorry, a found Isar proof whose have uses hk"
    worker = " [checked in a worker]"
    assert "may_rest_on=hk\tline:7\ta fact this proof proves" in _rec(unrel + worker)
    assert "may_rest_on=hk\tline:7\ta fact this proof proves" in _rec(uses + worker)
    assert _rec(unrel + N) == "check=ok | prior=an unnamed sorry"
    assert _rec(uses + N).startswith("sorry_hyp=hk\tline:7")


# --- the fill job: the row's contract ------------------------------------------------------------

LINES = ['lemma ob: "(y::nat) + 0 = y"', "proof -", '  obtain k :: nat where hk: "k > 100" sorry',
         '  have h5: "(5::nat) + 0 = 5" by simp', "  show ?thesis using h5 sorry", "qed"]
TEXT = "\n".join(LINES) + "\n"
CMDS = [C(0, "lemma", 1), C(1, "proof", 2), C(2, "obtain", 3, 3), C(3, "sorry", 3, LINES[2].index("sorry") + 1),
        C(4, "have", 4, 3), C(5, "by", 4, LINES[3].index("by") + 1), C(6, "show", 5, 3),
        C(7, "using", 5, LINES[4].index("using") + 1), C(8, "sorry", 5, LINES[4].index("sorry") + 1),
        C(9, "qed", 6)]
PATCHED = {"success": True, "commands": CMDS[:8] + [C(8, "by", 5, LINES[4].index("sorry") + 1), C(9, "qed", 6)]}


def _job(answer: Dict[str, Any]) -> Dict[str, Any]:
    sess = _CheckSess({(7, "by simp"): answer}, final={(7, "by simp"): answer},
                      probes={3: tir.ATOM, 7: dict(tir.ATOM, try0="by simp")},
                      hammer=_hammer({}), reload_report=PATCHED)
    return _run_job(sess, TEXT, CMDS, try0_s=1).to_dict()


def test_a_fill_row_is_proved_and_names_what_it_may_rest_on() -> None:
    body = _job(answer_with_may(_rec("RV6-1 obtain sorry, an unrelated have h5 used" + F)))
    obtain, row = body["results"]
    assert obtain["outcome"] != "proved" and obtain["may_rest_on"] == []
    assert row["outcome"] == "proved" and row["method"] == "by simp", row
    assert row["may_rest_on"] == ["hk"] and row["rests_on"] == [], row
    assert UNKNOWN.format(via="h5", name="hk") in str(row["reason"]), row["reason"]
    assert "show ?thesis using h5 by simp" in body["patched_text"]


def test_a_fill_row_with_nothing_unknown_carries_an_empty_list() -> None:
    body = _job(answer_with_may(_rec("RV6-1 obtain sorry, an unrelated have h5 used" + N)))
    row = body["results"][1]
    assert row["outcome"] == "proved" and row["may_rest_on"] == [], row
    assert "unknown" not in str(row["reason"]), row["reason"]


def test_a_fill_row_whose_proof_is_refused_names_nothing_as_unknown() -> None:
    """Not forked, h5 derived from hk: refused (Isabelle records the link)."""
    body = _job(answer_with_may(_rec("RV6-1 obtain sorry, h5 derived from hk" + N)))
    row = body["results"][1]
    assert row["outcome"] != "proved" and row["may_rest_on"] == [], row
    assert "hk" in row["rests_on"], row
    assert "using h5 sorry" in body["patched_text"]


def test_may_links_and_row_fields_contract() -> None:
    check = {"checked": True, "may_rest_on": [{"name": "hk", "key": "cmd:2", "via": "h5"},
                                              {"name": "", "key": "", "via": "the obtain of hj"}]}
    links = fill_checks.may_links_of(check)
    assert links == [("hk", "h5"), (sc.UNNAMED_ASSUMPTION, "the obtain of hj")]
    assert fill_checks.may_links_of({"checked": False, "error": "x"}) == []

    class Row:  # pylint: disable=too-few-public-methods
        depends_on: List[int] = []
        rests_on: List[str] = []
        lemma_rests_on: List[str] = []
        confirmed = None
        replacement = "by simp"
        candidate = None
        may_links = links
    assert fill_checks.row_fields(Row())["may_rest_on"] == ["hk", sc.UNNAMED_ASSUMPTION]
    Row.replacement = None  # a row that holds no proof names nothing
    assert fill_checks.row_fields(Row())["may_rest_on"] == []


# --- the interactive answers ----------------------------------------------------------------------

def _hammer_lines(mode: str) -> List[str]:
    rec = _rec(f"hammer simp only, RV6-1 obtain sorry, an unrelated have h5 chained{mode}")
    return ["simp found a proof...", "simp: Try this: by simp (0.4 ms)", "Done", *rec.split(" | ")]


def test_the_interactive_answer_offers_the_suggestion_and_names_the_assumption() -> None:
    lines = _hammer_lines(F)
    assert sc.classify_sledgehammer(lines) == ("proved", "by simp")
    shown, fields = sc.sledgehammer_fields(lines)
    assert "simp: Try this: by simp (0.4 ms)" in shown and fields["method"] == "by simp"
    assert not any(str(l).startswith("may_rest_on=") for l in shown), shown
    assert sc.sledgehammer_resting(lines) == []
    assert sc.sledgehammer_may_rest_on(lines) == [
        {"method": "by simp", "names": ["hk"], "reason": UNKNOWN.format(via="h5", name="hk")}]
    assert sc.sledgehammer_may_rest_on(_hammer_lines(N)) == []


def test_the_interactive_query_on_rv63_at_each_host_the_case_gives_it() -> None:
    """The coordinator's live finding (strict, da89042): `/sledgehammer_at` on the line
    `  show ?case using hk k_def` answered clean. It hosts on that line's first command,
    `show ?case`, where `by simp` uses no fact: clean in both modes, as on 76b802d. After
    `using hk k_def` (its own line) the forked document names `2` through hk's parallel proof;
    after `using 2` the use is direct and refused in both modes."""
    pre = "hammer simp only, Rv63Over, host "
    for mode in (F, N):
        assert _rec(pre + "show ?case (the line's first command)" + mode) == "outcome=some | method=by simp"
        assert _rec(pre + "using 2" + mode) == "outcome=some | rests_on_sorry=assumption 2\tby simp"
    assert _rec(pre + "using hk k_def" + F) == "outcome=some | method=by simp | may_rest_on=2\thk\tby simp"
    assert _rec(pre + "using hk k_def" + N) == "outcome=some | method=by simp"
    lines = ["simp: Try this: by simp (0.4 ms)", *_rec(pre + "using hk k_def" + F).split(" | ")]
    assert sc.classify_sledgehammer(lines) == ("proved", "by simp")
    assert sc.sledgehammer_may_rest_on(lines)[0]["names"] == ["2"]


def test_both_sledgehammer_routes_carry_may_rest_on() -> None:
    """The models carry the field; the routes fill it from the lines (success stays true)."""
    from server.app.api.v1.schemas.automation_models import (  # pylint: disable=import-outside-toplevel
        SledgehammerAtResponse, SledgehammerResponse)
    assert "may_rest_on" in SledgehammerResponse.model_fields
    assert "may_rest_on" in SledgehammerAtResponse.model_fields
    import inspect  # pylint: disable=import-outside-toplevel
    from server.app.api.v1.routes import automation, positional  # pylint: disable=import-outside-toplevel
    for mod in (automation, positional):
        src = inspect.getsource(mod)
        assert "sledgehammer_may_rest_on(" in src and "may_rest_on=" in src, mod.__name__


def test_the_key_ml_writes_is_the_key_scala_reads() -> None:
    from pathlib import Path  # pylint: disable=import-outside-toplevel
    root = Path(__file__).resolve().parents[1]
    ml = (root / "server/repl/src/ml/REPL.ML").read_text(encoding="utf-8")
    scala = (root / "server/repl/src/main/scala/repl/document_utils.scala").read_text(encoding="utf-8")
    assert 'fun may_line (name, key, via) = "may_rest_on=" ^' in ml
    assert 'values("may_rest_on")' in scala and '"via" ->' in scala


def test_the_known_limits_list_holds_the_unknown_rule_and_no_longer_lists_the_traced_chain() -> None:
    from tests.test_round2_fixes5_a1 import _limits  # pylint: disable=import-outside-toplevel
    limits = _limits()
    assert "Named as unknown (proved, \"may_rest_on=\"" in limits
    assert "(6) An assumption resting on sorry" in limits and "goal.ML:112-147" in limits
    assert "(10) A use of the assumption through the context's own premises" in limits
    assert "(6) A fact that an `obtain` or a `consider` derives" not in limits
    assert "reads as using that assumption (refused)" not in limits
