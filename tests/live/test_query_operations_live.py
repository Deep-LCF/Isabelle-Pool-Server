"""Live: Isabelle's own query operations (sheet 2.7 (a)). The local facts are Isabelle's
``theorems`` print operation, one block as Isabelle sends it; ``find_theorems`` and
``find_consts`` run as Isabelle's query operations, which edit no document, so a fill job does
not refuse them, while ``thm`` keeps the insertion and the refusal. Light: the main server, one
session at a time; the fill job's targets close with try0 (no hammer stage reached).
"""

from __future__ import annotations

import time
from typing import Any, Dict

from .support import Api, LiveSession

FILL_TEXT = "\n".join(
    ["theory QO_Fill imports Main begin"]
    + [f'lemma f{i}: "rev (rev (xs::nat list)) @ [{i}] = xs @ [{i}]" sorry' for i in range(4)]
    + ["end", ""]
)
FILL = {
    "text": FILL_TEXT,
    "mode": "document",
    "timeout_s": 1,
    "max_total_s": 120,
    "try0_s": 2,
    "nitpick_s": 0,
    "isar": False,
    "split": False,
}


def _diag(s: LiveSession, command: str) -> Any:
    return s.post("diagnostic", {"command": command, "timeout": 60})


def _until_over(s: LiveSession) -> Dict[str, Any]:
    deadline = time.monotonic() + 180
    body: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = s.get("fill_sorries").json()
        if body.get("status") in ("done", "cancelled", "error"):
            break
        time.sleep(1)
    return body


def test_local_facts_are_isabelles_theorems_print_in_one_block(api: Api) -> None:
    with api.session(["Main"]) as s:
        s.enter("QO_Facts")
        assert s.command('lemma g2 [simp]: "(1::nat) * 1 = 1" by simp')["success"]
        top = s.get("facts/local").json()  # theory level: the theorems the last command added
        assert top == {"facts": ["theorems:\n  g2: 1 * 1 = 1"], "count": 1}, top
        for step in (
            'lemma t4: "!!x::nat. x = 1 ==> x + 0 = 1"',
            "proof -",
            "fix x :: nat",
            'assume a: "x = 1"',
        ):
            assert s.command(step)["success"], step
        local = s.get("facts/local").json()
        assert local == {
            "facts": ["local facts:\n  ??.<unnamed>: x = 1\n  a: x = 1\n  this: x = 1"],
            "count": 1,
        }, local


def test_a_find_query_prints_the_matches_without_the_proof_state(api: Api) -> None:
    with api.session(["Main"]) as s:
        s.enter("QO_Find")
        assert s.command('lemma t2: "(1::nat) + 1 = 2 & True"')["success"]
        r = _diag(s, "find_theorems (3) intro")
        assert r.status_code == 200, r.text[:400]
        out = r.json()["output"]
        assert out.startswith("find_theorems\n  intro\n\nfound ") and "HOL.conjI" in out, out
        assert "proof (prove)" not in out and "goal (1 subgoal)" not in out, out
        bad = _diag(s, "find_theorems (abc) foo").json()  # Isabelle's parser reads the options
        assert bad["success"] is False and bad["error"].startswith("Outer syntax error"), bad
        assert bad["state"] == "unchanged" and bad["retry"] == "change_input", bad
        consts = _diag(s, 'find_consts name: "Nat.Suc"').json()
        assert consts["success"] and 'Nat.Suc :: "nat \\<Rightarrow> nat"' in consts["output"], (
            consts
        )


def test_a_find_query_runs_during_a_fill_job_and_thm_is_refused(api: Api) -> None:
    with api.session(["Main"]) as s:
        r = s.post("fill_sorries", FILL)
        assert r.status_code == 202, r.text[:400]
        thm = _diag(s, "thm rev_rev_ident")  # an insertion: the job's document refuses it
        find = _diag(s, "find_theorems (1) name: rev_rev_ident")
        consts = _diag(s, 'find_consts name: "List.rev"')
        body = _until_over(s)
        assert body.get("status") == "done", body
    assert thm.status_code == 409 and thm.json()["error"] == "fill_in_flight", thm.text[:400]
    assert find.status_code == 200 and find.json()["success"], find.text[:400]
    assert "List.rev_rev_ident: rev (rev ?xs) = ?xs" in find.json()["output"], find.text[:400]
    assert consts.status_code == 200 and consts.json()["success"], consts.text[:400]
