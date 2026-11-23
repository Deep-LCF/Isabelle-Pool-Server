"""Fourth fix round, the sorry rule, live (the reviewer's light check
``claude-work/2026-11-23-review-round2-fixes3/gates/sorry5_live.py``, its Rv51 and Rv52 cases).

A3 (SORRY5-1): an earlier case whose proof failed (a forked ``by``, Isabelle2026 proof.ML:1347-1359)
never makes the check of a clean proof in a later case fail. The fill job proves the later case
and names the failure apart (``lemma_rests_on: ["a proof that failed"]``, never a sorry); the
interactive sledgehammer offers the clean proof. Controls: the same texts with the earlier case
proved.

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

FILL = {"mode": "document", "timeout_s": 2, "max_total_s": 120, "try0_s": 2, "nitpick_s": 0,
        "isar": False, "split": False, "provers": "simp"}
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
    return "\n".join([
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
    ])


@pytest.mark.both_modes
@pytest.mark.parametrize("case0", [FAILED_CASE0, PROVED_CASE0])
def test_a3_the_fill_job_proves_the_later_case_whatever_the_earlier_case(api: Api, case0: str) -> None:
    name = "Rv51Bad" if case0 == FAILED_CASE0 else "Rv51Ok"
    with api.session(label=f"live-r4-a3-fill-{name}") as s:
        s.enter(name)
        r = s.post("fill_sorries", dict(FILL, text=_induct_text(name, case0, " sorry")))
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
    row = {row["line"]: row for row in body["results"]}[8]
    print(f"\n{name}: outcome={row['outcome']} stage={row['stage']} method={row['method']!r} "
          f"lemma_rests_on={row['lemma_rests_on']} confirmed={row['confirmed']} reason={row['reason']!r}")
    assert body["status"] == "done", body
    assert row["outcome"] == "proved" and row["method"], row
    assert row["rests_on"] == [] and "could not be checked" not in str(row["reason"]), row
    assert row["method"] in body["patched_text"], body["patched_text"]
    if case0 == FAILED_CASE0:  # the failure is named apart, never as a sorry
        assert row["lemma_rests_on"] == ["a proof that failed"], row
    else:
        assert row["lemma_rests_on"] == [], row


@pytest.mark.both_modes
@pytest.mark.parametrize("case0", [FAILED_CASE0, PROVED_CASE0])
def test_a3_the_interactive_sledgehammer_offers_the_later_case_s_proof(api: Api, case0: str) -> None:
    name = "Rv51HBad" if case0 == FAILED_CASE0 else "Rv51HOk"
    text = "\n".join([
        f"theory {name} imports Main begin",
        'sledgehammer_params [provers = "simp"]',
        'lemma l: "(m::nat) + 0 = m"',
        "proof (induct m)",
        "  case 0",
        f"  show ?case {case0}",  # 6: the earlier case
        "next",
        "  case (Suc m)",
        "  show ?case",  # 9: the host of the query; the document ends here
    ])
    with api.session(label=f"live-r4-a3-hammer-{name}") as s:
        assert s.document(text).status_code == 200
        at = s.post("sledgehammer_at", {"line": 9, "subgoal": 1, "timeout_s": 10}, timeout=200)
    b = at.json()
    print(f"\n{name}: {at.status_code} found={b.get('found')} outcome={b.get('outcome')} "
          f"method={b.get('method')!r} rests_on_sorry={b.get('rests_on_sorry')} retry={b.get('retry')}")
    assert at.status_code == 200, at.text[:400]
    assert b["found"] is True and b["outcome"] == "proved" and b["method"] == "by simp", b
    assert b["rests_on_sorry"] == [] and b["retry"] is None and b["error"] is None, b
