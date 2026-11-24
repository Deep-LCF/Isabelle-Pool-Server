"""C1 of the fourth fix round, the LSP side (``BUILDER_BRIEF_ROUND2_FIXES4.md`` Part C; owner Q4:
"the server states a memory stop as a field; the LSP reads only fields, no phrases").

The server states, as fields defined once, why it stopped a fill job and why the job's final
check did not confirm its rows:

- ``stopped_by`` on the job's status body and on the 404 ``fill_job`` record: null when the job
  ended by itself, else ``memory_error``, ``cancel``, ``release``, ``close``, ``reap`` or
  ``session_lost``;
- ``final_check.cause``: null when the check confirmed or was not needed, else ``max_total_s``,
  ``memory_critical`` (the tier was critical and no memory error happened: not a memory error),
  ``memory_error``, ``release``, ``close``, ``reap``, ``session_lost``, ``job_error``,
  ``load_failed`` or ``second_check``.

The LSP's advice reads these two fields only: a memory stop (``stopped_by`` or ``cause``
``memory_error``) gets no "call again" (whether a new job helps is unknown); ``memory_critical``
is worded apart (no error; check the memory facts); ``max_total_s`` as the budget; a server
older than the fields gets the neutral wording. The three-phrase list (``MEMORY_WORDS``) is gone:
a phrase in ``error`` or ``reason`` changes nothing.

The bodies are HEAD's: made by the server's own fill job on fakes (``tests.test_fill_sorry_fix2``
chains, ``fill_final.ended_record`` for the 404 record), with the two fields set as the contract
says; where the server already sets a field (the FILL helper's C1), the test checks its word
instead. The reviewer's scratch test ``r5audit_MCP/tests/test_r5_lsp_advice.py::
test_r5_c4_real_head_memory_stops_choose_the_memory_wording``, inverted for its case (2): the
critical tier with no memory error no longer reads "after a memory error". Fakes only: no
server."""
from __future__ import annotations

import asyncio
import copy
from typing import Any, Dict, List, Optional

import httpx
import pytest

pytest.importorskip("mcp")
pytestmark = pytest.mark.usefixtures("c3_row_fields")  # the server's C3 row fields (tests/fixes5_row_fields.py)

from mcp_servers.lsp import fill_tools  # noqa: E402  (after the mcp check)
from tests import test_isolation_round as tir  # noqa: E402
from tests.test_fill_sorry_check import _run_job  # noqa: E402
from tests.test_fill_sorry_fix2 import THREE_PATCHED, _ans, _chain  # noqa: E402
from tests.fixes5_row_fields import add_row_fields  # noqa: E402

TERMINAL = ("done", "cancelled", "error")
CALL_AGAIN = "call isabelle_fill_sorries again: the proofs they rested on are then in the file"


def _unconfirmed_body() -> Dict[str, Any]:
    """HEAD's own body of a job whose final check did not confirm b and c (they rest on the
    job's proof of a): the final load timed out, so the check could not read them."""
    sess = _chain({}, report=dict(THREE_PATCHED, timed_out=True))
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    assert [r["outcome"] for r in body["results"]] == ["proved", "rests_on_sorry", "rests_on_sorry"]
    return body


@pytest.fixture(scope="module", name="head")
def _head() -> Dict[str, Any]:
    return add_row_fields(_unconfirmed_body())  # the fifth fix round's C3 row fields


def _fields(body: Dict[str, Any], stopped_by: Optional[str], cause: Optional[str],
            status: Optional[str] = None, final_status: Optional[str] = None) -> Dict[str, Any]:
    """``body`` with the contract's fields set for one cause (the LSP's reading of each word). The
    server's own words on real bodies, one per cause, are checked through the LSP in
    ``tests/test_round2_fixes4_join.py`` (the join with the FILL helper's C1)."""
    out = copy.deepcopy(body)
    out["stopped_by"] = stopped_by
    final = out.get("final_check") or {}
    final["cause"] = cause
    if final_status:
        final["status"] = final_status
    out["final_check"] = final
    if status:
        out["status"] = status
    return out


def _older(body: Dict[str, Any]) -> Dict[str, Any]:
    """The same body from a server older than the fields."""
    out = copy.deepcopy(body)
    out.pop("stopped_by", None)
    (out.get("final_check") or {}).pop("cause", None)
    return out


def _advice(body: Dict[str, Any]) -> str:
    return " ".join(fill_tools.shape(body, continuing=False)["advice"])


def _final_line(body: Dict[str, Any]) -> str:
    lines = [a for a in fill_tools.shape(body, continuing=False)["advice"]
             if a.startswith("The server's final check of patched_text did not confirm")]
    assert len(lines) == 1, fill_tools.shape(body, continuing=False)["advice"]
    return lines[0]


# ------------------------------------------------------------------ the final check's line


@pytest.mark.parametrize("stopped_by,cause,status,final_status", [
    ("memory_error", "memory_error", "error", "not_run"),   # a memory error stopped the job
    (None, "memory_error", "done", "not_confirmed"),       # the final load ran out of memory
    ("memory_error", None, "error", "not_run"),             # either field says it
], ids=["both", "cause_only", "stopped_by_only"])
def test_c1_a_memory_stop_gets_no_call_again(head, stopped_by, cause, status, final_status):
    body = _fields(head, stopped_by, cause, status, final_status)
    line = _final_line(body)
    print("C1 memory:", line)
    assert line.endswith(fill_tools.FINAL_UNCONFIRMED_MEMORY.split("{why}): ", 1)[1])
    assert CALL_AGAIN not in _advice(body)
    assert "unknown" in line and "isabelle_memory_status()" in line


def test_c1_memory_critical_is_worded_apart(head):
    """The tier was critical and no memory error happened: not "after a memory error"; the
    memory facts are the check."""
    body = _fields(head, None, "memory_critical", "done", "not_run")
    line = _final_line(body)
    print("C1 critical:", line)
    assert "after a memory error" not in line and "no memory error happened" in line
    assert "critical" in line and "isabelle_memory_status()" in line
    assert CALL_AGAIN not in line


def test_c1_max_total_s_is_worded_as_the_budget(head):
    body = _fields(head, None, "max_total_s", "done", "not_run")
    line = _final_line(body)
    print("C1 budget:", line)
    assert "max_total_s" in line.split("):", 1)[1] and "larger max_total_s" in line
    assert "call isabelle_fill_sorries again" in line and "memory" not in line


@pytest.mark.parametrize("stopped_by,cause,status", [
    ("release", "release", "cancelled"), ("close", "close", "cancelled"),
    ("reap", "reap", "cancelled"), (None, "job_error", "error"), (None, "load_failed", "done"),
    ("cancel", "load_failed", "cancelled"),
])
def test_c1_every_other_cause_gets_call_again(head, stopped_by, cause, status):
    body = _fields(head, stopped_by, cause, status, "not_run")
    line = _final_line(body)
    assert line.endswith(CALL_AGAIN + ".") and "memory" not in line


def test_c1_the_session_lost_record_through_the_lsp(head):
    """The 404 ``fill_job`` record of a discard (``fill_final.ended_record`` on a running body,
    as ``discard_dead`` builds it): its fields say ``session_lost``; the advice is the plain
    final-check line and the lost-session line, no memory words."""
    from server.app.services import fill_final  # pylint: disable=import-outside-toplevel
    from tests.test_round2_fixes3_join import _bodies_during_the_final_check  # pylint: disable=import-outside-toplevel
    running = [b for b in _bodies_during_the_final_check()
               if any(r["outcome"] == "awaiting_check" for r in b["results"])][0]
    record = _fields(fill_final.ended_record(running, "the job stopped: its prover process died"),
                     "session_lost", "session_lost")
    req = httpx.Request("GET", "http://t/api/v1/sessions/x/fill_sorries")
    resp = httpx.Response(404, json={"error": "session_gone", "detail": "prover died",
                                     "state": "discarded", "retry": "new_session",
                                     "fill_job": record}, request=req)
    out = fill_tools._fill_error(httpx.HTTPStatusError("404", request=req, response=resp))  # pylint: disable=protected-access
    text = " ".join(out["advice"])
    print("C1 session_lost:", out["advice"])
    assert out["stopped_by"] == "session_lost" and "memory" not in text
    assert CALL_AGAIN in text and "opens the file on a new session" in text


# ------------------------------------------------------------- fields, never phrases


def test_c1_the_phrase_list_is_gone():
    assert not hasattr(fill_tools, "MEMORY_WORDS")


@pytest.mark.parametrize("error,reason", [
    ("stopped by a memory error (a step ran out of memory)", "memory is critical"),
    (None, "the load ran out of memory (Out of memory); the document was reset"),
])
def test_c1_a_memory_phrase_with_a_field_that_says_otherwise_changes_nothing(head, error, reason):
    """The fields say a release ended the job; a memory phrase in ``error`` or ``reason``
    (a goal can quote one) does not make it a memory stop."""
    body = _fields(head, "release", "release", "cancelled", "not_run")
    body["error"], body["final_check"]["reason"] = error, reason
    assert _final_line(body).endswith(CALL_AGAIN + ".")


def test_c1_a_memory_field_with_no_memory_phrase_is_a_memory_stop(head):
    body = _fields(head, None, "memory_error", "done", "not_confirmed")
    body["error"], body["final_check"]["reason"] = None, "the load gave no answer"
    assert CALL_AGAIN not in _advice(body) and "isabelle_memory_status()" in _final_line(body)


@pytest.mark.parametrize("error,reason", [
    ("stopped by a memory error (a step ran out of memory)", "every session is suspended after a memory error"),
    (None, "memory is critical"),
    (None, "the load timed out (load_timeout 120 s)"),
])
def test_c1_an_older_server_gets_the_neutral_wording(head, error, reason):
    """No ``stopped_by``, no ``final_check.cause``: whatever its phrases say, the line is the
    neutral one (no "call again", no memory claim)."""
    body = _older(_fields(head, None, "load_failed", "done", "not_confirmed"))
    body["error"], body["final_check"]["reason"] = error, reason
    line = _final_line(body)
    print("C1 older:", line)
    assert line.endswith(fill_tools.FINAL_UNCONFIRMED_NEUTRAL.split("{why}): ", 1)[1])
    assert CALL_AGAIN not in line


# --------------------------------------------------- rows the server never tried (status error)


def _untried(body: Dict[str, Any], why: str) -> Dict[str, Any]:
    """``body`` with its third row never tried: the server stopped the job before it (its C3
    fields: ``tried: false``, ``cut_by`` the stop's word, ``job_error`` for the job's own)."""
    out = copy.deepcopy(body)
    out["results"][2].update(outcome="skipped", method=None, reason=f"not tried: {why}",
                             confirmed=None, depends_on=[], tried=False,
                             cut_by=out.get("stopped_by") or "job_error")
    out["status"] = "error"
    return out


def _stopped_line(body: Dict[str, Any]) -> str:
    advice = fill_tools.shape(body, continuing=False)["advice"]
    lines = [a for a in advice if "before line(s) [3] were tried" in a]
    assert len(lines) == 1, advice
    return lines[0]


def test_c1_untried_rows_of_a_memory_stop_read_the_field(head):
    body = _untried(_fields(head, "memory_error", "memory_error", "error", "not_run"),
                    "the job stopped (a step of another session failed)")  # no memory phrase
    line = _stopped_line(body)
    print("C1 untried, memory:", line)
    assert "unknown" in line and "isabelle_memory_status()" in line
    assert "call isabelle_fill_sorries again" not in line.replace("whether and when to call", "")


@pytest.mark.parametrize("stopped_by", ["release", "close", "reap", "session_lost"])
def test_c1_untried_rows_of_another_stop_name_it(head, stopped_by):
    body = _untried(_fields(head, stopped_by, stopped_by, "error", "not_run"),
                    "stopped by a memory error")  # a phrase, not the field: not a memory stop
    line = _stopped_line(body)
    assert stopped_by in line and "memory" not in line


def test_c1_untried_rows_of_an_older_server_get_the_neutral_wording(head):
    body = _older(_untried(_fields(head, None, None, "error", "not_run"),
                           "the job stopped (stopped by a memory error)"))
    body["error"] = "stopped by a memory error (a step ran out of memory)"
    line = _stopped_line(body)
    print("C1 untried, older:", line)
    assert "stopped_by" in line and "call isabelle_fill_sorries again" not in line


def test_c1_the_tool_result_carries_stopped_by(head):
    out = fill_tools.shape(_fields(head, "memory_error", "memory_error", "error", "not_run"), False)
    assert out["stopped_by"] == "memory_error" and out["final_check"]["cause"] == "memory_error"


# ------------------------------------------- the reviewer's real HEAD flows (scratch, inverted)


def _set_fields_of_real(body: Dict[str, Any], memory: bool,
                        cause: Optional[str] = None) -> Dict[str, Any]:
    """A real job's body with the fields the server states (or, before the FILL helper's C1,
    sets them as the contract says): ``memory`` - a memory error stopped it."""
    out = copy.deepcopy(body)
    final = out.get("final_check") or {}
    if memory:
        if "stopped_by" in out or "cause" in final:  # the server's own words: a memory stop
            assert "memory_error" in (out.get("stopped_by"), final.get("cause")), (out, final)
        else:
            out["stopped_by"], final["cause"] = "memory_error", "memory_error"
    else:
        if "stopped_by" in out:
            assert out["stopped_by"] is None, out["stopped_by"]
        if "cause" in final:
            assert final["cause"] == cause, final["cause"]
        out.setdefault("stopped_by", None)
        final.setdefault("cause", cause)
    out["final_check"] = final
    return out


def test_c1_real_head_memory_stop_and_critical_tier_are_told_apart():
    """(1) a suspension begins during the first final load: a memory stop, the memory wording;
    (2) the tier turns critical as the last step ends, no memory error: worded apart (the
    reviewer's case (2) read "after a memory error")."""
    import threading  # pylint: disable=import-outside-toplevel
    from server.app.services import memory_suspension  # pylint: disable=import-outside-toplevel
    from tests.test_round2_fixes3_a4 import _slow_loads, _until  # pylint: disable=import-outside-toplevel

    sess = _chain({(2, "using a by simp"): _ans(rests=["x"]), (5, "using b by simp"): _ans()})
    starts: List[float] = []
    _slow_loads(sess, starts)

    async def go1() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        mgr._lock, mgr._lru = threading.Lock(), {sess.session_id: sess}  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: len(starts) >= 1)
        mgr.memory.last_state = "critical"
        memory_suspension.suspend_all(mgr, "a step of another session ran out of memory (Out of memory)")
        await _until(lambda: job.status in TERMINAL)
        return job

    body1 = _set_fields_of_real(asyncio.run(go1()).to_dict(), memory=True)
    sess2 = _chain({(2, "using a by simp"): _ans(), (5, "using b by simp"): _ans()})
    plain, holder = sess2.hammer, {}

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        out = plain(s, i, g, isar)
        if i == 4:
            holder["mgr"].memory.last_state = "critical"
        return out

    sess2.hammer = hammer

    async def go2() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        holder["mgr"] = mgr
        job = tir._start(mgr, sess2, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body2 = _set_fields_of_real(asyncio.run(go2()).to_dict(), memory=False, cause="memory_critical")
    text1, text2 = _advice(body1), _advice(body2)
    print("C1 real (1):", text1)
    print("C1 real (2):", text2)
    for text in (text1, text2):
        assert "isabelle_memory_status()" in text and CALL_AGAIN not in text
    assert "unknown after a memory error" in text1
    assert "after a memory error" not in text2 and "no memory error" in text2
