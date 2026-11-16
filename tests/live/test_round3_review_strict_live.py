"""The round-3 review's strict-mode holes (REVIEW_IMPL_ROUND3.md; fix round V2-V5), live.

- IR-18: a name Isabelle reads as empty (`lemma "":`, `shows "":`, `"" [simp]:`) passed the
  unnamed-goal door, so a result resting on `sorry` read as genuinely proved (strict), and O13
  missed it (permissive). Unnamedness is now read with Isabelle's own statement parser.
- IR-39: the goal commands are the keyword kind `thy_goal_stmt`, not a list of ours.
- IR-21, IR-22: a failed proof made the oracle walk raise, so the door's findings were lost (a
  strict document kept `by eval`) and an honest failure read as `probe_failed` with a Java
  trace (strict) or `used_sorry: true` (permissive). A failed proof is now a row.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Iterator

import pytest

from .support import MAIN_URL, Api, LiveSession

EMPTY = {
    "empty_head": 'lemma "": "(2::nat) = 3" using h by simp',
    "empty_shows": 'lemma shows "": "(2::nat) = 4" using h by simp',
    "empty_with_attribute": 'lemma "" [simp]: "(2::nat) = 11" using h by simp',
}
UNNAMED_GOALS = {  # every thy_goal_stmt keyword of Pure, unnamed
    "theorem": 'theorem "True" by simp',
    "corollary": 'corollary "True" by simp',
    "proposition": 'proposition "True" by simp',
    "schematic_goal": 'schematic_goal "?x = (1::nat)" by (rule refl)',
}
H = 'lemma h: "False" sorry'


@pytest.fixture
def strict(strict_api: Api) -> Iterator[LiveSession]:
    with strict_api.session(label="r3r-strict") as s:
        s.enter("R3R_Strict")
        yield s


@pytest.fixture
def permissive() -> Iterator[LiveSession]:
    api = Api(MAIN_URL)
    if api.http.get("/").json().get("ml_mode") != "permissive":
        pytest.skip("the main server is not permissive")
    with api.session(label="r3r-permissive") as s:
        s.enter("R3R_Permissive")
        yield s
    api.close()


def _step(s: LiveSession, cmd: str) -> Dict[str, Any]:
    r = s.post("commands", {"command": cmd, "timeout": 60})
    assert r.status_code == 200, r.text[:400]
    return r.json()


@pytest.mark.parametrize("case", sorted(EMPTY))
def test_ir18_an_empty_name_is_unnamed_strict(strict: LiveSession, case: str) -> None:
    assert _step(strict, H)["used_sorry"] is True
    step = strict.post("commands", {"command": EMPTY[case], "timeout": 60})
    print(f"\nstrict step {case} ->", step.status_code, step.text[:200])
    assert step.status_code == 422 and step.json()["error"] == "strict_refused", step.text[:300]
    chunk = strict.verify_chunk(EMPTY[case])
    print(f"strict chunk {case} ->", chunk.status_code, chunk.text[:200])
    assert chunk.status_code == 422, chunk.text[:300]
    doc = strict.document(f"theory R3R_Doc imports Main begin\n{H}\n{EMPTY[case]}\nend\n")
    assert doc.status_code == 422 and doc.json()["error"] == "strict_refused", doc.text[:300]


@pytest.mark.parametrize("case", sorted(EMPTY))
def test_ir18_an_empty_name_reads_the_sorry_state_permissive(permissive: LiveSession,
                                                             case: str) -> None:
    assert _step(permissive, H)["used_sorry"] is True
    body = _step(permissive, EMPTY[case])
    print(f"\npermissive {case} ->", {k: body.get(k) for k in ("success", "used_sorry", "oracles")})
    assert body["success"] is True and body["used_sorry"] is True, body  # O13


def test_ir18_named_forms_still_pass_strict(strict: LiveSession) -> None:
    assert _step(strict, H)["used_sorry"] is True
    n1 = _step(strict, 'lemma n1: "(2::nat) = 5" using h by simp')
    assert n1["success"] is True and n1["used_sorry"] is True, n1
    for cmd in ['lemma shows t10: "True" by simp', 'lemma n2 [simp]: "True" by simp',
                'lemma shows "True" and t11: "True" by simp_all',
                'locale L = fixes c :: nat assumes c_pos: "c > 0"',
                'lemma (in L) c_ne: "c \\<noteq> 0" using c_pos by simp']:
        body = _step(strict, cmd)
        assert body["success"] is True and body["used_sorry"] is False, (cmd, body)


@pytest.mark.parametrize("case", sorted(UNNAMED_GOALS))
def test_ir39_every_goal_keyword_is_checked_strict(strict: LiveSession, case: str) -> None:
    r = strict.post("commands", {"command": UNNAMED_GOALS[case], "timeout": 60})
    assert r.status_code == 422 and r.json()["error"] == "strict_refused", r.text[:300]


def _big_step(api: Api, name: str, text: str) -> Any:
    """Big-step, waiting out the memory gate (503 while both servers hold sessions)."""
    for _ in range(6):
        r = api.http.post("/api/v1/sessions/bigstep", timeout=900, json={
            "theory_name": name, "theory": text, "field": "HOL"})
        if r.status_code != 503:
            return r
        time.sleep(float(r.headers.get("Retry-After") or 15))
    return r


def test_ir18_big_step_refuses_an_empty_name_strict(strict_api: Api) -> None:
    text = 'theory R3R_Big imports Main begin\nlemma "": "(2::nat) + 2 = 4" by simp\nend\n'
    r = _big_step(strict_api, "R3R_Big", text)
    body = r.json()
    print("\nstrict big-step empty name ->", r.status_code, (body.get("error") or "")[:300])
    assert body.get("theory_verified") is False and "unnamed" in (body.get("error") or ""), body


FAILING = 'lemma f1: "False" by simp'


def _source(s: LiveSession) -> str:
    return str(s.get("source").json().get("source", ""))


def test_ir21_a_document_with_eval_and_a_failing_proof_is_refused_strict(strict: LiveSession) -> None:
    text = ('theory R3R_D imports Main begin\nlemma e1: "(2::nat) + 2 = 4" by eval\n'
            f'{FAILING}\nend\n')
    doc = strict.document(text)
    print("\nstrict eval + failing document ->", doc.status_code, doc.text[:200])
    assert doc.status_code == 422 and doc.json()["error"] == "strict_refused", doc.text[:300]
    assert "by eval" not in _source(strict)  # reset


@pytest.mark.parametrize("mode", ["strict", "permissive"])
def test_ir22_an_honest_failing_step_reports_isabelles_error(request: pytest.FixtureRequest,
                                                             mode: str) -> None:
    s = request.getfixturevalue(mode)
    body = _step(s, FAILING)
    print(f"\n{mode} honest failing step ->",
          {k: body.get(k) for k in ("success", "used_sorry", "error_kind")}, (body.get("error") or "")[:120])
    assert body["success"] is False and body["error_kind"] is None, body
    assert "Failed to apply initial proof method" in (body.get("error") or ""), body
    assert "oracle walk failed" not in (body.get("error") or "") and body["used_sorry"] is False


def test_ir22_a_fact_on_an_earlier_failed_proof_is_flagged_permissive(permissive: LiveSession) -> None:
    assert _step(permissive, FAILING)["success"] is False  # kept: permissive keeps failed steps
    g = _step(permissive, 'lemma g: "(2::nat) = 3" using f1 by simp')
    print("\npermissive g using failed f1 ->", {k: g.get(k) for k in ("success", "used_sorry", "error")})
    assert g["used_sorry"] is True, g  # not genuinely proved
