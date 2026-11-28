"""IR-32 (round 3 review; SRV-30 reopened; fix round V10): the wait table is tied to the code
and to the backend Protocol (IR-54: every Protocol method has a row or a NOT_CALLED entry).
Every backend method the server calls (read from the source:
any ``….raw.<method>`` attribute) has a row of ``WAITS`` through ``ROW_OF_METHOD``; every
mapped method is a method of the Protocol; every row has a budget. Before, five calls had no
row and the coverage test compared the table with itself."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Set

from server.app.gateway import backend_waits as bw

from tests.test_backend_protocol_drift import PROTOCOL_FILE, protocol_methods

SERVER = Path(__file__).resolve().parents[1] / "server" / "app"


def _is_raw(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "raw"


def _called_backend_methods() -> Set[str]:
    """``….raw.<m>`` attributes, and ``<alias>.<m>`` where ``alias = ….raw`` in the same
    function (a file can also name an unrelated variable ``raw``)."""
    called: Set[str] = set()
    for path in SERVER.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and _is_raw(node.value):
                called.add(node.attr)
        for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            aliases = {t.id for n in ast.walk(fn) if isinstance(n, ast.Assign) and _is_raw(n.value)
                       for t in n.targets if isinstance(t, ast.Name)}
            called |= {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)
                       and isinstance(n.value, ast.Name) and n.value.id in aliases}
    return called


def test_every_called_backend_method_has_a_row() -> None:
    called = _called_backend_methods()
    assert called, "the scan found no backend call"
    missing = sorted(called - set(bw.ROW_OF_METHOD))
    assert not missing, f"backend calls without a WAITS row: {missing}"


def test_every_mapped_method_is_a_protocol_method_with_a_row_and_a_budget() -> None:
    protocol = set(protocol_methods(PROTOCOL_FILE.read_text(encoding="utf-8"), "ReplBackend"))
    assert not sorted(set(bw.ROW_OF_METHOD) - protocol), sorted(set(bw.ROW_OF_METHOD) - protocol)
    assert set(bw.ROW_OF_METHOD.values()) <= set(bw.WAITS)
    assert set(bw.BUDGET_OF.values()) <= set(bw.jvm_budgets_s())


def test_every_protocol_method_has_a_row_or_is_marked_not_called() -> None:
    """IR-54: the scan misses some spellings of a call, so the Protocol itself is the list:
    each method has a WAITS row or a NOT_CALLED entry with its reason, never both."""
    protocol = set(protocol_methods(PROTOCOL_FILE.read_text(encoding="utf-8"), "ReplBackend"))
    rows, not_called = set(bw.ROW_OF_METHOD), set(bw.NOT_CALLED)
    assert not rows & not_called, sorted(rows & not_called)
    assert protocol == rows | not_called, (sorted(protocol - rows - not_called),
                                           sorted((rows | not_called) - protocol))
    assert not not_called & _called_backend_methods()  # marked "not called", yet called
    assert all(why.strip() for why in bw.NOT_CALLED.values())


def test_sledgehammer_and_the_fill_probe_have_budgets_of_their_own() -> None:
    budgets = bw.jvm_budgets_s()  # before: both read the request cap's report-call budget
    assert bw.BUDGET_OF["sledgehammer"] == "sledgehammer" and bw.BUDGET_OF["fill"] == "fill_probe"
    assert budgets["sledgehammer"] == 300 + 150  # Timeouts.SLEDGEHAMMER_MAX_S + its grace
    assert budgets["fill_probe"] == 60 * 4 + 120 + 45
    assert bw.derived_read_timeout_s() > max(b for b in budgets.values() if b is not None)
