"""FILL2-10 live (round 2 fixes E4; owner, 2026-11-21: "a lemma should never be proven by some
lemma that contains sorry"): a fill job's try0 proof that rests on a false ``[simp]`` lemma left
as ``sorry`` is not used, and the row names the lemma; a proof that rests on no sorry is used.

Light: the main server, one HOL session, no build. The verdict needs no solver: try0 settles the
two provable targets; the job's hammer gets ``timeout_s: 1`` for the rest. Mode-neutral (the fill
input is refused in the strict mode, IR-47), so it runs in the permissive pass.
"""

from __future__ import annotations

import time
from typing import Any, Dict

import pytest

from .support import Api, LiveSession

pytestmark = pytest.mark.permissive

TEXT = "\n".join([
    "theory FillSorryCheck imports Main begin",
    'consts f :: "nat => nat"',
    'consts g :: "nat => nat"',
    'lemma bad [simp]: "f x = 0" sorry',  # 4: false: f is unspecified; still sorry
    'lemma t: "f (3::nat) = 0" sorry',  # 5: try0's simp/auto prove it only from bad
    'lemma ok: "rev (rev xs) = (xs::nat list)" sorry',  # 6: try0 proves it from the library
    'lemma p2: "rev (rev [a::nat]) = [a] & True"',
    "proof -",
    '  have h2: "rev (rev [a::nat]) = [a]" sorry',  # 9: try0 proves it
    "  show ?thesis using h2 sorry",  # 10: try0's proof uses the chained h2: the job's own proof
    "qed",
    'lemma p3: "g (4::nat) = 0 & True"',
    "proof -",
    '  have h3: "g (4::nat) = 0" sorry',  # 14: unprovable; stays sorry
    "  show ?thesis using h3 sorry",  # 15: try0's proof uses the chained h3, still sorry
    "qed",
    "end",
])
FILL = {"text": TEXT, "mode": "document", "timeout_s": 1, "max_total_s": 120, "try0_s": 2,
        "nitpick_s": 0, "isar": False, "split": False}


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


def test_a_try0_proof_resting_on_a_simp_sorry_lemma_is_not_proved(api: Api) -> None:
    with api.session(label="live-fill-sorry-check") as s:
        s.enter("FillSorryCheck")
        r = s.post("fill_sorries", FILL)
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
        rows = {row["line"]: row for row in body["results"]}
        assert body["status"] == "done", body
        bad, t, ok = rows[4], rows[5], rows[6]
        assert t["outcome"] != "proved" and t["method"] is None, t
        assert "bad" in t["rests_on"] and "bad" in (t["reason"] or ""), t
        assert ok["outcome"] == "proved" and ok["stage"] == "try0" and ok["depends_on"] == [], ok
        assert bad["outcome"] != "proved", bad
        patched = body["patched_text"]
        assert 'lemma t: "f (3::nat) = 0" sorry' in patched, patched
        assert ok["method"] in patched, body


def test_a_local_fact_the_job_proved_is_credited_and_one_still_sorry_is_not(api: Api) -> None:
    """i = (a), by Isabelle's names: a local fact is matched to its target by where its name was
    bound (PIDE: the statement's command and offsets; Scala gives the report index)."""
    with api.session(label="live-fill-sorry-local") as s:
        s.enter("FillSorryCheck")
        r = s.post("fill_sorries", FILL)
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
        rows = {row["line"]: row for row in body["results"]}
        h2, uses_h2, h3, uses_h3 = rows[9], rows[10], rows[14], rows[15]
        assert h2["outcome"] == "proved" and h2["stage"] == "try0", h2
        assert uses_h2["outcome"] == "proved" and uses_h2["depends_on"] == [h2["index"]], uses_h2
        assert "line 9" in (uses_h2["reason"] or ""), uses_h2
        assert h3["outcome"] != "proved", h3
        assert uses_h3["outcome"] != "proved" and uses_h3["method"] is None, uses_h3
        assert "h3" in uses_h3["rests_on"] and "h3" in (uses_h3["reason"] or ""), uses_h3
