"""The fill check's known limits, one list (``client/fill_limits.py``): the client's docs point to it
and keep no copy, the LSP tool's description is generated from it, and no other copy exists."""

from __future__ import annotations

import ast
import inspect
import pathlib
from typing import List

import pytest

from client.execution import ExecutionMixin


# A7 of the replacement round (``BUILDER_BRIEF_ROUND2_FIXES6.md`` §2; CONTRACT §5; re-audit
# REC7-1): one known-limits list, generated.
#
# ``client/fill_limits.py`` holds ``FILL_CHECK_LIMITS``, Isabelle's own blind spots under design
# (A), short: (i) a proof that failed cannot be read (a row reads ``error``, "could not be read", a
# lemma ``cannot_be_read``); (ii) a ``sorry`` that an ``obtain``, ``consider``, case-premise or
# ``subgoal``-premise assumption carries shows only at the lemma (the row is proved, as Isabelle
# accepts the step); (iii) a ``sorry`` no stored result uses has no record (the lemma reads
# ``rests_on_sorry`` from its text). The LSP's ``isabelle_fill_sorries`` description is generated
# from it at import, before the tool is registered; no other copy of the list exists under
# ``mcp_servers/``. The client package stays httpx-only. Fakes only: no server.

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _limits():
    from client import fill_limits  # pylint: disable=import-outside-toplevel

    return fill_limits


def test_a7_the_list_holds_the_four_blind_spots():
    limits = _limits().FILL_CHECK_LIMITS
    assert isinstance(limits, tuple) and len(limits) == 4
    assert all(isinstance(s, str) and s.strip() for s in limits)
    failed, assumption, unused, unnamed = (_flat(s) for s in limits)
    assert "failed" in failed and "could not be read" in failed and "`cannot_be_read`" in failed
    for word in ("`obtain`", "`consider`", "case", "`subgoal`", "proved", "lemma"):
        assert word in assumption, word
    assert "no record" in unused and "`rests_on_sorry`" in unused and "text" in unused
    assert "unnamed" in unnamed and "`cannot_be_read`" in unnamed  # Isabelle stores no fact for it


def test_a7_the_client_module_imports_nothing_of_the_repo():
    """The client stays httpx-only (``tests/test_dependency_rules.py``); this module needs no
    import beyond the standard library's typing."""
    tree = ast.parse((ROOT / "client" / "fill_limits.py").read_text(encoding="utf-8"))
    roots = {
        (n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
    }
    roots |= {
        a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    assert roots <= {"__future__", "typing"}, roots


def test_a7_the_rendered_list_numbers_every_item():
    fl = _limits()
    text = fl.limits_text()
    for i, item in enumerate(fl.FILL_CHECK_LIMITS, 1):
        assert f"({i}) {item}" in text
    assert text.startswith("Known limits")


def _fill_doc() -> str:
    pytest.importorskip("mcp")
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel

    return _flat(fill_tools.isabelle_fill_sorries.__doc__ or "")


def test_a7_the_fill_docstring_is_generated_from_the_list():
    assert _flat(_limits().limits_text()) in _fill_doc()


def test_a7_the_registered_tool_description_holds_the_list():
    """Generated before the tool is registered: the description the agent reads holds it."""
    pytest.importorskip("mcp")
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    tools = {t.name: t for t in lsp_app.mcp._tool_manager.list_tools()}  # pylint: disable=protected-access
    assert _flat(_limits().limits_text()) in _flat(tools["isabelle_fill_sorries"].description or "")


def _mcp_files() -> List[pathlib.Path]:
    return [
        p
        for p in sorted((ROOT / "mcp_servers").rglob("*"))
        if p.suffix in (".py", ".md") and "__pycache__" not in p.parts
    ]


def test_a7_no_other_copy_of_the_list_exists_under_mcp_servers():
    """No file under ``mcp_servers/`` holds a limit's text or a known-limits list of its own:
    the one list is the client's, and the description is generated from it (REC7-1)."""
    found = []
    for path in _mcp_files():
        text = _flat(path.read_text(encoding="utf-8"))
        found += [
            f"{path.relative_to(ROOT)}: item {i}"
            for i, item in enumerate(_limits().FILL_CHECK_LIMITS, 1)
            if _flat(item) in text
        ]
        if "Known limits" in text:
            found.append(f"{path.relative_to(ROOT)}: a 'Known limits' list")
    assert not found, found


def test_a7_the_lsp_readme_points_to_the_one_list():
    readme = (ROOT / "mcp_servers" / "lsp" / "README.md").read_text(encoding="utf-8")
    assert "client/fill_limits.py" in readme and "FILL_CHECK_LIMITS" in readme


# Fifth fix round A1 (SORRY6-2), as the replacement round left it: the client's fill docs point to
# the one known-limits list (``client.fill_limits``, CONTRACT §5) and keep no copy. The fifth round's
# record tests of SORRY6-1 went with the old harness record (round 2 fixes6 A6): under design A a
# failed proof reads "could not be read" on a row and ``cannot_be_read`` on a lemma, as Isabelle
# shows it.


def test_sorry6_2_the_client_points_to_the_one_list_and_keeps_no_copy() -> None:
    """The client's fill docs point to the one known-limits list (CONTRACT §5) and name no field
    the replacement round removed (round 2 fixes6 A3)."""
    doc = inspect.getdoc(ExecutionMixin.fill_sorries) or ""
    flat = " ".join(doc.split())
    assert "Known limits, not seen" not in flat  # no second list
    assert "client.fill_limits.FILL_CHECK_LIMITS" in flat
    status = " ".join((inspect.getdoc(ExecutionMixin.fill_status) or "").split())
    for gone in ("lemma_rests_on", "depends_on", "may_rest_on", "awaiting_check"):
        assert gone not in flat and gone not in status, gone
