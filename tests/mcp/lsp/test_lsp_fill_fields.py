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
from tests.fakes import prover_world as W
from tests.fill import test_fill_memory as tpf
from tests.fill import test_fill_routes as tfr
from tests.fill.test_fill_routes import api as fill_api  # noqa: F401  (fixture)
from tests.memory.test_memory_api import FACTS, LEASE, SID, api  # noqa: F401  (fixture)

JOB_GATEWAY = {
    "status": "error",
    "n": 1,
    "done": 1,
    "results": [],
    "patched_text": "x",
    "error": "the job stopped: the server restarted its gateway (...)",
    "stopped_by": "memory_error",
    "memory_scope": "gateway",
    "final_check": {"status": "not_run", "cause": "memory_error"},
    "lemmas": None,
}


JOB_SPLIT = {
    "status": "error",
    "n": 1,
    "done": 1,
    "results": [],
    "patched_text": "x",
    "error": "the split pass's reload timed out",
    "stopped_by": None,
    "split_end": {
        "cause": "load_failed",
        "reason": "timed out",
        "memory_state": "critical",
        "heap_mb": 4000.0,
        "probe_age_s": 1.2,
        "memory_record": None,
    },
    "final_check": {"status": "not_run", "cause": None},
    "lemmas": None,
}


POST_TIMED_OUT = {
    "status": "done",
    "n": 0,
    "done": 0,
    "filled": 0,
    "results": [],
    "patched_text": "x",
    "eta_s": {"worst": 0.0, "typical": 0.0},
    "load_success": False,
    "load_error": "the document load timed out; no fill job was started (raise load_timeout)",
    "state": "reset",
    "retry": "larger_timeout",
    "memory_state": "critical",
    "heap_mb": 3900.0,
    "probe_age_s": 0.4,
}


def _said(out: Dict[str, Any]) -> str:
    return " ".join(out.get("advice", []))


def _error(resp: httpx.Response) -> httpx.HTTPStatusError:
    return httpx.HTTPStatusError(str(resp.status_code), request=resp.request, response=resp)


def _gone(body: Dict[str, Any]) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "http://x/api/v1/sessions/abc/fill_sorries")
    return _error(httpx.Response(404, json=body, request=req))


# --- the fields the server sends ----------------------------------------------------------------
def test_shape_keeps_the_gateway_scope_and_words_it() -> None:
    out = shape(JOB_GATEWAY, continuing=False)
    assert out.get("memory_scope") == "gateway", sorted(out)
    assert "memory_scope gateway" in _said(out), out["advice"]


def test_shape_keeps_split_end_and_words_critical_memory() -> None:
    out = shape(JOB_SPLIT, continuing=False)
    assert out.get("split_end") == JOB_SPLIT["split_end"], sorted(out)
    said = _said(out)
    assert "memory_state critical" in said and "larger timeout" not in said, said


def test_shape_keeps_the_posts_timeout_facts() -> None:
    out = shape(POST_TIMED_OUT, continuing=False)
    for k in ("state", "retry", "memory_state", "heap_mb", "probe_age_s"):
        assert k in out, (k, sorted(out))
    assert "memory_state critical" in _said(out), out["advice"]


def test_a_timed_out_fill_load_says_the_tool_cannot_raise_its_budget() -> None:
    """The fill tool loads with the MCP's fixed budget: the words say so, name the setting, and
    offer no larger timeout the tool cannot take."""
    from mcp_servers.lsp.config import Config  # noqa: PLC0415

    said = _said(shape({**POST_TIMED_OUT, "memory_state": "ok"}, continuing=False))
    assert "ISABELLE_MCP_LSP_LOAD_TIMEOUT" in said and f"{Config.LOAD_TIMEOUT:g} s" in said, said
    assert "cannot raise" in said and ("shorten" in said or "split" in said), said
    assert "larger timeout" not in said and "fix it" not in said, said
    assert "no verdict on the text" in said, said


def test_the_fill_status_404_keeps_the_judges_fields() -> None:
    body = {
        "error": "session_gone",
        "detail": "session ended: its gateway ended (...)",
        "state": "discarded",
        "retry": "new_session",
        "killed_by": None,
        "gateway_killed_by": "signal_9",
        "memory_cause": "kernel_oom_kill",
        "memory_record": None,
        "call_ran": False,
        "fill_job": JOB_GATEWAY,
    }
    out = fill_tools._fill_error(_gone(body))  # pylint: disable=protected-access
    assert out is not None
    for k in ("state", "retry", "gateway_killed_by", "memory_cause", "call_ran"):
        assert k in out, (k, sorted(out))
    assert out["error"] == "session_gone" and "fill_job" not in out, sorted(out)
    said = _said(out)
    assert "gateway" in said, said


def test_the_fill_404_has_one_advice_source() -> None:
    """A poll is not the call that ran: no "this call's own text never ran"; and the session's
    end is said once."""
    body = {
        "error": "session_gone",
        "detail": "session ended: its prover died",
        "state": "discarded",
        "retry": "new_session",
        "killed_by": "signal_9",
        "gateway_killed_by": None,
        "memory_cause": "unknown",
        "memory_record": None,
        "call_ran": False,
        "fill_job": {**JOB_GATEWAY, "memory_scope": None, "stopped_by": "session_lost"},
    }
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
        r = client.post(
            f"/api/v1/sessions/{tfr.SID}/fill_sorries",
            json={"text": tfr.TEXT, "timeout_s": 5},
            headers=tfr.LEASE,
        )
        assert r.status_code == 202, r.text
        body: Dict[str, Any] = {}
        for _ in range(100):
            body = client.get(f"/api/v1/sessions/{tfr.SID}/fill_sorries", headers=tfr.LEASE).json()
            if body["status"] == "done":
                return body
            time.sleep(0.05)
    raise AssertionError(body)


def _lost(out: Dict[str, Any], body: Dict[str, Any]) -> list:
    return sorted(set(body) - set(out) - set(fill_advice.HIDDEN))


def test_every_field_of_a_finished_job_reaches_the_agent_but_the_hidden_ones(fill_api: Any) -> None:  # noqa: F811
    body = _final_body(fill_api)
    out = shape(body, continuing=False)
    assert not _lost(out, body), _lost(out, body)
    assert "current" not in out, sorted(out)  # an index into the job's targets: left out
    assert all("index" not in r for r in out["results"])  # rows: the agent acts by line


def test_every_hidden_name_is_a_server_field(fill_api: Any) -> None:  # noqa: F811
    body = _final_body(fill_api)
    stale = sorted(set(fill_advice.HIDDEN) - set(body))
    assert not stale, stale


def test_every_field_of_a_server_built_fill_404_reaches_the_agent(
    api: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    """The session holding a finished job is discarded (its prover died); a status poll gets the
    server's 404 with the job's last state."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)
    s.fill_queries.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True,
        "subgoals": 1,
        "results": ["Try this: by simp (1 ms)"],
    }
    s.fill_queries.fill_check_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "checked": True,
        "skip_proof": False,
        "oracles": [],
        "rests_on": [],
        "error": None,
    }
    s.fill_queries.fill_probe_at_command = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("no probe")
    )  # type: ignore[method-assign]

    async def go() -> None:
        job = sm.fill.start_fill(
            s,
            text=tfr.TEXT,
            commands=tfr.REPORT["commands"],
            timeout_s=5,
            max_total_s=60,
            provers="",
            isar=False,
            split=False,
        )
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


def test_every_field_of_a_server_built_timed_out_post_reaches_the_agent(api: Any) -> None:  # noqa: F811
    from server.app.smallstep.internal_models import SmallStepExecuteResult  # noqa: PLC0415
    from tests.memory.test_prover_death_routes import Event, Prover, _manager, _session  # noqa: PLC0415

    p = Prover(Event("alive"))
    sm = _manager(p)
    s = _session(sm, p)
    report = {
        "report": {"success": False, "timed_out": True, "commands": []},
        "execution_time": 30.0,
    }

    def load(*_a: Any, **_k: Any) -> Any:
        s.last_chunk_report = report
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=30.0)

    s.load_document = load  # type: ignore[method-assign]
    body = (
        api(sm)
        .post(
            f"/api/v1/sessions/{SID}/fill_sorries",
            json={"text": 'theory T imports Main begin\nlemma "True" sorry\nend\n'},
            headers=LEASE,
        )
        .json()
    )
    assert body.get("retry") == "larger_timeout", body
    out = shape(body, continuing=False)
    assert not _lost(out, body), _lost(out, body)


def test_the_fill_result_shows_no_session_or_lease_id(fill_api: Any) -> None:  # noqa: F811
    shaped = shape(_final_body(fill_api), continuing=False)
    dumped = json.dumps(shaped, default=str)
    assert tfr.SID not in dumped and "lease-1" not in dumped, dumped


# The LSP fill tools word a job's ``memory_scope`` as the job's own
# (``fill_advice.JOB_SCOPE_TEXT``).
#
# A fill job's ``memory_scope`` (``prover_cap``, ``container``; ``gateway`` has words of its own)
# reaches the agent through ``isabelle_fill_status`` and a status poll's or a cancel's 404. The
# poll ran nothing, so the words say which work of the job ran out, never "this call": a step on
# one of the job's sorries, or a load of its whole text (``split_end.cause``, or
# ``final_check.cause`` with a load run). They are chosen by the fields only (``memory_scope``, and
# a memory end in ``stopped_by``, ``final_check.cause`` or a row's ``cut_by``), never by a phrase.
# ``prover_cap`` says to change or split the text, with no release advice; ``container`` that the
# work may succeed once memory frees, and to read the memory tool first. The server-built bodies
# come from the fake JVM of ``tests/fakes/prover_world.py``.

#: The job's own prover died of memory in a sledgehammer step (the 404 record's fields).
ROW = {
    "line": 1,
    "outcome": "skipped",
    "method": None,
    "tried": False,
    "cut_by": "memory_error",
    "reason": "not tried: the job stopped: ...",
}


STEP_END = {
    "status": "error",
    "n": 1,
    "done": 1,
    "filled": 0,
    "results": [ROW],
    "patched_text": 'lemma a: "A" sorry\n',
    "error": "the job stopped: ...",
    "stopped_by": "memory_error",
    "memory_scope": "prover_cap",
    "split_end": None,
    "final_check": {"status": "not_run", "loads": 0, "cause": "memory_error"},
    "lemmas": None,
}


# ... in the final load of patched_text, and in the split pass's reload
FINAL_END = {
    **STEP_END,
    "pass": 2,
    "final_check": {"status": "not_confirmed", "loads": 1, "cause": "memory_error"},
}


SPLIT_END = {
    **STEP_END,
    "pass": 2,
    "split_end": {"cause": "memory_error", "reason": "..."},
    "final_check": {"status": "not_run", "loads": 0, "cause": "memory_error"},
}


CALL_WORDS = ("this call", "This call")


RELEASE_WORDS = ("isabelle_release_idle", "isabelle_close", "release")


def _line(out: Dict[str, Any], scope: str) -> str:
    """The advice line of the job's ``memory_scope``; the test fails when there is none."""
    (line,) = [a for a in out.get("advice", []) if f"memory_scope {scope}" in a]
    return line


def _with(body: Dict[str, Any], scope: str) -> Dict[str, Any]:
    return {**body, "memory_scope": scope}


# --- the words ----------------------------------------------------------------------------------
def test_prover_cap_in_a_step_says_change_the_sorrys_goal_and_no_release() -> None:
    out = shape(STEP_END, continuing=False)
    line = _line(out, "prover_cap")
    assert "a step on one of the job's sorries" in line, line
    assert "change or split the goal of the sorry whose step ran out" in line, line
    assert not any(w in line for w in CALL_WORDS + RELEASE_WORDS), line
    assert "This call's prover" not in _said(out), out["advice"]


@pytest.mark.parametrize("body", [FINAL_END, SPLIT_END], ids=["final_load", "split_reload"])
def test_prover_cap_in_a_load_of_the_whole_text_says_split_the_theory(body: Dict[str, Any]) -> None:
    line = _line(shape(body, continuing=False), "prover_cap")
    assert "a load of the job's whole text" in line, line
    assert "change or split the theory" in line and "step on one" not in line, line
    assert not any(w in line for w in CALL_WORDS + RELEASE_WORDS), line


@pytest.mark.parametrize("body", [STEP_END, FINAL_END], ids=["step", "final_load"])
def test_container_says_it_may_work_once_memory_frees_and_reads_the_memory_tool(
    body: Dict[str, Any],
) -> None:
    out = shape(_with(body, "container"), continuing=False)
    line = _line(out, "container")
    assert "once memory frees" in line and "isabelle_memory_status()" in line, line
    assert not any(w in line for w in CALL_WORDS), line
    assert "memory_scope prover_cap" not in _said(out), out["advice"]


def test_the_words_are_chosen_by_the_fields_never_by_a_phrase() -> None:
    """An error or a reason that names a scope gives no scope words; ``memory_scope`` with no
    memory end in the fields gives none either (the gateway's rule)."""
    named = {
        **STEP_END,
        "memory_scope": None,
        "error": "memory_scope prover_cap; memory_scope container",
    }
    assert "change or split" not in _said(shape(named, continuing=False))
    calm = {
        **STEP_END,
        "stopped_by": None,
        "results": [{**ROW, "cut_by": None}],
        "final_check": {"status": "not_run", "loads": 0, "cause": None},
    }
    for scope in ("prover_cap", "container"):
        said = _said(shape(_with(calm, scope), continuing=False))
        assert f"memory_scope {scope}" not in said, said


def test_a_row_cut_by_memory_is_a_memory_end() -> None:
    body = {
        **STEP_END,
        "stopped_by": None,
        "final_check": {"status": "not_run", "loads": 0, "cause": None},
    }
    assert "memory_scope prover_cap" in _said(shape(body, continuing=False))


def test_a_stopping_job_gets_the_words_once_it_is_over() -> None:
    running = {**STEP_END, "status": "running", "stopping": True}
    assert "memory_scope prover_cap" not in _said(shape(running, continuing=True))


def test_unknown_gets_no_words_of_a_call() -> None:
    """``memory_scope: unknown`` (the tier could not be read) is not worded as a call either."""
    said = _said(shape(_with(STEP_END, "unknown"), continuing=False))
    assert not any(w in said for w in CALL_WORDS), said


# --- the bodies the server builds ---------------------------------------------------------------
def _own_death_404(api: Any, monkeypatch: Any, how: str) -> httpx.Response:  # noqa: F811
    """The job's own prover dies in its sledgehammer step; the status poll gets the 404."""
    from server.app.memory import prover_records  # noqa: PLC0415
    from tests.fill import test_fill_routes as tfr  # noqa: PLC0415
    from tests.memory.test_memory_api import FACTS  # noqa: PLC0415

    monkeypatch.setattr(prover_records, "EXIT_LINE_WAIT_S", 0.01)
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    own = W.make_session(sm, world)

    def die() -> None:
        if how == "prover_cap":
            world.cur.die(1, (W.ROS, W.FTR))  # Poly/ML at its cap: its lines, then exit 1
        else:
            world.cur.die(137, oom=True)  # a kill while the kernel's OOM-kill count rose

    tpf._on_step(own, die)  # pylint: disable=protected-access
    tpf._until_over(sm, own, text=tfr.TEXT, commands=tfr.REPORT["commands"])  # pylint: disable=protected-access
    return api(sm).get(f"{W.U}/fill_sorries", headers=W.LEASE)


@pytest.mark.parametrize("how", ["prover_cap", "container"])
def test_a_server_built_404_of_the_jobs_own_memory_death_words_its_scope(
    api: Any,
    monkeypatch: Any,
    how: str,  # noqa: F811
) -> None:
    resp = _own_death_404(api, monkeypatch, how)
    body = resp.json()
    assert resp.status_code == 404 and body["fill_job"]["memory_scope"] == how, body
    out = fill_tools._fill_error(  # pylint: disable=protected-access
        httpx.HTTPStatusError("404", request=resp.request, response=resp)
    )
    assert out is not None
    line = _line(out, how)
    assert "a step on one of the job's sorries" in line, line
    assert not any(w in line for w in CALL_WORDS), line
    assert "This call's prover" not in _said(out), out["advice"]


def test_a_server_built_status_of_a_helpers_memory_death_words_its_scope(monkeypatch: Any) -> None:
    sm, own, _ow, helper, help_world, text, commands = tpf._with_helper(monkeypatch)  # pylint: disable=protected-access
    tpf._on_step(own, lambda: time.sleep(0.3))  # pylint: disable=protected-access
    tpf._on_step(helper, lambda: help_world.cur.die(1, (W.ROS, W.FTR)))  # pylint: disable=protected-access
    tpf._until_over(sm, own, text=text, commands=commands, parallel=2)  # pylint: disable=protected-access
    body = sm.fill.fill_status(own.session_id)
    assert body["memory_scope"] == "prover_cap", body
    line = _line(shape(body, continuing=False), "prover_cap")
    assert "its own or a parallel helper's" in line and "a step on one of" in line, line
    assert not any(w in line for w in CALL_WORDS + RELEASE_WORDS), line
