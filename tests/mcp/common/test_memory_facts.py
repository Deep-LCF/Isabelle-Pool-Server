"""The MCP's words for a prover's end (``mcp_servers/common/memory_facts``): the three shapes (a
memory 503, a 200 ``prover_died`` on a step, chunk or load, a 404 ``session_gone``), the judge's
fields (``call_ran``, ``killed_by``, ``gateway_killed_by``, ``memory_cause``, ``memory_record``)
and each ``memory_scope``'s advice. No line claims memory for a bare kill by signal 9; a memory
death found before the call ran keeps the scope's advice, said of the text that ran then."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from mcp_servers.common import memory_facts
from mcp_servers.common.memory_advice import contract_answer, memory_answer
from mcp_servers.common.registry import SessionRegistry
from mcp_servers.lsp.server import TOOLS
from tests.fakes import prover_world as W
from tests.memory.test_memory_api import FACTS, api  # noqa: F401  (fixture)

FEW = SimpleNamespace(memory_status="isabelle_memory_status")
MEMORY_CLAIMS = (
    "ran out of memory",
    "memory error",
    "died of memory",
    "OOM killer ended it",
    "OOM killer does",
)


def _said(lines: List[str]) -> str:
    return " ".join(lines)


def _memory(body: Dict[str, Any]) -> Dict[str, Any]:
    info = {
        "body": {"error": "memory_pressure", "state": "discarded", "retry": "unknown", **body},
        "detail": body.get("detail", "x"),
        "retry_after_s": None,
    }
    return memory_answer(info, SessionRegistry(), "owner", tools=TOOLS)


def _gone(body: Dict[str, Any]) -> Dict[str, Any]:
    info = {
        "body": {"error": "session_gone", "state": "discarded", "retry": "new_session", **body},
        "detail": "x",
        "retry_after_s": None,
    }
    return contract_answer(info, TOOLS)


# --- a memory death (503) -----------------------------------------------------------------------
def test_a_memory_death_found_before_the_call_keeps_the_cap_advice() -> None:
    """A kept run reached its prover's own cap and Poly/ML exited between calls; the same file's
    next sync found it dead. The text that ran then is the cause: the advice to change or split it
    stays, said of that text, and the call's own text is said never to have run."""
    out = _memory(
        {"memory_scope": "prover_cap", "call_ran": False, "memory_cause": "poly_ml_out_of_store"}
    )
    said = _said(out["advice"])
    assert "change it or split it" in said and "before this call" in said, said
    assert "never ran" in said and "needs no change" not in said, said
    assert out["call_ran"] is False and out["memory_cause"] == "poly_ml_out_of_store", out
    # said of the text that ran then, not of this call's text (its own scope words)
    assert "This call's prover" not in said and "that text fails again" in said, said


def test_a_kept_runs_memory_death_end_to_end(api: Any, monkeypatch: Any) -> None:
    """The server's answer for a kept run that died of memory between calls, worded by the MCP."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)
    s.background_since = time.time()  # the previous sync timed out and kept its run
    time.sleep(0.01)
    world.cur.die(1, (W.ROS, W.FTR))  # the kept run reached the cap: lines after the stamp
    doc = 'theory T imports Main begin\nlemma a: "True" by (sleep 30)\nend\n'
    r = api(sm).put(f"{W.U}/document", json={"text": doc}, headers=W.LEASE)
    body = r.json()
    assert r.status_code == 503 and body["memory_scope"] == "prover_cap", body
    out = memory_answer(
        {"body": body, "detail": body["detail"], "retry_after_s": None},
        SessionRegistry(),
        "owner",
        tools=TOOLS,
    )
    said = _said(out["advice"])
    assert "change it or split it" in said and "needs no change" not in said, said


def test_an_oom_kill_is_worded_as_the_containers() -> None:
    out = _memory(
        {
            "memory_scope": "container",
            "killed_by": "signal_9",
            "call_ran": True,
            "memory_cause": "kernel_oom_kill",
        }
    )
    said = _said(out["advice"])
    assert "OOM-kill count" in said and "container-wide" in said, said
    assert "memory_scope container" in said, said


def test_the_discarded_line_names_the_records() -> None:
    first = _memory({"memory_scope": "prover_cap", "memory_cause": "poly_ml_out_of_store"})[
        "advice"
    ][0]
    assert "as its records say" not in first and "memory_cause" in first, first


# --- another death (200 on a report route, 404 elsewhere) --------------------------------------
BARE = {
    "killed_by": "signal_9",
    "memory_cause": "unknown",
    "call_ran": True,
    "memory_record": None,
    "gateway_killed_by": None,
}


def test_a_bare_kill_claims_no_memory_in_a_404() -> None:
    said = _said(_gone(BARE).get("advice", []))
    assert "killed_by signal_9" in said and "cannot tell who sent" in said, said
    assert not any(c in said for c in MEMORY_CLAIMS), said


def test_a_bare_kill_claims_no_memory_on_a_report_route() -> None:
    from mcp_servers.lsp.app import _verdict  # noqa: PLC0415
    from mcp_servers.stepwise.app import _failure_lines  # noqa: PLC0415

    report = {
        "success": False,
        "error": "prover process died (...)",
        "error_kind": "prover_died",
        "state": "discarded",
        "retry": "new_session",
        **BARE,
    }
    lines = "\n".join(_failure_lines(report))
    assert "killed_by=signal_9" in lines and "memory_cause=unknown" in lines, lines
    assert "cannot tell who sent" in lines and not any(c in lines for c in MEMORY_CLAIMS), lines
    out = _verdict(report)
    assert out["killed_by"] == "signal_9" and out["memory_cause"] == "unknown", out
    said = _said(out["advice"])
    assert "cannot tell who sent" in said and not any(c in said for c in MEMORY_CLAIMS), said


def test_the_lsp_keeps_the_judges_fields_of_a_load() -> None:
    from mcp_servers.lsp.app import _verdict  # noqa: PLC0415

    out = _verdict({name: "x" for name in memory_facts.PROVER_END_FIELDS})
    for name in memory_facts.PROVER_END_FIELDS:
        assert out.get(name) == "x", (name, out)


def test_a_death_found_before_the_call_says_its_text_never_ran() -> None:
    said = _said(
        _gone({**BARE, "killed_by": None, "memory_cause": None, "call_ran": False}).get(
            "advice", []
        )
    )
    assert "call_ran false" in said and "never ran" in said, said
    assert "needs no change" not in said, said


def test_an_unread_record_is_said() -> None:
    said = _said(
        _gone({**BARE, "killed_by": None, "memory_cause": None, "memory_record": "unreadable"}).get(
            "advice", []
        )
    )
    assert "memory_record unreadable" in said, said


# --- the gateway ------------------------------------------------------------------------------
@pytest.mark.parametrize("cause", ["unknown", "kernel_oom_kill"])
def test_a_gateway_kill_is_the_gateways(cause: str) -> None:
    said = _said(
        _gone(
            {**BARE, "killed_by": None, "gateway_killed_by": "signal_9", "memory_cause": cause}
        ).get("advice", [])
    )
    assert "gateway" in said and "gateway_killed_by signal_9" in said, said
    assert "The session's prover was killed" not in said, said
    if cause == "unknown":
        assert "cannot tell who sent" in said and not any(c in said for c in MEMORY_CLAIMS), said
    else:
        assert "OOM-kill count" in said, said


def test_a_gateway_out_of_its_own_memory_is_said() -> None:
    said = _said(
        _gone({**BARE, "killed_by": None, "memory_cause": "gateway_out_of_memory"}).get(
            "advice", []
        )
    )
    assert "gateway" in said and "memory_cause gateway_out_of_memory" in said, said


# --- each scope's advice ------------------------------------------------------------------------
@pytest.mark.parametrize(
    "scope,words",
    [
        ("prover_cap", "change it or split it"),
        ("container", "once memory frees"),
        ("gateway", "every session on it ended"),
        ("unknown", "cannot tell which memory ran out"),
    ],
)
def test_each_scope_has_its_advice(scope: str, words: str) -> None:
    said = _said(memory_facts.scope_lines({"memory_scope": scope, "call_ran": True}, FEW))
    assert words in said.lower() and f"memory_scope {scope}" in said, said


@pytest.mark.parametrize("scope", ["prover_cap", "unknown"])
def test_a_scope_found_before_the_call_is_said_of_the_earlier_text(scope: str) -> None:
    said = _said(memory_facts.scope_lines({"memory_scope": scope, "call_ran": False}, FEW))
    assert f"memory_scope {scope}" in said and "before this call" in said, said
    assert "change it or split it" in said and "needs no change" not in said, said


# --- a kill after Poly/ML's line ------------------------------------------------------------------
LINE_THEN_KILL = {
    "memory_scope": "prover_cap",
    "killed_by": "signal_9",
    "memory_cause": "poly_ml_out_of_store",
    "memory_record": None,
}


def test_a_kill_after_poly_mls_line_is_worded_as_memory_by_its_record() -> None:
    """``killed_by: signal_9`` with ``memory_cause: poly_ml_out_of_store``: the prover printed its
    out-of-store record, then was killed: memory by its own record, not an unknown sender."""
    words = _said(memory_facts.prover_end_lines({**LINE_THEN_KILL, "call_ran": True}))
    assert "memory_cause unknown" not in words and "cannot tell who sent" not in words, words
    assert "out-of-store" in words and "killed_by signal_9" in words, words


def test_the_next_calls_404_after_a_line_then_a_kill_is_not_self_contradictory(
    api: Any, monkeypatch: Any
) -> None:
    """The next call's 404 carries the step's fields with ``call_ran: false``: its words say
    nothing of this call ran, so they must not place the line "during this call"."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.prover.prover_end_state.seen_alive(0)

    def step(*_a: Any, **_k: Any) -> Any:
        world.cur.die(137, lines=(W.ROS,))  # the line, then the kill (no OOM-kill count rise)
        raise RuntimeError("the prover has ended")

    s.execute_command = step  # type: ignore[method-assign]
    client = api(sm)
    client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)
    gone = client.get(f"{W.U}/subgoals", headers=W.LEASE).json()
    said = _said(memory_facts.prover_end_lines(gone))
    assert not ("Nothing of this call ran" in said and "during this call" in said), said


# --- a start failure: memory_cause unknown with no kill --------------------------------------------
def test_unknown_with_no_kill_says_the_cause_is_unknown_and_claims_no_kill() -> None:
    """``memory_cause: unknown`` is also a reset's new prover that did not start: the words say the
    server cannot tell whether memory caused the end, and name no kill and no sender."""
    said = _said(_gone({**BARE, "killed_by": None, "memory_cause": "unknown"}).get("advice", []))
    assert "memory_cause unknown" in said, said
    assert "killed" not in said and "who sent" not in said, said
    assert not any(c in said for c in MEMORY_CLAIMS), said


# --- a timed-out answer at critical memory --------------------------------------------------------
def test_a_header_timed_out_at_critical_gets_the_critical_line() -> None:
    body = {
        "error": "header_timed_out",
        "detail": "x; the header was rolled back",
        "state": "rolled_back",
        "retry": "larger_timeout",
        "memory_state": "critical",
        "heap_mb": 3000.0,
        "probe_age_s": 1.0,
    }
    out = contract_answer({"body": body, "detail": body["detail"], "retry_after_s": None}, TOOLS)
    assert "memory_state critical" in _said(out.get("advice", [])), out


def test_a_header_timed_out_below_critical_gets_no_critical_line() -> None:
    body = {
        "error": "header_timed_out",
        "detail": "x",
        "state": "rolled_back",
        "retry": "larger_timeout",
        "memory_state": "ok",
        "heap_mb": 300.0,
        "probe_age_s": 1.0,
    }
    out = contract_answer({"body": body, "detail": body["detail"], "retry_after_s": None}, TOOLS)
    assert "memory_state critical" not in _said(out.get("advice", [])), out


# --- the LSP's scratch 404 -------------------------------------------------------------------------
def _scratch_404(body: Dict[str, Any]) -> Dict[str, Any]:
    import httpx  # noqa: PLC0415

    from mcp_servers.lsp.scratch import scratch_gone  # noqa: PLC0415

    req = httpx.Request("PUT", "http://x/api/v1/sessions/abc/document")
    exc = httpx.HTTPStatusError(
        "404", request=req, response=httpx.Response(404, json=body, request=req)
    )
    return scratch_gone(exc, TOOLS)


def test_a_scratch_404_of_an_end_found_during_the_call_words_that_end() -> None:
    """A gateway end found during a scratch load (``call_ran: true``): the advice does not say
    nothing ran, and it words the end's fields."""
    out = _scratch_404(
        {
            "error": "session_gone",
            "detail": "the session ended: its gateway ended",
            "state": "discarded",
            "retry": "new_session",
            "killed_by": None,
            "gateway_killed_by": "signal_9",
            "memory_cause": "unknown",
            "memory_record": None,
            "call_ran": True,
        }
    )
    said = _said(out["advice"])
    assert out.get("call_ran") is True and out.get("gateway_killed_by") == "signal_9", out
    assert "nothing ran" not in said and "gateway" in said, said


def test_a_scratch_404_with_nothing_run_says_so() -> None:
    out = _scratch_404(
        {"error": "session_gone", "detail": "x", "state": "discarded", "retry": "new_session"}
    )
    assert "nothing ran" in _said(out["advice"]), out


# --- the stepwise MCP's lines for a death 200 ------------------------------------------------------
def test_the_stepwise_lines_of_a_death_200_claim_no_check() -> None:
    """A death 200 says no walk ran (``used_sorry`` null): the stepwise lines claim no check."""
    from mcp_servers.stepwise import app as sw  # noqa: PLC0415

    report = {
        "success": False,
        "proof_open": None,
        "used_sorry": None,
        "oracles": None,
        "failed_proofs": None,
        "error_kind": "prover_died",
        "state": "discarded",
        "retry": "new_session",
        "error": "prover process died (...)",
    }
    text = sw._render_chunk(report, True)  # pylint: disable=protected-access
    assert "used_sorry=False" not in text, text
    assert "PROVED" not in text.upper().split("NOT PROVED")[0], text


# --- the stepwise batch item of a death 200 --------------------------------------------------------
def test_a_batch_item_of_a_death_200_carries_the_judges_fields_and_words() -> None:
    import asyncio  # noqa: PLC0415

    from mcp_servers.stepwise.pool import SessionPool  # noqa: PLC0415

    class _Client:
        async def acquire_session(
            self, theories: Any, field: Any, reuse_dirty: bool = True, **_kw: Any
        ) -> Dict[str, Any]:
            return {"session_id": "s1", "lease_id": "L1"}

        async def enter_theory(
            self, sid: Any, name: Any, imports: Any = None, lease_id: Any = None
        ) -> Dict[str, Any]:
            return {"success": True}

        async def verify_chunk(
            self, sid: Any, chunk: Any, timeout: Any = None, lease_id: Any = None
        ) -> Dict[str, Any]:
            return {
                "success": False,
                "timed_out": False,
                "commands": [],
                "execution_time": 0.0,
                "error": "prover process died (...)",
                "error_kind": "prover_died",
                "state": "discarded",
                "retry": "new_session",
                "used_sorry": None,
                "oracles": None,
                "failed_proofs": None,
                **BARE,
            }

        async def close_session(self, sid: Any, lease_id: Any = None) -> Dict[str, Any]:
            return {}

    pool = SessionPool()
    pool._client = _Client()  # pylint: disable=protected-access
    (item,) = asyncio.run(
        pool.verify_batch(
            [{"name": "A", "chunk": "lemma a: True by simp"}],
            max_parallel=1,
            timeout=5.0,
            owner="c",
        )
    )
    for k in ("state", "error_kind", "retry", "killed_by", "memory_cause", "call_ran"):
        assert k in item, (k, sorted(item))
    assert "commands" not in item, sorted(item)
    said = _said(item.get("advice", []))
    assert "cannot tell who sent" in said and not any(c in said for c in MEMORY_CLAIMS), said
