"""FILL2-10 live (round 2 fixes E4; owner, 2026-11-21: "a lemma should never be proven by some
lemma that contains sorry"; design A of the replacement round, owner 2026-11-24): a fill job's
try0 proof whose own theorem rests on a false ``[simp]`` lemma left as ``sorry`` is not used, and
the row names the lemma; a proof that rests on no sorry is used; a proof that uses an ``obtain …
sorry`` fact (a hypothesis, no oracle of the step) is used, and its lemma reads ``rests_on_sorry``.

Light: the main server, one HOL session at a time, no build. No verdict needs a solver: try0
settles the provable targets; the job's hammer gets ``timeout_s: 1`` for the rest. Mode-neutral,
so it runs in the permissive pass.
"""

from __future__ import annotations

import time
from typing import Any, Dict

import pytest

from .support import Api, LiveSession

TEXT = "\n".join(
    [
        "theory FillSorryCheck imports Main begin",
        'consts f :: "nat => nat"',
        'consts g :: "nat => nat"',
        'lemma bad [simp]: "f x = 0" sorry',  # 4: false: f is unspecified; still sorry
        'lemma t: "f (3::nat) = 0" sorry',  # 5: try0's simp/auto prove it only from bad
        'lemma ok: "rev (rev xs) = (xs::nat list)" sorry',  # 6: try0 proves it from the library
        'lemma p2: "rev (rev [a::nat]) = [a] & True"',
        "proof -",
        '  have h2: "rev (rev [a::nat]) = [a]" sorry',  # 9: try0 proves it
        "  show ?thesis using h2 sorry",  # 10: try0's proof uses the chained h2: the job's
        #                                       own proof
        "qed",
        'lemma p3: "g (4::nat) = 0 & True"',
        "proof -",
        '  have h3: "g (4::nat) = 0" sorry',  # 14: unprovable; stays sorry
        "  show ?thesis using h3 sorry",  # 15: try0's proof uses the chained h3, still sorry
        "qed",
        "end",
    ]
)
FILL = {
    "text": TEXT,
    "mode": "document",
    "timeout_s": 1,
    "max_total_s": 120,
    "try0_s": 2,
    "nitpick_s": 0,
    "isar": False,
    "split": False,
}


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
        assert ok["outcome"] == "proved" and ok["stage"] == "try0" and ok["rests_on"] == [], ok
        assert bad["outcome"] != "proved", bad
        patched = body["patched_text"]
        assert 'lemma t: "f (3::nat) = 0" sorry' in patched, patched
        assert ok["method"] in patched, body


def test_a_proof_that_uses_another_target_s_fact_is_not_proved(api: Api) -> None:
    """Design A: no row waits on another row. h2's ``have … sorry`` is a target the job proves, but
    the job's document still holds its ``sorry``: a proof that uses h2 rests on it (CONTRACT §1),
    as one that uses h3, which stays ``sorry``."""
    with api.session(label="live-fill-sorry-local") as s:
        s.enter("FillSorryCheck")
        r = s.post("fill_sorries", FILL)
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
        rows = {row["line"]: row for row in body["results"]}
        h2, uses_h2, h3, uses_h3 = rows[9], rows[10], rows[14], rows[15]
        assert h2["outcome"] == "proved" and h2["stage"] == "try0", h2
        assert uses_h2["outcome"] != "proved" and "h2" in uses_h2["rests_on"], uses_h2
        assert h3["outcome"] != "proved", h3
        assert uses_h3["outcome"] != "proved" and uses_h3["method"] is None, uses_h3
        assert "h3" in uses_h3["rests_on"] and "h3" in (uses_h3["reason"] or ""), uses_h3


# ---- SORRY3-4 and the obtain under design A: the found proof's own closed theorem ----------------
# Light: one HOL session, no build; try0 settles every verdict (no solver decides one); the job's
# hammer gets `timeout_s: 1` for the targets try0 cannot close. Run in both passes.

OBTAIN_TEXT = "\n".join(
    [
        "theory FillSorryObtain imports Main begin",
        'lemma e: "EX n. n < (0::nat)"',
        "proof -",
        '  obtain k :: nat where hk: "k < 0" sorry',  # 4: false; nothing proves it
        "  show ?thesis using hk sorry",  # 5: try0's blast closes it, from hk only
        "qed",
        "end",
    ]
)

INSTANCE_TEXT = "\n".join(
    [
        "theory FillSorryInstance imports Main begin",
        "typedecl foo",
        "instantiation foo :: plus begin",
        'definition plus_foo :: "foo => foo => foo" where "plus_foo x y = x"',
        "instance ..",
        "end",
        "instance foo :: ab_semigroup_add sorry",  # 7: false: x + y = x is not commutative
        "declare add.commute [simp]",
        'lemma ti: "(x::foo) + y = y + x" sorry',  # 9: try0's simp proves it, from the instance
        #                                                only
        "end",
    ]
)


@pytest.mark.both_modes
def test_a1_a_try0_proof_from_an_obtain_sorry_fact_is_proved_and_its_lemma_rests_on_sorry(
    api: Api,
) -> None:
    with api.session(label="live-fill-sorry-obtain") as s:
        s.enter("FillSorryObtain")
        r = s.post("fill_sorries", dict(FILL, text=OBTAIN_TEXT))
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
        rows = {row["line"]: row for row in body["results"]}
        obtain, show = rows[4], rows[5]
        assert obtain["outcome"] != "proved", obtain
        assert show["outcome"] == "proved" and show["method"], (
            show
        )  # hk is a hypothesis of the step
        lemma = {lem["name"]: lem for lem in body["lemmas"] or []}["e"]
        assert lemma["verdict"] == "rests_on_sorry" and 4 in lemma["sorry_lines"], lemma


@pytest.mark.both_modes
def test_a1_a_lemma_a_false_instance_sorry_makes_simp_provable_is_not_proved(api: Api) -> None:
    with api.session(label="live-fill-sorry-instance") as s:
        s.enter("FillSorryInstance")
        r = s.post("fill_sorries", dict(FILL, text=INSTANCE_TEXT))
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
        rows = {row["line"]: row for row in body["results"]}
        inst, ti = rows[7], rows[9]
        assert inst["outcome"] != "proved", inst
        assert ti["outcome"] != "proved" and ti["method"] is None, ti
        assert any("arity" in n for n in ti["rests_on"]), ti
        assert 'lemma ti: "(x::foo) + y = y + x" sorry' in body["patched_text"], body[
            "patched_text"
        ]
