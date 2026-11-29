"""The LSP MCP's fill advice (``mcp_servers/lsp/fill_advice.py``): it reads the server's fields,
never a phrase of ``reason`` or ``error``, and words each end, cause and verdict."""

from __future__ import annotations

from typing import Any

from tests.fill.test_fill_late_proofs import _lsp
from tests.fill.test_fill_sorry_check import RESTS

# FILL2-10 (round 2 fixes E4; owner, 2026-11-21: "a lemma should never be proven by some lemma
# that contains sorry"): the fill job checks every proof it finds against Isabelle's record of the
# theorem's dependencies before a row says ``proved``.
#
# Part 1, the plumbing: ``Session.fill_check_at_command`` asks the backend (Scala
# ``Document_Utils.fill_check_at_command_json``, the ML query ``isabelle_pool_server_fill_check``)
# and parses its answer. The ML check itself was run offline against a HOL theory (the M2 case, a
# ``[simp]`` sorry lemma used by ``simp``/``auto``, unnamed lemmas, Isar and apply proofs, local
# facts by name and as ``this``, split leaves): claude-work evidence, not a host test, since the
# host suite runs no Isabelle.

# ---- part 6: the LSP MCP's advice --------------------------------------------------------------


def test_the_lsp_advice_names_the_sorry_lemmas():
    """(The job's own proofs, ``depends_on``, went in the replacement round: no row waits on
    another row.)"""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    rows = [
        {"index": 4, "line": 3, "outcome": "none", "method": None, "reason": None, "rests_on": []},
        {
            "index": 9,
            "line": 5,
            "outcome": RESTS,
            "method": None,
            "rests_on": ["m2_false"],
            "reason": "sledgehammer found a proof (using m2_false by auto) that rests on "
            "m2_false, which still contains sorry; it is not used",
        },
        {
            "index": 12,
            "line": 7,
            "outcome": "proved",
            "method": "by simp",
            "reason": None,
            "rests_on": [],
        },
    ]
    for row in rows:  # the fifth fix round's C3 fields: each row was tried, nothing was cut
        row.update(tried=True, cut_by=None)
    body = {
        "status": "done",
        "n": 3,
        "filled": 1,
        "results": rows,
        "patched_text": "",
        "error": None,
    }
    out = fill_tools.shape(body, continuing=False)
    text = " ".join(out["advice"])
    assert "[5]" in text and "m2_false" in text and "not used" in text
    by_hand = next(a for a in out["advice"] if a.startswith("Still `sorry`"))
    assert "[3]" in by_hand and "5" not in by_hand  # line 5 needs m2_false proved first


# The follow-up round to the isolation and results round (reviewer's brief 2026-11-20,
# ``BUILDER_BRIEF_ISOLATION_ROUND2.md``), Part C: the fill job's time limit and status. The tests
# are the reviewer's scratch tests (``reaudit_FILL/test_fill_reaudit.py``) with their assertions
# inverted, plus the pins of FILL-9; the fakes are the previous round's
# (``tests/test_isolation_round.py``, B5 section: ``FillJobs`` with the real tier-aware slots, a
# fake session that answers from tables). No Isabelle, no server.


def test_c2_the_lsp_advises_calling_again_for_work_the_budget_cut() -> None:
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    tried = {"tried": True, "cut_by": None}  # C3 (fifth round)
    body = {
        "status": "done",
        "n": 3,
        "done": 3,
        "filled": 1,
        "patched_text": "…",
        "results": [
            {"line": 2, "outcome": "proved", "method": "by simp", "reason": None, **tried},
            {
                "line": 5,
                "outcome": "none",
                "method": None,
                "stage": "split",
                "reason": (
                    "split into 2 leaves: 1 tried, none proved; 1 not tried (max_total_s ran out)"
                ),
                **tried,
                "cut_by": "max_total_s",
            },  # the field the LSP reads, not the reason's words
            {"line": 8, "outcome": "none", "method": None, "reason": None, **tried},
        ],
    }
    advice = " ".join(fill_tools.shape(body, continuing=False)["advice"])
    print("\nC2 LSP advice:", advice)
    assert "prove by hand): line(s) [8]" in advice  # only the row that was tried and failed
    assert "part of the work on line(s) [5]" in advice and "isabelle_fill_sorries again" in advice


# The seventh round's closing pass (owner, 2026-11-25: "a"): the four Mediums of the round's own
# new code that need no new rule (re-audit `claude-work/2026-11-25-review-round2-fixes7/REAUDIT.md`
# §3): FILL9-1 and FILL9-2 (late-proof paths), ENDMCP9-1 (the LSP's proved line for another
# oracle), RMVREC9-1 / FILL9-3 (D2's advice against a statement's names). Each test failed first;
# the reviewers' scratch tests (``SP/r9audit_FILL/``, ``SP/r9audit_RMVREC/``) inverted.

# ---- ENDMCP9-1: a lemma proved on another oracle is told so --------------------------------------


def test_endmcp9_1_a_lemma_proved_on_eval_is_named_with_its_oracle() -> None:
    fill_advice = _lsp()
    lemmas = [
        {
            "name": "ev",
            "line": 2,
            "verdict": "proved",
            "cause": None,
            "rests_on": [],
            "sorry_lines": [],
            "oracles": ["holds_by_evaluation"],
            "error": None,
        },
        {
            "name": "c",
            "line": 4,
            "verdict": "proved",
            "cause": None,
            "rests_on": [],
            "sorry_lines": [],
            "oracles": [],
            "error": None,
        },
    ]
    body = {
        "status": "done",
        "lemmas": lemmas,
        "final_check": {"status": "confirmed", "cause": None},
    }
    said = " ".join(fill_advice._lemma_advice(body, body["final_check"])[0])  # pylint: disable=protected-access
    assert "no oracle" not in said
    assert "holds_by_evaluation" in said and "`ev` (line 2" in said and "`c` (line 4)" in said


def test_endmcp9_1_the_fill_tool_text_does_not_say_no_oracle() -> None:
    _lsp()
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    src = " ".join(open(fill_tools.__file__, encoding="utf-8").read().split())
    assert "no sorry and no oracle in its record" not in src, "the description contradicts D3"


# ---- RMVREC9-1 / FILL9-3: D2's advice against each name a statement binds ------------------------


def test_rmvrec9_1_a_row_resting_on_one_name_of_a_proved_statement_is_told_call_again() -> None:
    fill_advice = _lsp()
    rows = [{"line": 9, "outcome": "rests_on_sorry", "rests_on": ["foo"], "confirmed": None}]
    lemmas = [{"name": "foo, a, b", "line": 2, "verdict": "proved"}]
    (line,) = fill_advice._sorry_advice(rows, lemmas)  # pylint: disable=protected-access
    assert "this job proved foo" in line and "Prove those first" not in line


def test_fill9_3_a_name_no_lemma_verdict_names_is_not_told_it_still_holds_sorry_for_sure() -> None:
    """A local `have h` or a locale lemma `loc.x`: no lemma verdict carries that name, so the MCP
    cannot tell whether this job proved it; the advice says what the row shows (it rests on h in
    the submitted text) and both ways forward, never a flat "Prove those first"."""
    fill_advice = _lsp()
    rows = [{"line": 9, "outcome": "rests_on_sorry", "rests_on": ["h"], "confirmed": None}]
    lemmas = [{"name": "outer", "line": 2, "verdict": "proved"}]
    (line,) = fill_advice._sorry_advice(rows, lemmas)  # pylint: disable=protected-access
    assert "submitted text" in line and "patched_text" in line
    no_lemmas = fill_advice._sorry_advice(rows, None)  # pylint: disable=protected-access
    assert no_lemmas and "submitted text" in no_lemmas[0]


# ---- CLOSE-5: D2's advice for a split leaf -------------------------------------------------------


def test_close5_a_split_leaf_resting_on_a_target_this_job_proved_gets_the_d2_line() -> None:
    _lsp()
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    def row(line: int, outcome: str, **kw: Any) -> Any:
        r = {
            "index": line + 10,
            "line": line,
            "outcome": outcome,
            "method": None,
            "reason": None,
            "rests_on": [],
            "tried": True,
            "cut_by": None,
            "confirmed": True,
            "stage": "hammer",
            "goal": None,
            "shape": None,
            "split": None,
            "nitpick": None,
            "leaves": None,
            "per_subgoal": [],
        }
        r.update(kw)
        return r

    leaves = [
        {
            "leaf": 1,
            "outcome": "proved",
            "method": "by simp",
            "rests_on": [],
            "tried": True,
            "cut_by": None,
            "confirmed": True,
        },
        {
            "leaf": 2,
            "outcome": "rests_on_sorry",
            "method": None,
            "rests_on": ["a"],
            "reason": "it rests on a, which still contains sorry",
            "tried": True,
            "cut_by": None,
            "confirmed": None,
        },
    ]
    rows = [
        row(1, "proved", method="by simp", stage="try0"),
        row(
            3,
            "split",
            method="apply (intro conjI)\nsubgoal by simp\nsubgoal sorry\ndone",
            stage="split",
            split={"k": 2, "proved": 1},
            leaves=leaves,
            reason="split into 2 leaves, 1 proved",
        ),
    ]
    lemmas = [
        {
            "name": "a",
            "line": 1,
            "verdict": "proved",
            "cause": None,
            "rests_on": [],
            "sorry_lines": [],
            "oracles": [],
            "error": None,
        },
        {
            "name": "c",
            "line": 3,
            "verdict": "rests_on_sorry",
            "cause": None,
            "rests_on": [],
            "sorry_lines": [5],
            "oracles": [],
            "error": None,
        },
    ]
    body = {
        "status": "done",
        "n": 2,
        "done": 2,
        "filled": 1,
        "results": rows,
        "lemmas": lemmas,
        "patched_text": "t",
        "error": None,
        "stopped_by": None,
        "stopping": False,
        "final_check": {
            "status": "confirmed",
            "loads": 1,
            "reason": None,
            "cause": None,
            "document_holds_patched_text": True,
            "note": None,
        },
    }
    advice = fill_tools.shape(body, continuing=False)["advice"]
    (line,) = [a for a in advice if "this job proved a" in a]
    assert "3 (leaf 2)" in line


# Second fix round, A6 on the LSP MCP's side: the tool's docs say what the check holds
# (SORRY3-8), not more. (Its A2 tests, the line for the job's dependent proofs the final check did
# not confirm, went with that rule in the replacement round: no row waits on another row.)


def test_the_docs_claim_no_more_than_the_check_holds():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    doc = fill_tools.isabelle_fill_sorries.__doc__ or ""
    assert "No sorry is proved from a lemma that still contains" not in doc  # SORRY3-8
    assert "final check" in doc and "confirmed" in doc
