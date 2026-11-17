"""The round-3 review's strict-mode holes (REVIEW_IMPL_ROUND3.md; fix round V2-V5), live.

- IR-18: a name Isabelle reads as empty (`lemma "":`, `shows "":`, `"" [simp]:`) passed the
  unnamed-goal door, so a result resting on `sorry` read as genuinely proved (strict), and O13
  missed it (permissive). Unnamedness is now read with Isabelle's own statement parser.
- IR-39: the goal commands are the keyword kind `thy_goal_stmt`, not a list of ours.
- IR-21, IR-22: a failed proof made the oracle walk raise, so the door's findings were lost (a
  strict document kept `by eval`) and an honest failure read as `probe_failed` with a Java
  trace (strict) or `used_sorry: true` (permissive). A failed proof is now a row.
- IR-19, O15 (a): a malformed step stayed, and the door lexed the next step alone while PIDE
  lexed it after the open comment, so a hidden unnamed claim passed. A failed strict step is
  now rolled back by the backend, and the door after the step reads PIDE's own commands.
- IR-24: a step that closed a string an earlier failed step left open answered success.
- V5 (owner Q1, "Reset on all three"): a strict document keeps Isabelle's errors and is reset
  on anything the guard refuses or cannot vouch for, a timed-out load included (it ran
  unchecked before: reviewer B's c5); the fill input honours the verdict (f1).
"""

from __future__ import annotations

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


# The strict big-step case of IR-18 is in test_s3f_strict_bigstep_live.py (CHEATS): that
# module opens no session, so big-step's memory gate admits it (here it was refused 503).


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
    assert ("lemma f1" in _source(s)) is (mode == "permissive")  # O15 (a): strict rolls back


def test_ir22_a_fact_on_an_earlier_failed_proof_is_flagged_permissive(permissive: LiveSession) -> None:
    assert _step(permissive, FAILING)["success"] is False  # kept: permissive keeps failed steps
    g = _step(permissive, 'lemma g: "(2::nat) = 3" using f1 by simp')
    print("\npermissive g using failed f1 ->", {k: g.get(k) for k in ("success", "used_sorry", "error")})
    assert g["used_sorry"] is True, g  # not genuinely proved


OPEN_COMMENT = 'lemma foo: "True" by simp (*'
CLOSING = '" *) lemma "(2::nat) = 6" using h by simp (* " *)'


def test_ir19_a_malformed_step_is_rolled_back_and_cannot_hide_a_claim_strict(strict: LiveSession) -> None:
    assert _step(strict, H)["used_sorry"] is True
    before = _source(strict)
    s5 = _step(strict, OPEN_COMMENT)
    print("\nstrict S5 ->", {k: s5.get(k) for k in ("success", "error")})
    assert s5["success"] is False and _source(strict) == before  # rolled back (O15 (a))
    r = strict.post("commands", {"command": CLOSING, "timeout": 60})
    print("strict S6 ->", r.status_code, r.text[:200])
    body = r.json()
    assert r.status_code == 422 or (body["success"] is False), r.text[:300]
    assert _source(strict) == before


def test_ir19_the_door_after_reads_pides_spans_behind_a_malformed_document_tail(strict: LiveSession) -> None:
    doc = strict.document(f"theory R3R_Tail imports Main begin\n{H}\n{OPEN_COMMENT}", report=True)
    print("\nstrict document with an open comment ->", doc.status_code, doc.text[:160])
    assert doc.status_code == 200 and doc.json()["success"] is False  # Isabelle's error stays
    before = _source(strict)
    r = strict.post("commands", {"command": CLOSING, "timeout": 60})
    print("strict closing step ->", r.status_code, r.text[:200])
    if r.status_code == 422:  # the door after the step (V4)
        assert r.json()["error"] == "strict_refused" and "unnamed" in " ".join(r.json()["findings"])
    else:  # since W4 the step fails first: it continues the open comment (IR-40)
        assert r.status_code == 200 and r.json()["success"] is False, r.text[:300]
        assert "continues an unclosed" in (r.json().get("error") or ""), r.text[:300]
    assert _source(strict) == before  # rolled back


def test_ir24_a_step_that_closes_an_open_string_fails_permissive(permissive: LiveSession) -> None:
    first = _step(permissive, 'lemma s1: "True \\<and>')
    assert first["success"] is False  # Malformed; kept (permissive)
    second = _step(permissive, '(1::nat)"')
    print("\npermissive straddling step ->", {k: second.get(k) for k in ("success", "error")})
    assert second["success"] is False, second


SLOW = "datatype big = " + " | ".join(f"C{i}" for i in range(80))


def test_v5_a_timed_out_strict_load_is_reset(strict: LiveSession) -> None:
    base = "theory R3R_Slow imports Main begin\nlemma a: \"True\" by simp\n"
    assert strict.document(base + "end\n").json()["success"] is True
    r = strict.document(base + SLOW + "\nend\n", timeout=1)  # the incremental (sync) path
    body = r.json()
    print("\nstrict timed-out load ->", r.status_code, {k: body.get(k) for k in ("success", "error")})
    assert r.status_code == 200 and body["success"] is False, body
    assert "timeout" in (body.get("error") or ""), body
    assert "datatype big" not in _source(strict)  # reset: no unchecked run is kept


def test_v5_a_fill_input_with_eval_and_a_failing_proof_is_refused_strict(strict: LiveSession) -> None:
    text = ('theory R3R_Fill imports Main begin\nlemma e: "(2::nat) + 2 = 4" by eval\n'
            f'{FAILING}\nlemma s: "True" sorry\nend\n')
    r = strict.post("fill_sorries", {"text": text})
    print("\nstrict fill input ->", r.status_code, r.text[:200])
    assert r.status_code == 422 and r.json()["error"] == "strict_refused", r.text[:300]
    assert "by eval" not in _source(strict)
