"""The line and position queries (``goals_at_line``, ``hover_at``, ``definition_at``,
``sledgehammer_at``): the backend's answer is parsed and passed through, a junk answer is tolerated,
and the response schemas hold the fields."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.automation_models import SledgehammerAtRequest
from server.app.api.v1.schemas.positional_models import (
    CommandAtLineResponse,
    CommandRange,
    DefinitionResponse,
    DefinitionTarget,
    GoalsResponse,
    HoverResponse,
    LocatedCommand,
    Position,
)

from tests.smallstep.test_document_load import _make_session


# Tests for the read-only-mode server preparation
# (LSP read-only mode research, internal working notes; plan: server prep for dual MCP support).
#
# Covers the pieces testable without a running Isabelle backend:
# - DocumentLoadRequest schema validation (empty text, imports without thy_name)
# - Session.load_document: backend reset, theory-name derivation, bookkeeping reset
# - Session.verify_chunk retains last_chunk_report; load_document clears it
# - Per-command `range` in chunk reports: backend-JSON pass-through and the
#   router's defensive CommandStatus mapping (present / absent / malformed)
# - goals_at_line / command_at_line read-only line queries: Session-level parsing
#   and pass-through of the backend JSON, response-model defaults

# ------------------------------------------------------- line-based read-only queries


def test_goals_at_line_parses_and_passes_through():
    session = _make_session()
    result = session.goals_at_line(3)
    assert result["found"] is True
    assert result["command"]["kind"] == "apply"
    assert result["command"]["range"]["start"] == {"line": 3, "col": 1}
    assert result["goals_before"] == ["A \u2227 B"]
    assert result["goals_after"] == ["B \u2227 A"]


def test_goals_at_line_tolerates_junk_backend_reply():
    session = _make_session()
    session.backend.raw.goals_at_line = lambda line: "not json"
    result = session.goals_at_line(3)
    assert result["found"] is False
    assert "error" in result


def test_line_query_response_schemas():
    rng = CommandRange(start=Position(line=3, col=1), end=Position(line=3, col=11))
    cmd = LocatedCommand(kind="apply", source="apply simp", range=rng)
    goals = GoalsResponse(
        found=True, command=cmd, goals_before=["A \u2227 B"], goals_after=["B \u2227 A"]
    )
    assert goals.command.range.end.col == 11
    # found:false replies carry only an error; everything else defaults out
    miss = CommandAtLineResponse(found=False, error="no command at line 99")
    assert miss.kind is None and miss.range is None
    goals_miss = GoalsResponse(found=False, error="no theory entered")
    assert goals_miss.command is None
    assert goals_miss.goals_before == [] and goals_miss.goals_after == []


# ------------------------------------------------------- hover / definition / sledgehammer_at


def test_hover_at_parses_and_passes_through():
    session = _make_session()
    result = session.hover_at(2, 15)
    assert result["found"] is True
    assert result["range"]["start"] == {"line": 2, "col": 15}
    assert result["contents"][0] == 'constant "List.list.hd"'


def test_definition_at_parses_and_passes_through():
    session = _make_session()
    result = session.definition_at(2, 15)
    assert result["found"] is True
    kinds = [t["kind"] for t in result["targets"]]
    assert kinds == ["file", "node"]
    assert result["targets"][0]["file"].endswith("List.thy")
    assert result["targets"][1]["start_line"] == 2


def test_sledgehammer_at_parses_and_passes_through():
    session = _make_session()
    result = session.sledgehammer_at(3, subgoal=1, timeout_s=10)
    assert result["found"] is True
    assert any("Try this" in r for r in result["results"])


def test_position_queries_tolerate_junk_backend_reply():
    session = _make_session()
    session.backend.raw.hover_at = lambda line, col: "not json"
    session.backend.raw.sledgehammer_at = lambda line, subgoal, timeout_s: None
    assert session.hover_at(2, 15)["found"] is False
    assert "error" in session.hover_at(2, 15)
    assert session.sledgehammer_at(3)["found"] is False


def test_position_query_schemas():
    h = HoverResponse(found=True, contents=['constant "List.list.hd"'])
    assert h.range is None and h.error is None
    t = DefinitionTarget(kind="file", file="/opt/isabelle/src/HOL/List.thy", line=13)
    d = DefinitionResponse(found=True, targets=[t])
    assert d.targets[0].col is None
    with pytest.raises(ValidationError):
        SledgehammerAtRequest(line=0)
    with pytest.raises(ValidationError):
        SledgehammerAtRequest(line=3, subgoal=0)
    ok = SledgehammerAtRequest(line=3)
    assert ok.subgoal == 1 and ok.timeout_s == 30
