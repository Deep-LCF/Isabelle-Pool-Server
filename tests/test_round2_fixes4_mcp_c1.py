"""C1 of the fourth fix round, the LSP side (``BUILDER_BRIEF_ROUND2_FIXES4.md`` Part C; owner Q4:
"the server states a memory stop as a field; the LSP reads only fields, no phrases").

The server states, as fields defined once, why it stopped a fill job and why the job's final
load of patched_text did not run:

- ``stopped_by`` on the job's status body and on the 404 ``fill_job`` record: null when the job
  ended by itself, else ``memory_error``, ``cancel``, ``release``, ``close``, ``reap`` or
  ``session_lost``;
- ``final_check.cause``: null when the final load ran, else a word such as ``max_total_s``,
  ``memory_critical`` (the tier was critical and no memory error happened: not a memory error),
  ``memory_error``, ``release``, ``close``, ``reap``, ``session_lost``, ``job_error`` or
  ``load_failed``.

The LSP's advice reads these two fields only: a memory stop (``stopped_by`` or ``cause``
``memory_error``) gets no "call again" (whether a new job helps is unknown); ``memory_critical``
is worded apart (no error; check the memory facts); ``max_total_s`` as the budget. The
three-phrase list (``MEMORY_WORDS``) is gone: a phrase in ``error`` or ``reason`` changes
nothing.

Replacement round (A5; CONTRACT §2, §3): the cause is worded on the line that says the lemmas of
patched_text were not checked (``lemmas: null``), no longer on a line for rows the final check
did not confirm (no row waits on another row). The bodies are built as the contract says, with
the two fields set for one cause; the server's own words on real bodies, one per cause, are read
through the LSP in ``tests/test_round2_fixes4_join.py``. The reviewer's scratch test
``r5audit_MCP/tests/test_r5_lsp_advice.py::test_r5_c4_real_head_memory_stops_choose_the_memory_
wording``, inverted for its case (2): the critical tier with no memory error does not read "after
a memory error". Fakes only: no server."""
from __future__ import annotations

import asyncio
import copy
from typing import Any, Dict, List, Optional

import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402  (after the mcp check)
from tests import test_isolation_round as tir  # noqa: E402
from tests.test_fill_sorry_fix2 import _ans, _chain  # noqa: E402

TERMINAL = ("done", "cancelled", "error")
CALL_AGAIN = "call isabelle_fill_sorries again"
NOT_CHECKED = "The lemmas of patched_text were not checked"


def _tail(text: str) -> str:
    """A not-checked wording after its common head."""
    return text.split("own place. ", 1)[1]


@pytest.fixture(name="head")
def _head() -> Dict[str, Any]:
    """A job over whose final load did not run (CONTRACT §2, §3): rows proved at their place
    (``confirmed: null``), one not proved, ``lemmas: null``."""
    rows = [{"index": i + 10, "line": line, "outcome": outcome, "method": method, "reason": None,
             "rests_on": [], "tried": True, "cut_by": None, "confirmed": None}
            for i, (line, outcome, method) in enumerate(
                [(2, "proved", "by simp"), (4, "proved", "using a by simp"), (6, "none", None)])]
    return {"status": "done", "n": 3, "done": 3, "filled": 2, "results": rows, "lemmas": None,
            "patched_text": "theory T imports Main begin end", "error": None, "stopped_by": None,
            "stopping": False,
            "final_check": {"status": "not_run", "loads": 0, "reason": "the final load did not run",
                            "cause": None, "document_holds_patched_text": False, "note": None}}


def _fields(body: Dict[str, Any], stopped_by: Optional[str], cause: Optional[str],
            status: Optional[str] = None, final_status: Optional[str] = None) -> Dict[str, Any]:
    """``body`` with the contract's fields set for one cause (the LSP's reading of each word)."""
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


def _not_checked_line(body: Dict[str, Any]) -> str:
    lines = [a for a in fill_tools.shape(body, continuing=False)["advice"]
             if a.startswith(NOT_CHECKED)]
    assert len(lines) == 1, fill_tools.shape(body, continuing=False)["advice"]
    return lines[0]


# ------------------------------------------------------------------ the not-checked line


@pytest.mark.parametrize("stopped_by,cause,status,final_status", [
    ("memory_error", "memory_error", "error", "not_run"),   # a memory error stopped the job
    (None, "memory_error", "done", "not_confirmed"),       # the final load ran out of memory
    ("memory_error", None, "error", "not_run"),             # either field says it
], ids=["both", "cause_only", "stopped_by_only"])
def test_c1_a_memory_stop_gets_no_call_again(head, stopped_by, cause, status, final_status):
    body = _fields(head, stopped_by, cause, status, final_status)
    line = _not_checked_line(body)
    print("C1 memory:", line)
    assert line.endswith(_tail(fill_advice.NOT_CHECKED_MEMORY))
    assert CALL_AGAIN not in _advice(body)
    assert "unknown" in line and "isabelle_memory_status()" in line


def test_c1_memory_critical_is_worded_apart(head):
    """The tier was critical and no memory error happened: not "after a memory error"; the
    memory facts are the check."""
    body = _fields(head, None, "memory_critical", "done", "not_run")
    line = _not_checked_line(body)
    print("C1 critical:", line)
    assert "after a memory error" not in line and "no memory error happened" in line
    assert "critical" in line and "isabelle_memory_status()" in line


def test_c1_max_total_s_is_worded_as_the_budget(head):
    body = _fields(head, None, "max_total_s", "done", "not_run")
    line = _not_checked_line(body)
    print("C1 budget:", line)
    assert "max_total_s ran out" in line and "larger max_total_s" in line
    assert CALL_AGAIN in line and "memory" not in line


@pytest.mark.parametrize("stopped_by,cause,status", [
    ("release", "release", "cancelled"), ("close", "close", "cancelled"),
    ("reap", "reap", "cancelled"), (None, "job_error", "error"), (None, "load_failed", "done"),
    ("cancel", "load_failed", "cancelled"),
])
def test_c1_every_other_cause_gets_the_plain_line(head, stopped_by, cause, status):
    body = _fields(head, stopped_by, cause, status, "not_run")
    line = _not_checked_line(body)
    assert line.endswith(_tail(fill_advice.NOT_CHECKED)) and "memory" not in line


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
    assert _not_checked_line(body).endswith(_tail(fill_advice.NOT_CHECKED))


def test_c1_a_memory_field_with_no_memory_phrase_is_a_memory_stop(head):
    body = _fields(head, None, "memory_error", "done", "not_confirmed")
    body["error"], body["final_check"]["reason"] = None, "the load gave no answer"
    assert CALL_AGAIN not in _advice(body)
    assert "isabelle_memory_status()" in _not_checked_line(body)


# --------------------------------------------------- rows the server never tried (status error)


def _untried(body: Dict[str, Any], why: str) -> Dict[str, Any]:
    """``body`` with its third row never tried: the server stopped the job before it (its C3
    fields: ``tried: false``, ``cut_by`` the stop's word, ``job_error`` for the job's own)."""
    out = copy.deepcopy(body)
    out["results"][2].update(outcome="skipped", method=None, reason=f"not tried: {why}",
                             confirmed=None, tried=False,
                             cut_by=out.get("stopped_by") or "job_error")
    out["status"] = "error"
    return out


def _stopped_line(body: Dict[str, Any]) -> str:
    advice = fill_tools.shape(body, continuing=False)["advice"]
    lines = [a for a in advice if "before line(s) [6] were tried" in a]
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
    """A real job's body with the fields the server states (or, where it does not yet, sets them
    as the contract says): ``memory`` - a memory error stopped it; ``lemmas: null`` - its final
    load gave no record."""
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
    out.setdefault("lemmas", None)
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
        assert "isabelle_memory_status()" in text
    assert CALL_AGAIN not in text1.replace("whether and when to call", "")
    assert "unknown after a memory error" in text1
    assert "after a memory error" not in text2 and "no memory error" in text2
