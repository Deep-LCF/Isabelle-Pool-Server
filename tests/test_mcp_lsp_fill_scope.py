"""The LSP fill tools word a job's ``memory_scope`` as the job's own (``fill_advice.JOB_SCOPE_TEXT``).

A fill job's ``memory_scope`` (``prover_cap``, ``container``; ``gateway`` has words of its own)
reaches the agent through ``isabelle_fill_status`` and a status poll's or a cancel's 404. The
poll ran nothing, so the words say which work of the job ran out, never "this call": a step on
one of the job's sorries, or a load of its whole text (``split_end.cause``, or
``final_check.cause`` with a load run). They are chosen by the fields only (``memory_scope``, and
a memory end in ``stopped_by``, ``final_check.cause`` or a row's ``cut_by``), never by a phrase.
``prover_cap`` says to change or split the text, with no release advice; ``container`` that the
work may succeed once memory frees, and to read the memory tool first. The server-built bodies
come from the fake JVM of ``tests/prover_world.py``.
"""
from __future__ import annotations

import time
from typing import Any, Dict

import httpx
import pytest

from mcp_servers.lsp import fill_tools
from mcp_servers.lsp.fill_advice import shape
from tests import prover_world as W
from tests.fill import test_fill_memory as tpf
from tests.memory.test_memory_api import api  # noqa: F401  (fixture)

#: The job's own prover died of memory in a sledgehammer step (the 404 record's fields).
ROW = {"line": 1, "outcome": "skipped", "method": None, "tried": False, "cut_by": "memory_error",
       "reason": "not tried: the job stopped: ..."}
STEP_END = {"status": "error", "n": 1, "done": 1, "filled": 0, "results": [ROW],
            "patched_text": "lemma a: \"A\" sorry\n", "error": "the job stopped: ...",
            "stopped_by": "memory_error", "memory_scope": "prover_cap", "split_end": None,
            "final_check": {"status": "not_run", "loads": 0, "cause": "memory_error"},
            "lemmas": None}
# ... in the final load of patched_text, and in the split pass's reload
FINAL_END = {**STEP_END, "pass": 2,
             "final_check": {"status": "not_confirmed", "loads": 1, "cause": "memory_error"}}
SPLIT_END = {**STEP_END, "pass": 2, "split_end": {"cause": "memory_error", "reason": "..."},
             "final_check": {"status": "not_run", "loads": 0, "cause": "memory_error"}}
CALL_WORDS = ("this call", "This call")
RELEASE_WORDS = ("isabelle_release_idle", "isabelle_close", "release")


def _said(out: Dict[str, Any]) -> str:
    return " ".join(out.get("advice", []))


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
        body: Dict[str, Any]) -> None:
    out = shape(_with(body, "container"), continuing=False)
    line = _line(out, "container")
    assert "once memory frees" in line and "isabelle_memory_status()" in line, line
    assert not any(w in line for w in CALL_WORDS), line
    assert "memory_scope prover_cap" not in _said(out), out["advice"]


def test_the_words_are_chosen_by_the_fields_never_by_a_phrase() -> None:
    """An error or a reason that names a scope gives no scope words; ``memory_scope`` with no
    memory end in the fields gives none either (the gateway's rule)."""
    named = {**STEP_END, "memory_scope": None,
             "error": "memory_scope prover_cap; memory_scope container"}
    assert "change or split" not in _said(shape(named, continuing=False))
    calm = {**STEP_END, "stopped_by": None, "results": [{**ROW, "cut_by": None}],
            "final_check": {"status": "not_run", "loads": 0, "cause": None}}
    for scope in ("prover_cap", "container"):
        said = _said(shape(_with(calm, scope), continuing=False))
        assert f"memory_scope {scope}" not in said, said


def test_a_row_cut_by_memory_is_a_memory_end() -> None:
    body = {**STEP_END, "stopped_by": None,
            "final_check": {"status": "not_run", "loads": 0, "cause": None}}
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
        api: Any, monkeypatch: Any, how: str) -> None:  # noqa: F811
    resp = _own_death_404(api, monkeypatch, how)
    body = resp.json()
    assert resp.status_code == 404 and body["fill_job"]["memory_scope"] == how, body
    out = fill_tools._fill_error(  # pylint: disable=protected-access
        httpx.HTTPStatusError("404", request=resp.request, response=resp))
    assert out is not None
    line = _line(out, how)
    assert "a step on one of the job's sorries" in line, line
    assert not any(w in line for w in CALL_WORDS), line
    assert "This call's prover" not in _said(out), out["advice"]


def test_a_server_built_status_of_a_helpers_memory_death_words_its_scope(
        monkeypatch: Any) -> None:
    sm, own, _ow, helper, help_world, text, commands = tpf._with_helper(monkeypatch)  # pylint: disable=protected-access
    tpf._on_step(own, lambda: time.sleep(0.3))  # pylint: disable=protected-access
    tpf._on_step(helper, lambda: help_world.cur.die(1, (W.ROS, W.FTR)))  # pylint: disable=protected-access
    tpf._until_over(sm, own, text=text, commands=commands, parallel=2)  # pylint: disable=protected-access
    body = sm.fill.fill_status(own.session_id)
    assert body["memory_scope"] == "prover_cap", body
    line = _line(shape(body, continuing=False), "prover_cap")
    assert "its own or a parallel helper's" in line and "a step on one of" in line, line
    assert not any(w in line for w in CALL_WORDS + RELEASE_WORDS), line
