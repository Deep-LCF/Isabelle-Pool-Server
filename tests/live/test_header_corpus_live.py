"""Live: theory headers are read by Isabelle in the gateway (sheet 2.8). Every header of the corpus
(``tests/fixtures/header_corpus.json``, recorded from this gateway) gets the recorded answer
from ``POST /api/v1/parse_theory_header``: Isabelle's name, imports, keywords and abbrevs, the
session image chosen on Isabelle's real session graph, or Isabelle's error (422
``header_unreadable``). A full-file document load whose header Isabelle cannot read answers the
same refusal, before anything runs. Light: the main server, no session for the corpus, one for
the load.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from .support import Api

CORPUS = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "header_corpus.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("row", CORPUS, ids=[r["id"] for r in CORPUS])
def test_the_gateway_reads_each_header_as_recorded(api: Api, row: Dict[str, Any]) -> None:
    r = api.http.post("/api/v1/parse_theory_header", json={"text": row["text"]})
    assert (r.status_code, r.json()) == (row["status"], row["answer"]), r.text


def test_the_session_graph_chooses_the_image(api: Api) -> None:
    """Isabelle2026's graph: HOL-Number_Theory is built on HOL-Computational_Algebra, so it
    covers it; HOL-Analysis is built on HOL alone, so with HOL-Library the first named wins."""

    def field(text: str) -> Any:
        return api.http.post("/api/v1/parse_theory_header", json={"text": text}).json()[
            "suggested_field"
        ]

    assert (
        field(
            'theory A imports "HOL-Computational_Algebra.Primes" "HOL-Number_Theory.Residues" begin'
        )
        == "HOL-Number_Theory"
    )
    assert (
        field('theory B imports "HOL-Analysis.Derivative" "HOL-Library.Multiset" begin')
        == "HOL-Analysis"
    )


def test_a_load_whose_header_isabelle_cannot_read_runs_nothing(api: Api) -> None:
    with api.session(["Main"]) as s:
        r = s.document("theory Doc_Bad imports Main\nlemma a: True by simp\n", timeout=60)
        body = r.json()
        assert r.status_code == 422 and body["error"] == "header_unreadable", r.text
        assert (body["state"], body["retry"]) == ("unchanged", "change_input"), body
        assert 'keyword "begin" expected' in body["detail"], body
        assert s.get("source").json()["source"] == "", s.get("source").text  # nothing ran
