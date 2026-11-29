"""Theory headers are read by Isabelle (sheet 2.8): ``POST /api/v1/parse_theory_header`` answers
what the gateway's stateless call (Scala ``Thy_Parsing.header_json``: Isabelle's ``Thy_Header``)
reads, ``suggested_field`` picks the session image from Isabelle's session graph, and the LSP MCP
asks the endpoint through the client. No Isabelle backend: a fake gateway answers with the JSON
shape the gateway gives. The corpus (``tests/fixtures/header_corpus.json``) holds the real
gateway's answers; ``tests/live/test_header_corpus_live.py`` checks them against it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from server.app.errors import GatewayUnavailable, HeaderUnreadable
from server.app.main import app
from server.app.smallstep.theory_parsing import build_theory_header, read_header, suggested_field
from tests.fakes.header import GRAPH
from tests.fakes.header import sessions as _sessions

CORPUS = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "header_corpus.json").read_text(encoding="utf-8")
)
UNREADABLE = "Isabelle could not read the theory header: "


def _gateway_answer(row: Dict[str, Any]) -> str:
    """The gateway's JSON for a corpus row, rebuilt from the endpoint's recorded answer."""
    a = row["answer"]
    if row["status"] != 200:
        assert a["detail"].startswith(UNREADABLE), a
        return json.dumps({"ok": False, "error": a["detail"][len(UNREADABLE) :]})
    return json.dumps(
        {
            "ok": True,
            "name": a["theory_name"],
            "imports": a["imports"],
            "keywords": a["keywords"],
            "abbrevs": a["abbrevs"],
            "sessions": _sessions(a["imports"], GRAPH),
        }
    )


class _GatewayLife:
    def __init__(self, answers: Dict[str, str], fail: Optional[Exception] = None) -> None:
        self.answers, self.fail, self.calls = answers, fail, 0

    def read_theory_header(self, text: str) -> str:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.answers[text]


@pytest.fixture()
def client_with(monkeypatch: pytest.MonkeyPatch) -> Any:
    def make(gateway_life: _GatewayLife) -> TestClient:
        manager = type("M", (), {"gateway_life": gateway_life})()
        monkeypatch.setattr(app.state, "session_manager", manager, raising=False)
        return TestClient(app, raise_server_exceptions=False)  # no `with`: no lifespan

    return make


def test_the_corpus_holds_the_sheets_four_rows() -> None:
    by_id = {r["id"]: r for r in CORPUS}
    assert by_id["keywords"]["answer"]["imports"] == ["Main"]
    assert [k["name"] for k in by_id["keywords"]["answer"]["keywords"]] == ["foo", "bar"]
    assert by_id["comment_begin"]["answer"]["imports"] == ["Main", "HOL-Library.Multiset"]
    assert by_id["abbrevs"]["answer"]["abbrevs"] == [
        {"abbrev": "==>", "text": "\\<Longrightarrow>"}
    ]
    assert by_id["quoted_comment_open"]["status"] == 422  # Isabelle: no theory name "A(*x"


@pytest.mark.parametrize("row", CORPUS, ids=[r["id"] for r in CORPUS])
def test_the_endpoint_answers_what_isabelle_read(client_with: Any, row: Dict[str, Any]) -> None:
    life = _GatewayLife({row["text"]: _gateway_answer(row)})
    r = client_with(life).post("/api/v1/parse_theory_header", json={"text": row["text"]})
    assert (r.status_code, r.json()) == (row["status"], row["answer"]), r.text
    if row["status"] == 422:
        assert r.json()["error"] == "header_unreadable"
        assert (r.json()["state"], r.json()["retry"]) == ("unchanged", "change_input")


def test_while_the_gateway_starts_the_endpoint_answers_503_with_retry_after(
    client_with: Any,
) -> None:
    life = _GatewayLife(
        {},
        fail=GatewayUnavailable(
            "the gateway is starting or being replaced, so the header was not read"
        ),
    )
    r = client_with(life).post("/api/v1/parse_theory_header", json={"text": "theory T begin"})
    assert r.status_code == 503 and r.json()["error"] == "gateway_unavailable", r.text
    assert r.headers.get("Retry-After") and r.json()["retry"] == "after_seconds"


@pytest.mark.parametrize(
    "imports,graph,field",
    [
        ([], GRAPH, None),
        (["Main", "Complex_Main"], GRAPH, None),  # no session named
        (["HOL.Main"], GRAPH, "HOL"),
        (
            ["HOL-Number_Theory.Residues", "HOL-Computational_Algebra.Primes"],
            GRAPH,
            "HOL-Number_Theory",
        ),
        (
            ["HOL-Computational_Algebra.Primes", "HOL-Number_Theory.Residues"],
            GRAPH,
            "HOL-Number_Theory",
        ),
        (["HOL-Library.Multiset", "HOL-ex.Cartouche_Examples"], GRAPH, "HOL-ex"),
        (
            ["HOL-Library.Multiset", "HOL-Analysis.Derivative"],
            GRAPH,
            "HOL-Analysis",
        ),  # it takes in HOL-Library
        (["HOL-Cardinals.Cardinals", "HOL-Library.Multiset"], GRAPH, "HOL-Cardinals"),
        (["../Common/Base", "HOL-Library.Multiset"], GRAPH, "HOL-Library"),  # a path names none
        (["My_Project.Foo"], GRAPH, "My_Project"),  # a session the graph does not hold
        (
            ["My_Project.Foo", "HOL-Library.Multiset"],
            {**GRAPH, "My_Project": ["Pure", "HOL", "HOL-Library", "My_Project"]},
            "My_Project",
        ),
    ],
)
def test_suggested_field_follows_the_session_graph(
    imports: List[str], graph: Dict[str, List[str]], field: Optional[str]
) -> None:
    assert suggested_field(_sessions(imports, graph)) == field


def test_read_header_raises_isabelles_error() -> None:
    with pytest.raises(HeaderUnreadable) as e:
        read_header(json.dumps({"ok": False, "error": 'Bad theory name "A.B" with qualification'}))
    assert str(e.value) == UNREADABLE + 'Bad theory name "A.B" with qualification'
    assert (e.value.status, e.value.error_word) == (422, "header_unreadable")


def test_build_theory_header_quotes_qualified_imports() -> None:
    assert (
        build_theory_header("T", ["Main", "HOL-Library.Multiset"])
        == 'theory T imports Main "HOL-Library.Multiset" begin'
    )
    assert build_theory_header("T", []) == "theory T imports Main begin"


def test_mcp_header_imports_delegates() -> None:
    """The LSP MCP asks the server's header read THROUGH the HTTP endpoint
    (client.parse_theory_header), never by importing server code
    (tests/test_dependency_rules.py)."""
    from mcp_servers.lsp.pool import header_imports  # pylint: disable=import-outside-toplevel

    class _FakeClient:
        async def parse_theory_header(self, text: str) -> Dict[str, Any]:
            return {
                "theory_name": "T",
                "imports": ["Complex_Main", "HOL-Analysis.Derivative"],
                "keywords": [],
                "abbrevs": [],
                "suggested_field": "HOL-Analysis",
            }

    assert asyncio.run(header_imports(_FakeClient(), "theory T ...")) == [
        "Complex_Main",
        "HOL-Analysis.Derivative",
    ]
