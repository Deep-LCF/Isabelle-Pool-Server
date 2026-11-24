"""C4 of the fifth fix round, the MCP Lows (``BUILDER_BRIEF_ROUND2_FIXES5.md`` Part C; re-audit
MCP6-2, MCP6-4).

- MCP6-2: since the fourth round's A4 an ``assumptions`` entry of a ``rests_on_sorry`` row is
  also a case premise of a rule resting on sorry (a ``cases``/``induct`` rule, ``proof (rule
  r)``, ``f.induct`` after ``termination sorry``, ``subgoal premises``), as the server's error
  says ("an obtain or consider … sorry, or a rule that does"). The MCP's advice and both
  sledgehammer docstrings named only ``obtain``/``consider`` and told the agent to fix those
  steps; they now name every rule and its sorry lemma, from one text (``RULE_KINDS``).
- MCP6-4: docs and tests (below, each with its own test).

Fakes only: no server."""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

import httpx
import pytest

pytest.importorskip("mcp")

from mcp_servers.common import proof_search  # noqa: E402  (after the mcp check)
from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SHAPES = ("`cases`/`induct` rule", "`proof (rule r)`", "`termination sorry`", "`subgoal premises`")


def _doc(module: str) -> str:
    app = importlib.import_module(module)
    fn = app.isabelle_sledgehammer if module.endswith("lsp.app") else app.sledgehammer
    return " ".join((fn.__doc__ or "").split())


# ---------------------------------------------------------------------------------- MCP6-2


def test_mcp6_2_the_resting_advice_names_every_rule():
    body = {"success": False, "outcome": "rests_on_sorry", "suggestions": [],
            "rests_on_sorry": [{"method": "by blast", "lemmas": [], "assumptions": ["hk"],
                                "reason": None}]}
    advice = " ".join(proof_search.sledgehammer_answer(body)["advice"])
    print("MCP6-2:", advice)
    for shape in SHAPES:
        assert shape in advice, shape
    assert "or rule" in advice and "lemma used as the rule" in advice
    assert proof_search.RULE_KINDS in advice


@pytest.mark.parametrize("module", ["mcp_servers.lsp.app", "mcp_servers.stepwise.app"])
def test_mcp6_2_the_sledgehammer_docstrings_name_every_rule(module):
    doc = _doc(module)
    assert proof_search.RULE_KINDS in doc
    assert "or rule still rests on `sorry`" in doc and "lemma used as the rule" in doc


# ---------------------------------------------------------------------------------- MCP6-4


def test_mcp6_4_session_of_s_docstring_says_what_it_reads():
    """``session_of`` reads the segment after ``/sessions/``; the client's acquire and big-step
    URLs live under ``/sessions/`` too, so their route name reads as an id (harmless)."""
    from mcp_servers.common.client import session_of  # pylint: disable=import-outside-toplevel
    doc = " ".join((session_of.__doc__ or "").split())
    assert "/api/v1/sessions/acquire" in doc and "/api/v1/sessions/bigstep" in doc
    assert "harmless" in doc and "every session route of the client is" not in doc


def _session_of_on(call):
    """What ``session_of`` reads from the error the real client raises for ``call`` on a server
    that answers 404 to everything (httpx's own MockTransport)."""
    from client.async_client import PoolAsyncClient  # pylint: disable=import-outside-toplevel
    from mcp_servers.common.client import session_of  # pylint: disable=import-outside-toplevel

    async def go():
        c = PoolAsyncClient("http://t")
        c.client = httpx.AsyncClient(base_url="http://t", transport=httpx.MockTransport(
            lambda req: httpx.Response(404, json={"error": "session_gone", "state": "discarded"})))
        try:
            await call(c)
        except httpx.HTTPStatusError as exc:
            return session_of(exc)
        finally:
            await c.client.aclose()
        return "no error"
    return asyncio.run(go())


def test_mcp6_4_session_of_on_the_client_s_own_urls():
    """The reviewer's ``test_r6_c2_session_of.py``, kept as the documented behaviour: a session
    route names its session; acquire's and big-step's route names read as ids; the list names
    none."""
    from client._base import BASE_URL  # pylint: disable=import-outside-toplevel
    from mcp_servers.common.client import session_of  # pylint: disable=import-outside-toplevel
    req = httpx.Request("POST", f"http://t{BASE_URL}/bigstep")  # verify_bigstep_text's URL
    bigstep = session_of(httpx.HTTPStatusError("404", request=req,
                                               response=httpx.Response(404, request=req)))
    got = [_session_of_on(lambda c: c.verify_chunk("abc", "x", lease_id="L")),
           _session_of_on(lambda c: c.acquire_session(["Main"], "HOL")), bigstep,
           _session_of_on(lambda c: c.list_sessions())]
    assert got == ["abc", "acquire", "bigstep", None]


def test_mcp6_4_a_lost_answer_on_a_route_name_drops_no_theory():
    """Harmless, as the docstring says: ``lose_current`` with ``acquire`` or ``bigstep`` keeps
    the connection's theory and its record."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    from test_isolation_round2_mcp import _StepwiseFake  # pylint: disable=import-outside-toplevel

    class _Ctx:
        session = object()

    saved = sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = _StepwiseFake()  # pylint: disable=protected-access
    ctx = _Ctx()
    try:
        asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        cur = sw.pool.require_current(ctx)
        for name in ("acquire", "bigstep"):
            sw.pool.lose_current(sw.pool.conn_key(ctx), name)
        assert sw.pool.require_current(ctx) is cur
        assert [e.session_id for e in sw.pool.registry.all()] == [cur.session_id]
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def _readme_row(tool: str) -> str:
    text = (ROOT / "mcp_servers" / "lsp" / "README.md").read_text(encoding="utf-8")
    (row,) = [ln for ln in text.splitlines() if ln.startswith(f"| `{tool}(")]
    return row


def test_mcp6_4_the_readme_s_sledgehammer_row_names_assumptions():
    row = _readme_row("isabelle_sledgehammer")
    assert "`assumptions`" in row and "`may_rest_on`" in row and "rule" in row


def test_mcp6_4_the_readme_s_fill_row_is_current():
    """The ``isabelle_fill_sorries`` row lists ``final_check`` with ``cause``, the end words and
    the per-row fields, and words the end advice as the fields give it (C1, C3)."""
    row = _readme_row("isabelle_fill_sorries")
    for field in ("cause", "`stopped_by`", "`tried`", "`cut_by`", "`final_check_refused`",
                  "`may_rest_on`", "`memory_critical`"):
        assert field in row, field
    assert "not_needed, loads, reason" not in row  # the list before C1 (no `cause`)


def _gone_line(record):
    req = httpx.Request("GET", "http://t/api/v1/sessions/s1/fill_sorries")
    resp = httpx.Response(404, json={"error": "session_gone", "state": "discarded",
                                     "retry": "new_session", "fill_job": record,
                                     "detail": "session s1 ended 3 s ago: reaped"}, request=req)
    out = fill_tools._fill_error(httpx.HTTPStatusError("404", request=req, response=resp))  # pylint: disable=protected-access
    return out["advice"][-1]


def test_mcp6_4_a_reaped_session_s_404_line_does_not_say_discarded():
    """The reaper closes a session (``stopped_by: reap``): the 404's line no longer says the
    session was discarded; it says the session ended (the detail says how)."""
    record = {"status": "error", "n": 1, "done": 1, "filled": 0, "patched_text": "",
              "stopped_by": "reap", "error": "the server closed the session",
              "final_check": {"status": "not_run", "cause": "reap", "loads": 0, "reason": "reap"},
              "results": [{"index": 3, "line": 2, "outcome": "skipped", "method": None,
                           "reason": "not tried", "tried": False, "cut_by": "reap",
                           "final_check_refused": False}]}
    line = _gone_line(record)
    print("MCP6-4 reap:", line)
    assert "discarded" not in line and "has ended" in line and "see detail" in line
    assert "opens the file on a new session" in line


def test_mcp6_4_the_stopping_line_names_stopped_by_when_error_is_empty():
    """C1-n9: a job the server is stopping whose ``error`` is still empty: the line names the
    server's ``stopped_by`` word, not the generic "a cancel or a memory error"."""
    body = {"status": "running", "stopping": True, "n": 2, "done": 1, "filled": 0,
            "stopped_by": "memory_error", "error": None, "patched_text": "",
            "results": [{"index": 3, "line": 2, "outcome": "none", "method": None},
                        {"index": 5, "line": 4, "outcome": "pending", "method": None}]}
    advice = fill_tools.shape(body, continuing=True)["advice"]
    (line,) = [a for a in advice if a.startswith("The job is ending")]
    print("MCP6-4 stopping:", line)
    assert "(stopped_by memory_error)" in line and "a cancel or a memory error" not in line
    assert fill_advice.is_stopping(body)
