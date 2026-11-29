"""Isabelle's query operations for the diagnostics and the facts (sheet 2.7 (a)).

``find_theorems`` and ``find_consts`` run as Isabelle's query operations of the same name
(Scala ``Backend_Probes.find_query``): no document edit, so a fill job does not refuse them; every
other diagnostic keeps the insertion and the refusal. The local facts are Isabelle's ``theorems``
print operation and the state its ``print_state``, passed through as Isabelle sends them; IPS's
own state query and its copy of ``Proof_Context.pretty_local_facts`` are gone from the ML.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Tuple

import pytest
from fastapi.testclient import TestClient

from server.app.main import app
from server.app.strict.diagnostic_guard import QUERY_OPERATIONS, is_query_operation
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_isolation import world  # noqa: F401  pylint: disable=unused-import

REPO = Path(__file__).resolve().parents[2]
ML = REPO / "server" / "repl" / "src" / "ml"
PROBES = (
    REPO
    / "server"
    / "repl"
    / "src"
    / "main"
    / "scala"
    / "repl"
    / "queries"
    / "backend_probes.scala"
)


def _result(output: str) -> Any:
    """A ``Repl_Result`` as Py4J hands it over: one output, no error, not timed out."""
    return SimpleNamespace(
        separated_output=lambda: SimpleNamespace(output=lambda: output, error=lambda: ""),
        messages_json=lambda: '[{"sev": "output", "text": %r}]'.replace("'", '"') % output,
        statuses_json=lambda: "[]",
        in_node=lambda: False,
        inserted=lambda: False,
        timed_out=lambda: False,
        total_output=lambda: output,
    )


@pytest.mark.parametrize(
    "command,query",
    [
        ('find_theorems (2) "_ + 0 = _"', True),
        ("  find_consts name: Suc", True),
        ("find_theorems", True),
        ("thm conjI", False),
        ("print_theorems", False),
        ("find_unused_assms", False),
        ("term x", False),
    ],
)
def test_only_isabelles_query_operations_skip_the_insertion(command: str, query: bool) -> None:
    assert QUERY_OPERATIONS == {"find_theorems", "find_consts"}
    assert is_query_operation(command) is query


def test_a_find_query_during_a_fill_job_is_not_refused(world: Any) -> None:  # noqa: F811
    sm, sess = world
    started, release = threading.Event(), threading.Event()
    calls: List[Tuple[str, str, int]] = []

    def held_hammer(*_a: Any, **_k: Any) -> Any:  # the job's step runs until released
        started.set()
        release.wait(5)
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    def find_query(command: str, budget_ms: int) -> Any:
        calls.append(("find_query", command, budget_ms))
        return _result('find_theorems\n  name: "conjI"\n\nfound 1 theorem(s):\n  HOL.conjI: ...')

    def probe_transient(command: str, budget_ms: int) -> Any:
        calls.append(("probe_transient", command, budget_ms))
        return _result("inserted")

    sess.backend.raw.find_query = find_query
    sess.backend.raw.probe_transient = probe_transient
    sess.fill_queries.sledgehammer_at_command = held_hammer  # type: ignore[method-assign]
    with TestClient(app, raise_server_exceptions=False) as client:
        a = tir._acquire(client)  # pylint: disable=protected-access
        sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
        r = client.post(
            f"/api/v1/sessions/{sid}/fill_sorries",
            json={"text": tir.A_TEXT, "try0_s": 0, "nitpick_s": 0, "split": False},
            headers=h,
        )
        assert r.status_code == 202, r.text
        assert started.wait(5)
        thm = client.post(
            f"/api/v1/sessions/{sid}/diagnostic", json={"command": "thm conjI"}, headers=h
        )
        timer = threading.Timer(0.3, release.set)  # the step ends; the query takes the lock
        timer.start()
        try:
            find = client.post(
                f"/api/v1/sessions/{sid}/diagnostic",
                json={"command": "find_theorems name: conjI", "timeout": 30},
                headers=h,
            )
        finally:
            release.set()
            timer.cancel()
    assert thm.status_code == 409 and thm.json()["error"] == "fill_in_flight", thm.text
    assert find.status_code == 200, find.text
    body = find.json()
    assert body["success"] is True and "found 1 theorem(s)" in body["output"], body
    assert calls == [("find_query", "find_theorems name: conjI", 30000)], calls


def test_the_facts_and_the_state_are_isabelles_own_operations() -> None:
    probes = PROBES.read_text(encoding="utf-8")
    assert 'state_query("print_operation_query", List("theorems")' in probes
    assert 'state_query("print_state_query", Nil' in probes
    ml = "\n".join(p.read_text(encoding="utf-8") for p in sorted(ML.glob("*.ML")))
    registered = set(re.findall(r'Query_Operation\.register \{name = "([a-z_]+)"', ml))
    assert not registered & {"isabelle_pool_server_local_facts", "isabelle_pool_server_state"}
    assert "pretty_local_facts" not in ml and "pretty_state" not in ml


def test_isabelles_one_block_of_local_facts_is_passed_as_it_came(world: Any) -> None:  # noqa: F811
    _sm, sess = world
    block = "local facts:\n  ??.<unnamed>: x = 1\n  a: x = 1"
    sess.backend.raw.local_facts = lambda: [block]
    with TestClient(app, raise_server_exceptions=False) as client:
        a = tir._acquire(client)  # pylint: disable=protected-access
        r = client.get(
            f"/api/v1/sessions/{a['session_id']}/facts/local", headers={"X-Lease-Id": a["lease_id"]}
        )
    assert r.status_code == 200 and r.json() == {"facts": [block], "count": 1}, r.text
