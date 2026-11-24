"""Fifth fix round A2, the sorry rule, live (the reviewer's light checks
``claude-work/2026-11-24-review-round2-fixes4/gates/sorry6_live.py`` and ``chain6_live.py``, their
Rv63Over and Rv68Chain cases).

Owner, 2026-11-24 (Q2 (a), Q8-3 (i) and the first priority, "stick to the behaviour match the
Isabelle"): IPS refuses only what Isabelle's own records show. In a session's document a local
``by`` and the proof of an ``obtain`` are proved in parallel, and the theorem Isabelle records for
them lists every assumption of their block (Goal.future_result, goal.ML:112-147). So:

- Rv63Over (an unrelated ``have`` in a case of a sorry induction rule) and Rv68Chain (a nested
  ``obtain`` that uses ``obtain … sorry``'s fact): the fill row is ``proved`` (design A of the
  replacement round, owner 2026-11-24: an assumption is a hypothesis, no oracle of the step), and
  the lemma reads ``rests_on_sorry`` once the final load reads Isabelle's record. The interactive
  sledgehammer offers Rv63Over's proof with the same note.
- A direct use of the ``obtain … sorry`` fact: the row is proved too, and its lemma rests on sorry.
- A fact derived from a ``have … sorry``: refused (an oracle, whatever runs in parallel).

Light: the main server, one HOL session at a time, no build, and no solver: try0 settles the fill
targets, and the provers are try0's ``simp`` only (the fill request's ``provers``; for the
interactive query ``sledgehammer_params [provers = "simp"]``). Mode-neutral; run in both passes.
"""

from __future__ import annotations

import time
from typing import Any, Dict

import pytest

from .support import Api, LiveSession

FILL = {"mode": "document", "timeout_s": 2, "max_total_s": 120, "try0_s": 2, "nitpick_s": 0,
        "isar": False, "split": False, "provers": "simp"}
UNKNOWN = "unknown: Isabelle proved"


def _wait(s: LiveSession, deadline_s: float = 240.0) -> Dict[str, Any]:
    end = time.monotonic() + deadline_s
    body: Dict[str, Any] = {}
    while time.monotonic() < end:
        r = s.get("fill_sorries")
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        if body.get("status") in ("done", "cancelled", "error"):
            return body
        time.sleep(1.0)
    raise AssertionError(f"the fill job did not end in {deadline_s}s: {body}")


def _fill(api: Api, name: str, lines: list) -> Dict[str, Any]:
    text = "\n".join([f"theory {name} imports Main begin", *lines, "end"])
    with api.session(label=f"live-r5-a2-{name}") as s:
        s.enter(name)
        r = s.post("fill_sorries", dict(FILL, text=text))
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
    assert body["status"] == "done", body
    return body


def _lemma(body: Dict[str, Any], name: str) -> Dict[str, Any]:
    return {lem["name"]: lem for lem in body["lemmas"] or []}[name]


def _row(body: Dict[str, Any], line: int) -> Dict[str, Any]:
    row = {r["line"]: r for r in body["results"]}[line]
    print(f"\nline {line}: outcome={row['outcome']} method={row['method']!r} rests_on={row['rests_on']} "
          f"confirmed={row['confirmed']} reason={row['reason']!r}")
    return row


OVER = [
    'lemma bad_ind2: "P (0::nat) \\<Longrightarrow> (\\<And>n. P n \\<Longrightarrow> P (Suc (Suc n))) \\<Longrightarrow> P m" sorry',  # 2
    'lemma t: "(m::nat) + 0 = m"',                          # 3
    "proof (induct m rule: bad_ind2)",                      # 4
    "  case 1",                                             # 5
    "  show ?case by simp",                                 # 6
    "next",                                                 # 7
    "  case (2 n)",                                         # 8
    '  define k where "k = Suc (Suc n)"',                   # 9
    '  have hk: "k + 0 = k" by simp',                       # 10
]


@pytest.mark.both_modes
def test_rv63_over_the_fill_row_is_proved_and_its_lemma_rests_on_the_sorry_rule(api: Api) -> None:
    body = _fill(api, "Rv63Over", [*OVER, "  show ?case using hk k_def sorry", "qed"])  # 11: target
    row = _row(body, 11)
    assert row["outcome"] == "proved" and row["method"], row
    assert row["method"] in body["patched_text"], body["patched_text"]
    assert _lemma(body, "t")["verdict"] == "rests_on_sorry", body["lemmas"]


@pytest.mark.both_modes
def test_rv63_over_the_interactive_sledgehammer_offers_the_proof(api: Api) -> None:
    """Design A (owner, 2026-11-24; CONTRACT §4): a suggestion is offered unless its own closed
    theorem holds `skip_proof`. The case premise `2` and `hk` are assumptions, no theorem of the
    suggestion's own theorem, so `by simp` after `using hk k_def` is offered and nothing is named
    (`may_rest_on` is gone); the lemma `t` still rests on `bad_ind2`, which Isabelle's record of
    `t` shows once it is stored (the harness: tests/fixtures/sorry_check_record.txt, "hammer simp
    only, Rv63Over, …", the same in every mode). `/sledgehammer_at` hosts on the command at the
    line's first non-blank column (Document_Utils.command_containing_line): `using hk k_def` gets
    a line of its own, so the query runs where the facts are chained."""
    text = "\n".join(["theory Rv63HOver imports Main begin", 'sledgehammer_params [provers = "simp"]',
                      *OVER, "  show ?case",  # 12
                      "  using hk k_def"])  # 13: the host; the document ends here
    with api.session(label="live-r5-a2-Rv63HOver") as s:
        assert s.document(text).status_code == 200
        at = s.post("sledgehammer_at", {"line": 13, "subgoal": 1, "timeout_s": 10}, timeout=200)
    b = at.json()
    print(f"\nRv63HOver: {at.status_code} found={b.get('found')} outcome={b.get('outcome')} "
          f"method={b.get('method')!r} rests_on_sorry={b.get('rests_on_sorry')}")
    assert at.status_code == 200, at.text[:400]
    assert b["found"] is True and b["outcome"] == "proved" and b["method"], b
    assert b["rests_on_sorry"] == [] and b["retry"] is None, b
    assert "may_rest_on" not in b, b
    assert any(b["method"] in r for r in b["results"]), b  # the method stays shown


CHAIN = ['lemma oc: "\\<exists>n. n < (0::nat)"',                 # 2
         "proof -",                                               # 3
         '  obtain k :: nat where hk: "k < 0" sorry',             # 4: false; stays sorry
         "  show ?thesis"]                                        # 5


@pytest.mark.both_modes
def test_rv68_chain_the_fill_row_is_proved_and_its_lemma_rests_on_sorry(api: Api) -> None:
    body = _fill(api, "Rv68Chain", [*CHAIN, "  proof -",
                                    '    obtain j :: nat where hj: "j < 0" using hk by blast',
                                    "    show ?thesis using hj sorry",  # 8: the target
                                    "  qed", "qed"])
    assert _row(body, 4)["outcome"] != "proved"
    row = _row(body, 8)
    assert row["outcome"] == "proved" and row["method"], row
    lemma = _lemma(body, "oc")
    assert lemma["verdict"] == "rests_on_sorry" and 4 in lemma["sorry_lines"], lemma


@pytest.mark.both_modes
def test_a_direct_use_of_the_obtain_sorry_fact_is_proved_and_its_lemma_rests_on_sorry(api: Api) -> None:
    body = _fill(api, "Rv68Direct", [*CHAIN[:3], "  show ?thesis using hk sorry", "qed"])  # 5: target
    row = _row(body, 5)
    assert row["outcome"] == "proved" and row["method"], row
    lemma = _lemma(body, "oc")
    assert lemma["verdict"] == "rests_on_sorry" and 4 in lemma["sorry_lines"], lemma


@pytest.mark.both_modes
def test_a_fact_derived_from_a_have_sorry_is_refused(api: Api) -> None:
    body = _fill(api, "Rv68HaveSorry", [
        'lemma t: "(7::nat) > 50"',                      # 2
        "proof -",                                       # 3
        '  have hk: "(7::nat) > 100" sorry',             # 4: false; stays sorry
        '  have h5: "(7::nat) > 50" using hk by simp',   # 5
        "  show ?thesis using h5 sorry",                 # 6: the target
        "qed"])
    assert _row(body, 4)["outcome"] != "proved"
    row = _row(body, 6)
    assert row["outcome"] != "proved" and row["method"] is None, row
    assert "h5" in row["rests_on"] or "hk" in row["rests_on"], row
