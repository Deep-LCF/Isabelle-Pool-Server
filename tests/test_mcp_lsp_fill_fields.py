"""The LSP MCP's fill tools and the server's fields (``mcp_servers/lsp/fill_advice.shape``,
``fill_tools._fill_error``): the tool result passes every field the server sends, except a named
``HIDDEN`` set, as an HTTP intermediary forwards what it does not recognise (RFC 9110 §5.1), and
words the fields it knows: a job's ``memory_scope: gateway``, ``split_end`` at critical memory, a
fill POST whose load timed out. The 404 ``session_gone`` of a status poll or a cancel carries the
404's own fields through the shared ``contract_answer``, and one advice source: the end's words
with no ``call_ran`` words (a poll is not the call that ran), then one line that the session
ended. The contract tests read bodies the server builds: a finished job, a 404 and a timed-out
POST. The result never shows a session id or a lease id."""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Dict

import httpx
import pytest

from mcp_servers.lsp import fill_advice, fill_tools
from mcp_servers.lsp.fill_advice import shape
from tests import prover_world as W
from tests import test_fill_routes as tfr
from tests.test_fill_routes import api as fill_api  # noqa: F401  (fixture)
from tests.test_memory_api import FACTS, LEASE, SID, api  # noqa: F401  (fixture)

#: Until the fill tools pass the server's fields and word the new ones.
PASS = pytest.mark.xfail(strict=True, reason="the fill tools keep a fixed key list yet")

JOB_GATEWAY = {"status": "error", "n": 1, "done": 1, "results": [], "patched_text": "x",
               "error": "the job stopped: the server restarted its gateway (...)",
               "stopped_by": "memory_error", "memory_scope": "gateway",
               "final_check": {"status": "not_run", "cause": "memory_error"}, "lemmas": None}
JOB_SPLIT = {"status": "error", "n": 1, "done": 1, "results": [], "patched_text": "x",
             "error": "the split pass's reload timed out", "stopped_by": None,
             "split_end": {"cause": "load_failed", "reason": "timed out",
                           "memory_state": "critical", "heap_mb": 4000.0, "probe_age_s": 1.2,
                           "memory_record": None},
             "final_check": {"status": "not_run", "cause": None}, "lemmas": None}
POST_TIMED_OUT = {"status": "done", "n": 0, "done": 0, "filled": 0, "results": [],
                  "patched_text": "x", "eta_s": {"worst": 0.0, "typical": 0.0},
                  "load_success": False,
                  "load_error": "the document load timed out; no fill job was started "
                                "(raise load_timeout)",
                  "state": "reset", "retry": "larger_timeout", "memory_state": "critical",
                  "heap_mb": 3900.0, "probe_age_s": 0.4}


def _said(out: Dict[str, Any]) -> str:
    return " ".join(out.get("advice", []))


def _error(resp: httpx.Response) -> httpx.HTTPStatusError:
    return httpx.HTTPStatusError(str(resp.status_code), request=resp.request, response=resp)


def _gone(body: Dict[str, Any]) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "http://x/api/v1/sessions/abc/fill_sorries")
    return _error(httpx.Response(404, json=body, request=req))


# --- the fields the server sends ----------------------------------------------------------------
@PASS
def test_shape_keeps_the_gateway_scope_and_words_it() -> None:
    out = shape(JOB_GATEWAY, continuing=False)
    assert out.get("memory_scope") == "gateway", sorted(out)
    assert "memory_scope gateway" in _said(out), out["advice"]


@PASS
def test_shape_keeps_split_end_and_words_critical_memory() -> None:
    out = shape(JOB_SPLIT, continuing=False)
    assert out.get("split_end") == JOB_SPLIT["split_end"], sorted(out)
    said = _said(out)
    assert "memory_state critical" in said and "larger timeout" not in said, said


@PASS
def test_shape_keeps_the_posts_timeout_facts() -> None:
    out = shape(POST_TIMED_OUT, continuing=False)
    for k in ("state", "retry", "memory_state", "heap_mb", "probe_age_s"):
        assert k in out, (k, sorted(out))
    assert "memory_state critical" in _said(out), out["advice"]


@PASS
def test_a_timed_out_fill_load_says_the_tool_cannot_raise_its_budget() -> None:
    """The fill tool loads with the MCP's fixed budget: the words say so, name the setting, and
    offer no larger timeout the tool cannot take."""
    from mcp_servers.lsp.config import Config  # noqa: PLC0415
    said = _said(shape({**POST_TIMED_OUT, "memory_state": "ok"}, continuing=False))
    assert "ISABELLE_MCP_LSP_LOAD_TIMEOUT" in said and f"{Config.LOAD_TIMEOUT:g} s" in said, said
    assert "cannot raise" in said and ("shorten" in said or "split" in said), said
    assert "larger timeout" not in said and "fix it" not in said, said
    assert "no verdict on the text" in said, said


@PASS
def test_the_fill_status_404_keeps_the_judges_fields() -> None:
    body = {"error": "session_gone", "detail": "session ended: its gateway ended (...)",
            "state": "discarded", "retry": "new_session", "killed_by": None,
            "gateway_killed_by": "signal_9", "memory_cause": "kernel_oom_kill",
            "memory_record": None, "call_ran": False, "fill_job": JOB_GATEWAY}
    out = fill_tools._fill_error(_gone(body))  # pylint: disable=protected-access
    assert out is not None
    for k in ("state", "retry", "gateway_killed_by", "memory_cause", "call_ran"):
        assert k in out, (k, sorted(out))
    assert out["error"] == "session_gone" and "fill_job" not in out, sorted(out)
    said = _said(out)
    assert "gateway" in said, said


@PASS
def test_the_fill_404_has_one_advice_source() -> None:
    """A poll is not the call that ran: no "this call's own text never ran"; and the session's
    end is said once."""
    body = {"error": "session_gone", "detail": "session ended: its prover died",
            "state": "discarded", "retry": "new_session", "killed_by": "signal_9",
            "gateway_killed_by": None, "memory_cause": "unknown", "memory_record": None,
            "call_ran": False, "fill_job": {**JOB_GATEWAY, "memory_scope": None,
                                            "stopped_by": "session_lost"}}
    out = fill_tools._fill_error(_gone(body))  # pylint: disable=protected-access
    assert out is not None
    said = _said(out)
    assert "never ran" not in said and "Nothing of this call ran" not in said, said
    assert "killed_by signal_9" in said, said
    assert said.count("session has ended") + said.count("This session is gone") == 1, said


# --- the contract: bodies the server builds -----------------------------------------------------
def _final_body(fill_api: Any) -> Dict[str, Any]:  # noqa: F811
    s = tfr._Session(delay=0.05)  # pylint: disable=protected-access
    client, _mgr = fill_api(s)
    with client:
        r = client.post(f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                        json={"text": tfr.TEXT, "timeout_s": 5}, headers=tfr.LEASE)
        assert r.status_code == 202, r.text
        body: Dict[str, Any] = {}
        for _ in range(100):
            body = client.get(f"/api/v1/sessions/{tfr.SID}/fill_sorries",
                              headers=tfr.LEASE).json()
            if body["status"] == "done":
                return body
            time.sleep(0.05)
    raise AssertionError(body)


def _lost(out: Dict[str, Any], body: Dict[str, Any]) -> list:
    return sorted(set(body) - set(out) - set(fill_advice.HIDDEN))


@PASS
def test_every_field_of_a_finished_job_reaches_the_agent_but_the_hidden_ones(
        fill_api: Any) -> None:  # noqa: F811
    body = _final_body(fill_api)
    out = shape(body, continuing=False)
    assert not _lost(out, body), _lost(out, body)
    assert all("index" not in r for r in out["results"])  # rows: the agent acts by line


@PASS
def test_every_hidden_name_is_a_server_field(fill_api: Any) -> None:  # noqa: F811
    body = _final_body(fill_api)
    stale = sorted(set(fill_advice.HIDDEN) - set(body))
    assert not stale, stale


@PASS
def test_every_field_of_a_server_built_fill_404_reaches_the_agent(api: Any,  # noqa: F811
                                                                  monkeypatch: Any) -> None:
    """The session holding a finished job is discarded (its prover died); a status poll gets the
    server's 404 with the job's last state."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover_end_state.seen_alive(0)
    s.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
    s.fill_check_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "checked": True, "skip_proof": False, "oracles": [], "rests_on": [], "error": None}
    s.fill_probe_at_command = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no probe"))  # type: ignore[method-assign]

    async def go() -> None:
        job = sm.start_fill(s, text=tfr.TEXT, commands=tfr.REPORT["commands"], timeout_s=5,
                            max_total_s=60, provers="", isar=False, split=False)
        for _ in range(200):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break

    asyncio.run(go())
    world.cur.die(137)  # a bare kill of the idle prover
    assert sm.discard_dead(uuid.UUID(W.SID)) is True
    resp = api(sm).get(f"{W.U}/fill_sorries", headers=W.LEASE)
    body = resp.json()
    assert resp.status_code == 404 and body["error"] == "session_gone", body
    out = fill_tools._fill_error(_error(resp))  # pylint: disable=protected-access
    assert out is not None
    lost = sorted(set(body) - set(out) - {"fill_job"})
    assert not lost, lost
    job_lost = _lost(out, body["fill_job"])
    assert not [k for k in job_lost if k not in ("error",)], job_lost  # the 404's error wins
    assert "killed_by signal_9" in _said(out), out["advice"]


@PASS
def test_every_field_of_a_server_built_timed_out_post_reaches_the_agent(
        api: Any) -> None:  # noqa: F811
    from tests.test_prover_death_routes import Event, Prover, _manager, _session  # noqa: PLC0415
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    p = Prover(Event("alive"))
    sm = _manager(p)
    s = _session(sm, p)
    report = {"report": {"success": False, "timed_out": True, "commands": []},
              "execution_time": 30.0}

    def load(*_a: Any, **_k: Any) -> Any:
        s.last_chunk_report = report
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=30.0)

    s.load_document = load  # type: ignore[method-assign]
    body = api(sm).post(f"/api/v1/sessions/{SID}/fill_sorries",
                        json={"text": "theory T imports Main begin\nlemma \"True\" sorry\nend\n"},
                        headers=LEASE).json()
    assert body.get("retry") == "larger_timeout", body
    out = shape(body, continuing=False)
    assert not _lost(out, body), _lost(out, body)


def test_the_fill_result_shows_no_session_or_lease_id(fill_api: Any) -> None:  # noqa: F811
    shaped = shape(_final_body(fill_api), continuing=False)
    dumped = json.dumps(shaped, default=str)
    assert tfr.SID not in dumped and "lease-1" not in dumped, dumped
