"""The MCP's words for a prover's end (``mcp_servers/common/memory_facts``): the judge's fields
(``call_ran``, ``killed_by``, ``memory_cause``, ``memory_record``) and each ``memory_scope``,
the ``gateway`` scope included."""

from __future__ import annotations

from types import SimpleNamespace

from mcp_servers.common import memory_facts

TOOLS = SimpleNamespace(memory_status="isabelle_memory_status")


def test_a_kill_and_an_unread_record_are_said() -> None:
    said = " ".join(memory_facts.scope_lines(
        {"memory_scope": "unknown", "killed_by": "signal_9", "memory_record": "unreadable"}, TOOLS))
    assert "killed_by signal_9" in said and "memory_record unreadable" in said


def test_the_gateway_scope_has_its_words() -> None:
    said = " ".join(memory_facts.scope_lines({"memory_scope": "gateway"}, TOOLS))
    assert "memory_scope gateway" in said and "isabelle_memory_status" in said
