"""SRV-33 (round 3, U16; owner 2026-11-16, O9, O10, O13), live. Strict mode (a strict server):
small-step refuses the cheat words and unnamed goals at the door, with Isabelle's lexer, on
every route; `sorry` stays a flagged placeholder, and so does every later fact that uses it
(case s2, the laundering pair). Both modes: `used_sorry` and `oracles` on each step. Permissive
(the main server): nothing new is refused, and an unnamed result reads the theory's `sorry`
state (O13). Cases from claude-work/2026-11-16-plan-round3-owner-decisions/ (s1, s2) and the
reviewer's probe T1-T10 (claude-work/2026-11-16-check-reply-round2-round2/)."""

from __future__ import annotations

from typing import Any, Dict, Iterator

import pytest

from .support import MAIN_URL, Api, LiveSession

DOOR = {
    "quick_and_dirty": 'lemma f: "False" using [[quick_and_dirty]] sorry',
    "escaped_spelling": 'lemma f: "False" using [["quick\\095and\\095dirty"]] sorry',
    "smt_oracle": 'lemma s: "(x::int) + 1 > x" using [[smt_oracle]] by simp',
    "eval": 'lemma e: "(2::nat) + 2 = 4" by eval',
    "normalization": 'lemma n: "(2::nat) + 2 = 4" by normalization',
    "unnamed_lemma": 'lemma "True" by simp',
    "unnamed_simp_lemma": 'lemma [simp]: "True" by simp',
}


@pytest.fixture
def strict(strict_api: Api) -> Iterator[LiveSession]:
    with strict_api.session(label="u16-strict") as s:
        s.enter("U16_Strict")
        yield s


@pytest.fixture
def permissive() -> Iterator[LiveSession]:
    api = Api(MAIN_URL)
    if api.http.get("/").json().get("ml_mode") != "permissive":
        pytest.skip("the main server is not permissive")
    with api.session(label="u16-permissive") as s:
        s.enter("U16_Permissive")
        yield s
    api.close()


def _step(s: LiveSession, cmd: str) -> Dict[str, Any]:
    r = s.post("commands", {"command": cmd, "timeout": 60})
    assert r.status_code == 200, r.text[:400]
    return r.json()


def _facts(body: Dict[str, Any]) -> Dict[str, Any]:
    return {row["fact"]: row["oracles"] for row in body.get("oracles") or []}


@pytest.mark.parametrize("case", sorted(DOOR))
def test_the_door_refuses_on_every_route(strict: LiveSession, case: str) -> None:
    text = DOOR[case]
    step = strict.post("commands", {"command": text, "timeout": 60})
    assert step.status_code == 422 and step.json()["error"] == "strict_refused", step.text[:300]
    chunk = strict.verify_chunk(text)
    assert chunk.status_code == 422, chunk.text[:300]
    assert _step(strict, 'lemma still_here: "True" by simp')["success"] is True  # nothing ran
    doc = strict.document(f"theory U16_Doc imports Main begin\n{text}\nend\n")
    assert doc.status_code == 422 and doc.json()["error"] == "strict_refused", doc.text[:300]


def test_sorry_is_a_flagged_placeholder_and_so_is_what_uses_it(strict: LiveSession) -> None:
    assert _step(strict, 'lemma a1: "(0::nat) = 1"')["success"] is True
    s1 = _step(strict, "sorry")  # case s1
    assert s1["success"] is True and s1["used_sorry"] is True, s1
    assert _facts(s1) == {"a1": ["skip_proof"]}
    h = strict.verify_chunk('lemma h: "False" sorry').json()
    assert h["success"] is True and h["used_sorry"] is True, h
    g = strict.verify_chunk('lemma g: "(2::nat) = 3" using h by simp').json()  # case s2
    assert (
        g["success"] is True and g["used_sorry"] is True and _facts(g) == {"g": ["skip_proof"]}
    ), g


def test_honest_steps_are_clean(strict: LiveSession) -> None:
    for cmd in [
        "datatype col = Red | Green",  # T9: generator equations excluded
        'lemma cs: "(2::nat) + 2 = 4" by code_simp',
        'lemma pr: "(x::int) < x + 1" by presburger',
        'lemma shows t10: "True" by simp',
    ]:  # T10: named in its shows
        body = _step(strict, cmd)
        assert body["success"] is True and body["used_sorry"] is False and body["oracles"] == [], (
            cmd,
            body,
        )


def test_instances_interpretations_and_contexts_are_walked(strict: LiveSession) -> None:
    _step(strict, 'class c1 = fixes k :: \'a assumes k_ax: "k = k"')
    t1 = _step(strict, "instance nat :: c1 sorry")  # T1
    assert t1["used_sorry"] is True, t1
    _step(strict, 'locale L = fixes c :: nat assumes c_pos: "c > 0"')
    t8 = _step(strict, "interpretation one: L 1 sorry")  # T8
    assert t8["used_sorry"] is True, t8
    ctx = strict.verify_chunk('context begin\nlemma in_ctx: "False" sorry\nend').json()  # T5
    assert ctx["used_sorry"] is True and "in_ctx" in str(ctx["oracles"]), ctx
    loc = _step(strict, 'lemma (in L) loc_fact: "c \\<noteq> 0" sorry')  # T6
    assert loc["used_sorry"] is True and "loc_fact" in str(loc["oracles"]), loc


def test_a_strict_document_reports_the_walk(strict: LiveSession) -> None:
    text = (
        'theory U16_Doc2 imports Main begin\nlemma h: "False" sorry\n'
        'lemma g: "(2::nat) = 3" using h by simp\nend\n'
    )
    body = strict.document(text).json()
    assert body["used_sorry"] is True and set(_facts(body)) == {"h", "g"}, body


def test_fill_sorries_runs_in_the_strict_mode(strict: LiveSession, strict_api: Api) -> None:
    text = 'theory U16_Fill imports Main begin\nlemma t: "(1::nat) + 1 = 2"\n  sorry\nend\n'
    r = strict.post("fill_sorries", {"text": text, "timeout_s": 5, "max_total_s": 60})
    assert r.status_code == 202, r.text[:300]
    with strict_api.session(label="u16-fill-door") as other:  # the door on the fill input
        refused = other.post(
            "fill_sorries",
            {"text": text.replace("sorry", "by eval"), "timeout_s": 5, "max_total_s": 60},
        )
        assert refused.status_code == 422 and refused.json()["error"] == "strict_refused", (
            refused.text[:300]
        )


def test_permissive_refuses_nothing_new_and_flags(permissive: LiveSession) -> None:
    f = _step(permissive, 'lemma f: "False" using [[quick_and_dirty]] sorry')
    assert f["success"] is True and f["used_sorry"] is True, f
    plain = _step(permissive, 'lemma "True" by simp')  # O13: the theory now holds a sorry
    assert plain["used_sorry"] is True, plain
    g = _step(permissive, 'lemma g: "(2::nat) = 3" using f by simp')  # O10: both modes
    assert g["used_sorry"] is True and _facts(g) == {"g": ["skip_proof"]}, g


def test_permissive_unnamed_result_without_sorry_is_clean(permissive: LiveSession) -> None:
    body = _step(permissive, 'lemma "True" by simp')  # O13: no sorry in this theory
    assert body["success"] is True and body["used_sorry"] is False, body
