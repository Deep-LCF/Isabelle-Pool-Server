"""The lemma verdicts of a fill job, live (round 2 fixes6 A2; owner, 2026-11-24, "Adapte A" and
decision 3; CONTRACT §2).

After the final load of ``patched_text`` the body's ``lemmas`` hold one verdict per lemma, read from
Isabelle's own record and the text's remaining ``sorry``:

- ``ob``: the row of its ``show`` is proved (its own proof uses no sorried theorem; the ``obtain
  … sorry`` fact is a hypothesis, no oracle of the step), and the lemma reads ``rests_on_sorry``
  (Isabelle exports the obtain's rule into the closed lemma, and the obtain's ``sorry`` is still in
  the text);
- ``clean``: try0 proves it: ``proved``;
- ``unused``: an unused ``have … sorry``: Isabelle's record is clean, but the text still holds the
  ``sorry`` an Isabelle build rejects: ``rests_on_sorry`` naming that line;
- ``failed``: a proof that fails: ``cannot_be_read``, with Isabelle's error.

Light: the main server, one HOL session, no build and no solver: try0 settles the provable
targets, and the provers are try0's ``simp`` only (the fill request's ``provers``). Run in both
passes: a document keeps a failed proof in both modes.
"""

from __future__ import annotations

import time
from typing import Any, Dict

import pytest

from .support import Api, LiveSession

LINES = [
    "theory FillLemmas imports Main begin",
    'lemma ob: "(y::nat) + 0 = y"',  # 2
    "proof -",
    '  obtain k :: nat where hk: "k < 0" sorry',  # 4: false: stays sorry
    "  show ?thesis using hk sorry",  # 5: try0 proves it (simp), with hk chained
    "qed",
    'lemma clean: "rev (rev xs) = (xs::nat list)" sorry',  # 7: try0 proves it
    'lemma unused: "(z::nat) + 0 = z"',  # 8
    "proof -",
    '  have u: "False" sorry',  # 10: unprovable, never used: stays sorry
    "  show ?thesis by simp",
    "qed",
    'lemma failed: "(1::nat) = 1 & True"',  # 13
    "  by (rule TrueI)",  # 14: fails: the goal is no True
    "end",
]
TEXT = "\n".join(LINES)
FILL = {
    "text": TEXT,
    "mode": "document",
    "timeout_s": 2,
    "max_total_s": 120,
    "try0_s": 2,
    "nitpick_s": 0,
    "isar": False,
    "split": False,
    "provers": "simp",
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


@pytest.mark.both_modes
def test_each_lemma_reads_isabelles_record_after_the_final_load(api: Api) -> None:
    with api.session(label="live-fill-lemmas") as s:
        s.enter("FillLemmas")
        r = s.post("fill_sorries", FILL)
        assert r.status_code == 202, r.text[:400]
        body = _wait(s)
        assert body["status"] == "done", body
        rows = {row["line"]: row for row in body["results"]}
        assert rows[5]["outcome"] == "proved" and rows[5]["method"], rows[5]  # the obtain's fact is
        assert rows[7]["outcome"] == "proved", rows[7]  # a hypothesis, no oracle of the step
        assert rows[4]["outcome"] != "proved" and rows[10]["outcome"] != "proved", body["results"]
        assert body["final_check"]["status"] == "confirmed", body["final_check"]
        lemmas = {lem["name"]: lem for lem in body["lemmas"] or []}
        assert set(lemmas) == {"ob", "clean", "unused", "failed"}, body["lemmas"]
        ob, clean, unused, failed = (lemmas[n] for n in ("ob", "clean", "unused", "failed"))
        assert (ob["verdict"], ob["line"]) == ("rests_on_sorry", 2) and 4 in ob["sorry_lines"], ob
        assert (clean["verdict"], clean["sorry_lines"], clean["error"]) == ("proved", [], None), (
            clean
        )
        assert (unused["verdict"], unused["sorry_lines"]) == ("rests_on_sorry", [10]), unused
        assert failed["verdict"] == "cannot_be_read" and failed["error"], failed
