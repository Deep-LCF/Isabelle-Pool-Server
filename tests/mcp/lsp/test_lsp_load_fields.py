"""The LSP MCP's load tools pass the server's load answer to the agent.

``isabelle_open``, ``isabelle_sync``, ``isabelle_diagnostic_messages`` (the file's load),
``isabelle_multi_attempt`` and ``isabelle_run_code`` (a scratch load) show every field of the
server's answer to ``PUT …/document`` (``DocumentLoadResponse``) that the server set, except a
named hidden set (``app.LOAD_HIDDEN``), as the fill tools do (``fill_advice.HIDDEN``). The tests
read the server's own answer model, so a field the server adds reaches the agent, or a test here
fails until it is named hidden: it is never dropped unseen. A server-built answer (a load whose
prover was killed) shows the same.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from server.app.api.v1.schemas.execution_models import DocumentLoadResponse
from tests.fakes import prover_world as W
from tests.mcp.lsp.test_lsp_pool import FakeClient
from tests.memory.test_memory_api import FACTS, api  # noqa: F401  (fixture)

pytest.importorskip("mcp")

FILE_TEXT = "theory T imports Main begin\nlemma a: True by simp\nend\n"
#: Each tool's call, from a file bound to the fake client.
TOOLS = (
    "isabelle_open",
    "isabelle_sync",
    "isabelle_diagnostic_messages",
    "isabelle_multi_attempt",
    "isabelle_run_code",
)


class LoadClient(FakeClient):
    """The fake client of the LSP tests whose every load answers ``answer``."""

    def __init__(self, answer: Dict[str, Any]) -> None:
        super().__init__()
        self.answer = answer

    async def load_document(
        self,
        session_id,
        text,
        thy_name=None,
        imports=None,  # type: ignore[override]
        timeout=None,
        report=False,
        lease_id=None,
    ):
        await super().load_document(
            session_id,
            text,
            thy_name=thy_name,
            imports=imports,
            timeout=timeout,
            report=report,
            lease_id=lease_id,
        )
        return copy.deepcopy(self.answer)


def model_answer() -> Dict[str, Any]:
    """A load answer with every field of the server's model set to a value of its own; the
    report, which each tool reads as a dict, is a report."""
    out: Dict[str, Any] = {name: f"server-{name}" for name in DocumentLoadResponse.model_fields}
    out["report"] = {"success": True, "commands": []}
    return out


def tool_answers(tmp_path: Path, answer: Dict[str, Any]) -> Dict[str, Any]:
    """Each tool's answer, on a fresh pool whose client gives ``answer`` for every load."""
    from mcp_servers.lsp import app as lsp_app  # noqa: PLC0415
    from mcp_servers.lsp import server as lsp_server  # noqa: PLC0415

    pool = lsp_server.pool
    pool._client = LoadClient(answer)  # pylint: disable=protected-access
    pool._bindings.clear()  # pylint: disable=protected-access
    pool.scratch._scratch.clear()  # pylint: disable=protected-access
    pool.scratch._scratch_counts.clear()  # pylint: disable=protected-access
    path = tmp_path / "T.thy"
    path.write_text(FILE_TEXT)
    f = str(path)

    def call(coro: Any) -> Any:
        return json.loads(asyncio.run(coro))

    (attempt,) = call(
        lsp_app.isabelle_multi_attempt(file_path=f, line=2, candidates=["lemma b: True by simp"])
    )
    return {
        "isabelle_open": call(lsp_app.isabelle_open(file_path=f)),
        "isabelle_sync": call(lsp_app.isabelle_sync(file_path=f)),
        "isabelle_diagnostic_messages": call(lsp_app.isabelle_diagnostic_messages(file_path=f)),
        "isabelle_multi_attempt": attempt,
        "isabelle_run_code": call(lsp_app.isabelle_run_code(chunk="lemma c: True by simp")),
    }


def lost(answer: Dict[str, Any], shown: Dict[str, Any]) -> List[str]:
    """The fields the server set that do not reach the agent as the server sent them."""
    from mcp_servers.lsp.app import LOAD_HIDDEN  # noqa: PLC0415

    return sorted(
        k
        for k, v in answer.items()
        if k not in LOAD_HIDDEN and v not in (None, "", []) and shown.get(k) != v
    )


@pytest.mark.parametrize("tool", TOOLS)
def test_every_field_of_the_servers_load_model_reaches_the_agent(tmp_path: Path, tool: str) -> None:
    answer = model_answer()
    shown = tool_answers(tmp_path, answer)[tool]
    assert not lost(answer, shown), (tool, lost(answer, shown))
    assert "report" not in shown, shown  # reshaped by the tool, never passed raw


def test_every_hidden_name_is_a_field_of_the_servers_load_model() -> None:
    from mcp_servers.lsp.app import LOAD_HIDDEN  # noqa: PLC0415

    stale = sorted(set(LOAD_HIDDEN) - set(DocumentLoadResponse.model_fields))
    assert not stale, stale


def test_the_binding_keeps_every_field_of_the_load(tmp_path: Path) -> None:
    from mcp_servers.lsp import server as lsp_server  # noqa: PLC0415

    answer = model_answer()
    tool_answers(tmp_path, answer)
    (binding,) = lsp_server.pool._bindings.values()  # pylint: disable=protected-access
    assert binding.last_load == answer, sorted(set(answer) ^ set(binding.last_load))


def _killed_load_answer(api: Any, monkeypatch: Any) -> Dict[str, Any]:  # noqa: F811
    """The server's answer to a load whose prover was killed by signal 9 (a 200 ``prover_died``
    with the judge's fields), built by the real route on the fake JVM."""
    from tests.memory.test_prover_death import TEXT, _killed_load  # noqa: PLC0415

    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.load_document = _killed_load(
        s,
        world,
        [  # type: ignore[method-assign]
            {"i": 0, "line": 1, "kind": "theory", "status": "ok", "messages": []}
        ],
    )
    r = api(sm).put(f"{W.U}/document", json={"text": TEXT, "report": True}, headers=W.LEASE)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("tool", TOOLS)
def test_every_field_of_a_server_built_load_answer_reaches_the_agent(
    api: Any,
    monkeypatch: Any,
    tmp_path: Path,
    tool: str,  # noqa: F811
) -> None:
    answer = _killed_load_answer(api, monkeypatch)
    assert answer["error_kind"] == "prover_died" and answer["killed_by"] == "signal_9", answer
    shown = tool_answers(tmp_path, answer)[tool]
    assert not lost(answer, shown), (tool, lost(answer, shown))
    said = " ".join(shown.get("advice", []))
    assert "killed_by signal_9" in said, shown  # the judge's fields in words, as before


def test_a_field_the_server_left_empty_is_not_shown() -> None:
    """A load with a report has an empty ``output``; null, an empty text and an empty list say
    nothing to the agent."""
    from mcp_servers.lsp.app import _verdict  # noqa: PLC0415

    out = _verdict({"success": True, "output": "", "oracles": [], "note": None, "theory": "T"})
    assert out == {"success": True, "theory": "T"}, out
