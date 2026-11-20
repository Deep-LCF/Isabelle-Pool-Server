"""Isolation round 2, Part D: the LSP MCP (reviewer brief 2026-11-20,
BUILDER_BRIEF_ISOLATION_ROUND2 §5; evidence in the re-audit's MCP.md), with fakes only (no
server, no live call). The reviewer's scratch tests asserted the wrong behaviour; these assert
the right one.

- D1 (MCP-4): while a binding follows a fill job in its split pass (the status says ``pass`` 2),
  the file's session holds the job's text, not the file: a tool that reads that document answers
  ``fill_in_flight`` and reads nothing. In pass 1 a read is shown only when the status says pass 1
  before and after it.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from test_isolation_round_mcp import LspFake, _clear, _fill_body, _thy

pytest.importorskip("mcp")

SKELETON = ("theory Split imports Main begin\nlemma a: True\n  apply (intro conjI)\n"
            "  subgoal sorry\n  done\nend\n")


def _call(coro):
    return json.loads(asyncio.run(coro))


class DocFake(LspFake):
    """LspFake that keeps each session's document and the job's pass, so a read shows WHICH
    text it reads; a load while the job runs is refused 409 fill_in_flight, as
    deps.editing_session does. ``on_read`` runs inside a read (a job that moves on meanwhile)."""

    def __init__(self):
        super().__init__()
        self.doc: dict = {}
        self.fill_pass: dict = {}
        self.reads: list = []
        self.on_read = None

    async def load_document(self, session_id, text, **kw):
        if self.fill_state.get(session_id) == "running":
            resp = httpx.Response(409, json={"error": "fill_in_flight", "detail": "job runs",
                                             "state": "unchanged", "retry": "after_seconds",
                                             "retry_after_s": 5},
                                  request=httpx.Request("PUT", "http://t"))
            raise httpx.HTTPStatusError("409", request=resp.request, response=resp)
        out = await super().load_document(session_id, text, **kw)
        self.doc[session_id] = text
        return out

    async def fill_sorries(self, sid, text, **kw):
        self.doc[sid] = text
        self.fill_pass[sid] = 1
        return await super().fill_sorries(sid, text, **kw)

    async def fill_status(self, sid, lease_id=None):
        body = await super().fill_status(sid, lease_id)
        body["pass"] = self.fill_pass.get(sid, 1)
        return body

    def _read(self, name, sid):
        self.reads.append(name)
        if self.on_read is not None:
            hook, self.on_read = self.on_read, None
            hook(sid)
        return {"tool_read": name, "document": self.doc.get(sid)}

    async def get_source(self, sid, lease_id=None):
        return self._read("source", sid)

    async def goals_at_line(self, sid, line, lease_id=None):
        return self._read("goals_at_line", sid)

    async def command_at_line(self, sid, line, lease_id=None):
        return self._read("command_at_line", sid)

    async def get_proof_state(self, sid, lease_id=None):
        return self._read("proof_state", sid)

    async def diagnostic(self, sid, command, lease_id=None):
        return self._read("diagnostic", sid)

    async def get_local_facts(self, sid, lease_id=None):
        return self._read("local_facts", sid)

    async def get_global_facts(self, sid, limit=100, lease_id=None):
        return self._read("global_facts", sid)

    async def hover_at(self, sid, line, column, lease_id=None):
        return self._read("hover_at", sid)

    async def definition_at(self, sid, line, column, lease_id=None):
        return self._read("definition_at", sid)

    async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
        return self._read("sledgehammer", sid)

    async def sledgehammer_at(self, sid, line, subgoal=1, timeout_s=30, lease_id=None):
        return self._read("sledgehammer_at", sid)

    async def save_checkpoint(self, sid, lease_id=None):
        return self._read("save_checkpoint", sid)

    async def get_history(self, sid, lease_id=None):
        return self._read("history", sid)

    async def get_last_report(self, sid, lease_id=None):
        return self._read("last_report", sid)


@pytest.fixture(name="doc")
def _doc():
    """The LSP process's own pool with a DocFake; emptied again after the test."""
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    pool, fake = lsp_server.pool, DocFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def _start_job(pool, fake, path):
    """Open the file and start a fill job that keeps running; the session id of the binding."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    _call(lsp_app.isabelle_open(file_path=path))
    assert _call(fill_tools.isabelle_fill_sorries(file_path=path, patience_s=0.0))["continuing"]
    return pool.peek_binding(path).session_id


def _document_reads(path):
    """Every LSP tool that reads the file's session document, as (name, coroutine factory)."""
    from mcp_servers.lsp import app as a  # pylint: disable=import-outside-toplevel
    return [
        ("isabelle_source", lambda: a.isabelle_source(file_path=path)),
        ("isabelle_goal", lambda: a.isabelle_goal(file_path=path, line=2)),
        ("isabelle_command_at_line", lambda: a.isabelle_command_at_line(file_path=path, line=2)),
        ("isabelle_proof_state", lambda: a.isabelle_proof_state(file_path=path)),
        ("isabelle_query", lambda: a.isabelle_query(file_path=path, command="thm a")),
        ("isabelle_local_facts", lambda: a.isabelle_local_facts(file_path=path)),
        ("isabelle_global_facts", lambda: a.isabelle_global_facts(file_path=path)),
        ("isabelle_hover_info", lambda: a.isabelle_hover_info(file_path=path, line=2, column=7)),
        ("isabelle_definition", lambda: a.isabelle_definition(file_path=path, line=2, column=7)),
        ("isabelle_sledgehammer", lambda: a.isabelle_sledgehammer(file_path=path)),
        ("isabelle_sledgehammer@line", lambda: a.isabelle_sledgehammer(file_path=path, line=2)),
        ("isabelle_checkpoint", lambda: a.isabelle_checkpoint(file_path=path)),
        ("isabelle_history", lambda: a.isabelle_history(file_path=path)),
        ("isabelle_last_report", lambda: a.isabelle_last_report(file_path=path)),
    ]


def _is_fill_refusal(out: dict) -> bool:
    """The caller-contract answer of a read the fill job refused: nothing ran, retry later,
    with advice to poll or cancel the job."""
    advice = " ".join(out.get("advice") or [])
    return (out.get("error") == "fill_in_flight" and out.get("state") == "unchanged"
            and out.get("retry") == "after_seconds" and (out.get("retry_after_s") or 0) > 0
            and bool(out.get("detail")) and "isabelle_fill_status" in advice
            and "isabelle_fill_cancel" in advice)


# ---------------------------------------------------------------------------- D1 (MCP-4)
def test_r5_split_pass_document_is_never_shown_as_the_file(tmp_path, doc):
    """Reviewer's R5, inverted. While the job runs its split pass (status ``pass`` 2) the
    session holds the pass-1 patch with skeletons: every tool that reads the session's document
    answers fill_in_flight and reads nothing; the skeleton reaches no answer."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, fake = doc
    path = _thy(tmp_path, "Split")
    sid = _start_job(pool, fake, path)
    fake.doc[sid], fake.fill_pass[sid] = SKELETON, 2   # the split pass reloaded its own text
    answers = {name: _call(make()) for name, make in _document_reads(path)}
    shown = [name for name, out in answers.items() if "subgoal sorry" in json.dumps(out)]
    refused = [name for name, out in answers.items() if _is_fill_refusal(out)]
    print("D1 pass 2: reads", fake.reads, "| shown skeleton:", shown, "| refused:", len(refused))
    assert shown == []
    assert fake.reads == []
    assert sorted(refused) == sorted(answers)
    assert answers["isabelle_source"]["fill"]["pass"] == 2
    # the file's own report (the last load of the file) is still the file's: not refused
    diag = _call(lsp_app.isabelle_diagnostic_messages(file_path=path))
    assert "error" not in diag and diag["messages"] == []


def test_d1_pass_one_reads_the_submitted_text_as_before(tmp_path, doc):
    """In pass 1 the session's document is the submitted text, the file: reads answer as
    before; the status is read before and after the read."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, fake = doc
    path = _thy(tmp_path, "One")
    _start_job(pool, fake, path)
    polls = fake.status_calls
    src = _call(lsp_app.isabelle_source(file_path=path))
    assert src["document"] == open(path, encoding="utf-8").read()
    assert fake.reads == ["source"] and fake.status_calls - polls >= 2


def test_d1_a_read_that_overlaps_the_switch_to_the_split_pass_is_not_shown(tmp_path, doc):
    """The status says pass 1 before the read; the split pass's reload lands while the read
    runs (the read sees the skeleton), and the status after says pass 2: the read is dropped."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, fake = doc
    path = _thy(tmp_path, "Overlap")
    sid = _start_job(pool, fake, path)

    def split_pass_starts(s):
        fake.doc[s], fake.fill_pass[s] = SKELETON, 2
    fake.on_read = split_pass_starts
    out = _call(lsp_app.isabelle_goal(file_path=path, line=2))
    print("D1 overlap:", out)
    assert "subgoal sorry" not in json.dumps(out)
    assert _is_fill_refusal(out) and fake.reads == ["goals_at_line"] and sid


def test_d1_a_job_that_ends_during_the_read_reads_the_file_again(tmp_path, doc):
    """The status says pass 1 before the read; the job ends while the read runs and leaves
    its own text in the session: the read is dropped, the file is loaded, and the read runs
    again on the file."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, fake = doc
    path = _thy(tmp_path, "Ends")
    sid = _start_job(pool, fake, path)

    def job_ends(s):
        fake.fill_state[s], fake.doc[s] = "done", SKELETON
    fake.on_read = job_ends
    loads = len(fake.loads)
    out = _call(lsp_app.isabelle_source(file_path=path))
    print("D1 ends during the read:", out, "| loads:", len(fake.loads) - loads)
    assert out["document"] == open(path, encoding="utf-8").read()
    assert len(fake.loads) == loads + 1 and fake.reads == ["source", "source"]
    assert pool.peek_binding(path).fill_job is False and sid


def test_d1_the_fill_advice_names_the_reads_refused_in_the_split_pass():
    """The advice of a continuing job says that reads of the file's session are refused while
    the split pass runs, not only document-changing tools (fill_tools.py:69-73)."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_fill_body("running"), continuing=True)
    text = " ".join(out["advice"])
    assert "split pass" in text and "reads" in text
    assert "isabelle_diagnostic_messages" in text
