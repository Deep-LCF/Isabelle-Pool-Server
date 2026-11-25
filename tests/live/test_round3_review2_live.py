"""The round-3 fix round's review (REVIEW_IMPL_ROUND3_ROUND2.md; fix round W1-W9), live.

- IR-41: a strict `PUT …/document` with `report: false` (the API default) was emptied on any
  Isabelle error, since V4 passed the strict rollback flag to every `Session.step`. A strict
  document keeps Isabelle's own errors (O15, owner Q1).
- IR-40 (O21): a step whose text PIDE read as the rest of an earlier open comment answered
  success for a claim that never ran. A step must start at a token boundary as PIDE reads the
  node: otherwise it fails with a plain message; strict rolls it back, permissive keeps it.
- IR-60 (REVIEW_IMPL_ROUND3_ROUND3.md): a permissive step the backend did not keep (a timeout,
  a step after `end`) answered the previous step's `used_sorry`.
"""

from __future__ import annotations

from typing import Any, Dict, Iterator

import pytest

from .support import MAIN_URL, Api, LiveSession

FAILING_DOC = ('theory R3W_Doc imports Main begin\nlemma ok: "True" by simp\n'
               'lemma z: "False" by simp\nlemma ok2: "True" by simp\nend\n')


@pytest.fixture
def strict(strict_api: Api) -> Iterator[LiveSession]:
    with strict_api.session(label="r3w-strict") as s:
        yield s


@pytest.fixture
def permissive() -> Iterator[LiveSession]:
    api = Api(MAIN_URL)
    if api.http.get("/").json().get("ml_mode") != "permissive":
        pytest.skip("the main server is not permissive")
    with api.session(label="r3w-permissive") as s:
        yield s
    api.close()


def _source(s: LiveSession) -> str:
    r = s.get("source")
    assert r.status_code == 200, r.text[:300]
    return str(r.json().get("source", ""))


@pytest.mark.parametrize("report", [False, True])
def test_ir41_a_strict_document_keeps_isabelles_error(strict: LiveSession, report: bool) -> None:
    r = strict.document(FAILING_DOC, timeout=60, report=report)
    print(f"\nstrict report={report} ->", r.status_code, r.text[:300])
    assert r.status_code == 200, r.text[:300]
    body: Dict[str, Any] = r.json()
    assert body["success"] is False
    assert "rolled back" not in (body.get("error") or ""), body.get("error")
    assert "lemma ok2" in _source(strict)  # the text stays, with Isabelle's error


def test_ir41_permissive_control(permissive: LiveSession) -> None:
    r = permissive.document(FAILING_DOC, timeout=60, report=False)
    assert r.status_code == 200 and r.json()["success"] is False, r.text[:300]
    assert "lemma ok2" in _source(permissive)


TAIL = ('theory R3W_Tail imports Main begin\nlemma d1: "True" by simp\n'
        'lemma foo: "True" by simp (*')
OPEN = 'lemma foo: "True" by simp (*'
Z = 'lemma z: "(2::nat) = 3" by simp *)'
Z_OK6 = 'lemma z: "(2::nat) = 3" by simp *) lemma ok6: "True" by simp'
CONTINUES = "continues an unclosed"


def _step(s: LiveSession, cmd: str) -> Dict[str, Any]:
    r = s.post("commands", {"command": cmd, "timeout": 60})
    assert r.status_code == 200, r.text[:400]
    return dict(r.json())


def _exists(s: LiveSession, fact: str) -> bool:
    return bool(_step(s, f"thm {fact}")["success"])


@pytest.mark.parametrize("text", [Z, Z_OK6], ids=["claim", "claim_then_ok6"])
def test_ir40_a_step_inside_an_open_comment_fails_strict(strict: LiveSession, text: str) -> None:
    strict.enter("R3W_Tail")
    doc = strict.document(TAIL, timeout=60)
    assert doc.status_code == 200 and doc.json()["success"] is False  # Isabelle's error stays
    before = _source(strict)
    r = strict.post("commands", {"command": text, "timeout": 60})
    print("\nstrict ->", r.status_code, r.text[:300])
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["success"] is False and CONTINUES in (body.get("error") or ""), body
    assert _source(strict) == before  # rolled back (O15 (a))


def test_ir40_a_step_inside_an_open_comment_fails_permissive(permissive: LiveSession) -> None:
    permissive.enter("R3W_TailP")
    assert _step(permissive, OPEN)["success"] is False  # Malformed; kept (permissive)
    body = _step(permissive, Z)
    print("\npermissive ->", {k: body.get(k) for k in ("success", "error")})
    assert body["success"] is False and CONTINUES in (body.get("error") or ""), body
    assert Z in _source(permissive)  # kept, as Isabelle reads it (O21)
    assert not _exists(permissive, "z")


@pytest.mark.parametrize("text", ["\n\nlemma c1: True by simp", "   lemma c2: True by simp",
                                  "(* only a comment *)", 'text \\<open>a cartouche\\<close>'],
                         ids=["blank_lines", "leading_spaces", "comment", "cartouche"])
def test_ir40_steps_at_a_token_boundary_still_pass(strict: LiveSession, text: str) -> None:
    strict.enter("R3W_Bound")
    assert _step(strict, 'lemma b0: "True" by simp')["success"] is True
    body = _step(strict, text)
    assert body["success"] is True, body


def test_ir40_a_chunk_inside_an_open_comment_says_why(permissive: LiveSession) -> None:
    permissive.enter("R3W_TailC")
    assert _step(permissive, OPEN)["success"] is False
    before = _source(permissive)
    r = permissive.verify_chunk(Z)
    body = r.json()
    print("\npermissive chunk ->", r.status_code, {k: body.get(k) for k in ("success", "error")})
    assert r.status_code == 200 and body["success"] is False, body
    assert CONTINUES in (body.get("error") or ""), body
    assert _source(permissive) == before  # a failed chunk is discarded in both modes


@pytest.mark.parametrize("text", ['lemma "(2::nat) = 3" sorry\nlemma y: "False" by simp',
                                  'lemma o1: "False" oops\nlemma y2: "False" by simp'],
                         ids=["sorry", "oops"])
def test_ir45_a_failed_permissive_step_keeps_its_flags(permissive: LiveSession, text: str) -> None:
    permissive.enter("R3W_Flags")
    body = _step(permissive, text)
    print("\npermissive failed step ->", {k: body.get(k) for k in ("success", "used_sorry")})
    assert body["success"] is False and body["used_sorry"] is True, body


FAILED_DOC = ('theory R3W_Failed imports Main begin\nlemma f1: "False" by simp\n'
              'lemma ok: "True" by simp\n')


def test_ir44_a_fact_on_a_failed_proof_says_why_permissive(permissive: LiveSession) -> None:
    assert permissive.document(FAILED_DOC, timeout=60).json()["success"] is False  # kept
    body = _step(permissive, 'lemma g: "(2::nat) = 3" using f1 by simp')
    print("\npermissive g ->", {k: body.get(k) for k in ("success", "used_sorry", "failed_proofs")})
    assert body["success"] is True and body["used_sorry"] is True, body
    rows = body["failed_proofs"]
    assert [r["fact"] for r in rows] == ["g"] and "⌂" not in rows[0]["error"], rows
    honest = _step(permissive, 'lemma h: "(2::nat) + 2 = 4" by simp')
    assert honest["used_sorry"] is False and honest["failed_proofs"] == [], honest


SORRY_A = 'lemma a: "True" sorry'
SLEEPS = 'lemma b: "True" by (sleep 8)'  # Pure's delay method: a timeout without ML


def test_ir60_a_timed_out_step_after_a_sorry_has_no_flags(permissive: LiveSession) -> None:
    permissive.enter("R3W_Sleep")
    assert _step(permissive, SORRY_A)["used_sorry"] is True
    r = permissive.post("commands", {"command": SLEEPS, "timeout": 2})
    body = r.json()
    print("\npermissive timeout ->", {k: body.get(k) for k in ("success", "used_sorry", "error")})
    assert r.status_code == 200 and body["success"] is False, body
    assert "rolled back" in (body.get("error") or ""), body
    assert body["used_sorry"] is False, body  # the previous step's sorry is not this step's


def test_ir60_a_step_after_end_has_no_flags(permissive: LiveSession) -> None:
    doc = ('theory R3W_End imports Main begin\n' + SORRY_A + '\nend\n')
    assert permissive.document(doc, timeout=60).status_code == 200
    body = _step(permissive, 'lemma c: "True" by simp')
    print("\npermissive after end ->", {k: body.get(k) for k in ("success", "used_sorry", "error")})
    assert body["success"] is False and "theory already ended" in (body.get("error") or ""), body
    assert body["used_sorry"] is False, body


def test_ir60_strict_control(strict: LiveSession) -> None:
    strict.enter("R3W_SleepS")
    assert _step(strict, SORRY_A)["used_sorry"] is True
    body = strict.post("commands", {"command": SLEEPS, "timeout": 2}).json()
    assert body["success"] is False and body["used_sorry"] is False, body


def test_ir44_the_strict_refusal_has_no_here_symbol(strict: LiveSession) -> None:
    assert strict.document(FAILED_DOC.replace("R3W_Failed", "R3W_FailedS"),
                           timeout=60).json()["success"] is False
    r = strict.post("commands", {"command": 'lemma g: "(2::nat) = 3" using f1 by simp',
                                 "timeout": 60})
    body = r.json()
    assert body["success"] is False and "rests on a proof that failed" in body["error"], body
    assert "⌂" not in body["error"] and [x["fact"] for x in body["failed_proofs"]] == ["g"]
