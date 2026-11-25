"""IR-33 (round 3 review; fix round V9): every read's Python wait now covers the JVM's two
fixed snapshot waits before its budget starts, and an explicit timeout can lengthen a read's
wait but never shorten it below the budget wait (`get_proof_state`'s 30 s undercut it)."""

from __future__ import annotations

import re
from pathlib import Path

from server.app.gateway import backend_waits as bw

REPO = Path(__file__).resolve().parents[1]


def test_the_snapshot_wait_mirrors_the_scala_constant() -> None:
    scala = (REPO / "server/repl/src/main/scala/repl/document/document_utils.scala").read_text()
    ms = int(re.search(r"UNBUDGETED_SNAPSHOT_MS = (\d+)L", scala).group(1))  # type: ignore[union-attr]
    assert bw.SNAPSHOT_WAIT_S == ms / 1000


def test_a_read_waits_for_its_budget_and_two_snapshots() -> None:
    budget = bw.jvm_budgets_s()["subgoals"] or bw.probe_budget_s()
    assert bw.budget_wait_s("subgoals") >= budget + 2 * bw.SNAPSHOT_WAIT_S
    assert bw.probe_wait_s() >= bw.probe_budget_s() + 2 * bw.SNAPSHOT_WAIT_S


def test_an_explicit_timeout_is_a_floor() -> None:
    wait = bw.budget_wait_s("subgoals")
    assert bw.read_wait_s(None, "subgoals") == wait
    assert bw.read_wait_s(30.0, "subgoals") == max(30.0, wait)
    assert bw.read_wait_s(wait + 100, "subgoals") == wait + 100


def test_no_getter_lets_a_smaller_timeout_undercut_its_budget() -> None:
    src = (REPO / "server/app/smallstep/session.py").read_text()
    assert "timeout or budget_wait_s" not in src
