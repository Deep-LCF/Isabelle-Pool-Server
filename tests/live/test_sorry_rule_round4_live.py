"""Fourth fix round, the sorry rule, live (the reviewer's light check
``claude-work/2026-11-23-review-round2-fixes3/gates/sorry5_live.py``, its Rv51 and Rv52 cases).

A3 (SORRY5-1): an earlier case whose proof failed (a forked ``by``, Isabelle2026 proof.ML:1347-1359)
never makes the check of a clean proof in a later case fail. The fill job proves the later case;
under design A of the replacement round (owner, 2026-11-24) the lemma's verdict says the failure
(``cannot_be_read``, Isabelle's error), never a sorry; the interactive sledgehammer offers the clean
proof. Controls: the same texts with the earlier case proved (the lemma reads ``proved``).

A4 under design A: a ``consider … sorry`` case fact used, also inside a raw ``{ … }`` block, is a
hypothesis of the step: the row is proved, and the lemma reads ``rests_on_sorry`` (the consider's
``sorry`` and its rule in Isabelle's record).

Light: the main server, one HOL session at a time, no build, and no solver: try0 settles the fill
targets, and the provers are try0's ``simp`` only (the fill request's ``provers``; for the
interactive query ``sledgehammer_params [provers = "simp"]``, Isabelle2026 sledgehammer.ML:409-418
schedules a name try0 knows as a tactic prover). Mode-neutral; run in both passes: a document
keeps a failed proof in both modes (a strict load refuses a failed proof only when the load
succeeded, ``strict_steps.judge``).
"""

from __future__ import annotations

import time
from typing import Any, Dict

import pytest

from .support import Api, LiveSession

FILL = {
    "mode": "document",
    "timeout_s": 2,
    "max_total_s": 120,
    "try0_s": 2,
    "nitpick_s": 0,
    "isar": False,
    "split": False,
    "provers": "simp",
}
FAILED_CASE0 = "by (rule conjI)"  # fails: the goal 0 + 0 = 0 is no conjunction
PROVED_CASE0 = "by simp"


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


def _induct_text(name: str, case0: str, target: str) -> str:
    return "\n".join(
        [
            f"theory {name} imports Main begin",
            'lemma l: "(m::nat) + 0 = m"',
            "proof (induct m)",
            "  case 0",
            f"  show ?case {case0}",  # 5: the earlier case
            "next",
            "  case (Suc m)",
            f"  show ?case{target}",  # 8: the later case
            "qed",
            "end",
        ]
    )


@pytest.mark.both_modes
@pytest.mark.parametrize("case0", [FAILED_CASE0, PROVED_CASE0])
def test_a3_the_fill_job_proves_the_later_case_whatever_the_earlier_case(
    api: Api, case0: str
) -> None:
    name = "Rv51Bad" if case0 == FAILED_CASE0 else "Rv51Ok"
    with api.session(label=f"live-r4-a3-fill-{name}") as s:
        s.enter(name)
        r = s.post("fill_sorries", dict(FILL, text=_induct_text(name, case0, " sorry")))
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
    row = {row["line"]: row for row in body["results"]}[8]
    print(
        f"\n{name}: outcome={row['outcome']} stage={row['stage']} method={row['method']!r} "
        f"confirmed={row['confirmed']} reason={row['reason']!r} lemmas={body['lemmas']}"
    )
    assert body["status"] == "done", body
    assert row["outcome"] == "proved" and row["method"], row
    assert row["rests_on"] == [] and "could not be checked" not in str(row["reason"]), row
    assert row["method"] in body["patched_text"], body["patched_text"]
    lemma = {lem["name"]: lem for lem in body["lemmas"] or []}["l"]
    if case0 == FAILED_CASE0:  # the failure is said, never as a sorry
        assert lemma["verdict"] == "cannot_be_read" and lemma["error"], lemma
    else:
        assert lemma["verdict"] == "proved", lemma


@pytest.mark.both_modes
@pytest.mark.parametrize("case0", [FAILED_CASE0, PROVED_CASE0])
def test_a3_the_interactive_sledgehammer_offers_the_later_case_s_proof(
    api: Api, case0: str
) -> None:
    name = "Rv51HBad" if case0 == FAILED_CASE0 else "Rv51HOk"
    text = "\n".join(
        [
            f"theory {name} imports Main begin",
            'sledgehammer_params [provers = "simp"]',
            'lemma l: "(m::nat) + 0 = m"',
            "proof (induct m)",
            "  case 0",
            f"  show ?case {case0}",  # 6: the earlier case
            "next",
            "  case (Suc m)",
            "  show ?case",  # 9: the host of the query; the document ends here
        ]
    )
    with api.session(label=f"live-r4-a3-hammer-{name}") as s:
        assert s.document(text).status_code == 200
        at = s.post("sledgehammer_at", {"line": 9, "subgoal": 1, "timeout_s": 10}, timeout=200)
    b = at.json()
    print(
        f"\n{name}: {at.status_code} found={b.get('found')} outcome={b.get('outcome')} "
        f"method={b.get('method')!r} rests_on_sorry={b.get('rests_on_sorry')} "
        f"retry={b.get('retry')}"
    )
    assert at.status_code == 200, at.text[:400]
    assert b["found"] is True and b["outcome"] == "proved" and b["method"] == "by simp", b
    assert b["rests_on_sorry"] == [] and b["retry"] is None and b["error"] is None, b


# ---- A4 under design A: a `consider … sorry` case fact used, inside a raw `{ … }` block or not, is
# a hypothesis of the step: the row is proved; the lemma's record rests on the consider's sorry.


def _consider_text(name: str, raw_block: bool) -> str:
    use = (
        '      { have h: "x = (0::nat)" using a sorry }'
        if raw_block  # 10: the target
        else '      have h: "x = (0::nat)" using a sorry'
    )
    return "\n".join(
        [
            f"theory {name} imports Main begin",
            'lemma r: "(x::nat) = x"',
            "proof -",
            '  consider (a) "(x::nat) = 0" | (b) "(x::nat) = 1" sorry',  # 4: false; stays sorry
            "  then show ?thesis",
            "  proof cases",
            "    case a",
            "    show ?thesis",
            "    proof -",
            use,
            "      then show ?thesis by simp",
            "    qed",
            "  next",
            "    case b",
            "    show ?thesis by simp",
            "  qed",
            "qed",
            "end",
        ]
    )


@pytest.mark.both_modes
@pytest.mark.parametrize("raw_block", [True, False])
def test_a4_a_consider_sorry_case_fact_s_row_is_proved_and_its_lemma_rests_on_sorry(
    api: Api, raw_block: bool
) -> None:
    name = "Rv52Raw" if raw_block else "Rv52Plain"
    with api.session(label=f"live-r4-a4-{name}") as s:
        s.enter(name)
        r = s.post("fill_sorries", dict(FILL, text=_consider_text(name, raw_block)))
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
    rows = {row["line"]: row for row in body["results"]}
    consider, use = rows[4], rows[10]
    print(
        f"\n{name}: consider {consider['outcome']}; use outcome={use['outcome']} "
        f"method={use['method']!r} "
        f"rests_on={use['rests_on']} confirmed={use['confirmed']} reason={use['reason']!r}"
    )
    assert body["status"] == "done", body
    assert consider["outcome"] != "proved", consider
    assert use["outcome"] == "proved" and use["method"], use
    lemma = {lem["name"]: lem for lem in body["lemmas"] or []}["r"]
    assert lemma["verdict"] == "rests_on_sorry" and 4 in lemma["sorry_lines"], lemma
