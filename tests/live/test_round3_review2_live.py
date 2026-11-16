"""The round-3 fix round's review (REVIEW_IMPL_ROUND3_ROUND2.md; fix round W1-W9), live.

- IR-41: a strict `PUT …/document` with `report: false` (the API default) was emptied on any
  Isabelle error, since V4 passed the strict rollback flag to every `Session.step`. A strict
  document keeps Isabelle's own errors (O15, owner Q1).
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
