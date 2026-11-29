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
import json
from typing import Any, Dict, List, Optional

import httpx
import pytest

pytest.importorskip("mcp")

from mcp_servers.lsp import fill_advice, fill_tools  # noqa: E402  (after the mcp check)
from server.app.fill import fill_ends  # noqa: E402
from tests.fill import test_fill_ends as c1  # noqa: E402
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_delete_memory_death import _delete_route  # noqa: E402
from tests.fill.test_fill_final import THREE_PATCHED, _ans, _chain  # noqa: E402
from tests.fill.test_fill_sorry_check import _run_job  # noqa: E402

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
    rows = [
        {
            "index": i + 10,
            "line": line,
            "outcome": outcome,
            "method": method,
            "reason": None,
            "rests_on": [],
            "tried": True,
            "cut_by": None,
            "confirmed": None,
        }
        for i, (line, outcome, method) in enumerate(
            [(2, "proved", "by simp"), (4, "proved", "using a by simp"), (6, "none", None)]
        )
    ]
    return {
        "status": "done",
        "n": 3,
        "done": 3,
        "filled": 2,
        "results": rows,
        "lemmas": None,
        "patched_text": "theory T imports Main begin end",
        "error": None,
        "stopped_by": None,
        "stopping": False,
        "final_check": {
            "status": "not_run",
            "loads": 0,
            "reason": "the final load did not run",
            "cause": None,
            "document_holds_patched_text": False,
            "note": None,
        },
    }


def _fields(
    body: Dict[str, Any],
    stopped_by: Optional[str],
    cause: Optional[str],
    status: Optional[str] = None,
    final_status: Optional[str] = None,
) -> Dict[str, Any]:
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
    lines = [
        a for a in fill_tools.shape(body, continuing=False)["advice"] if a.startswith(NOT_CHECKED)
    ]
    assert len(lines) == 1, fill_tools.shape(body, continuing=False)["advice"]
    return lines[0]


# ------------------------------------------------------------------ the not-checked line


@pytest.mark.parametrize(
    "stopped_by,cause,status,final_status",
    [
        ("memory_error", "memory_error", "error", "not_run"),  # a memory error stopped the job
        (None, "memory_error", "done", "not_confirmed"),  # the final load ran out of memory
        ("memory_error", None, "error", "not_run"),  # either field says it
    ],
    ids=["both", "cause_only", "stopped_by_only"],
)
def test_c1_a_memory_stop_gets_no_call_again(head, stopped_by, cause, status, final_status):
    body = _fields(head, stopped_by, cause, status, final_status)
    line = _not_checked_line(body)
    print("C1 memory:", line)
    assert line.endswith(_tail(fill_advice.NOT_CHECKED_MEMORY))
    assert CALL_AGAIN not in _advice(body)
    assert "unknown" in line and "isabelle_memory_status()" in line


def test_c1_max_total_s_is_worded_as_the_budget(head):
    body = _fields(head, None, "max_total_s", "done", "not_run")
    line = _not_checked_line(body)
    print("C1 budget:", line)
    assert "max_total_s ran out" in line and "larger max_total_s" in line
    assert CALL_AGAIN in line and "memory" not in line


@pytest.mark.parametrize(
    "stopped_by,cause,status",
    [
        ("release", "release", "cancelled"),
        ("close", "close", "cancelled"),
        ("reap", "reap", "cancelled"),
        (None, "job_error", "error"),
        (None, "load_failed", "done"),
        ("cancel", "load_failed", "cancelled"),
    ],
)
def test_c1_every_other_cause_gets_the_plain_line(head, stopped_by, cause, status):
    body = _fields(head, stopped_by, cause, status, "not_run")
    line = _not_checked_line(body)
    assert line.endswith(_tail(fill_advice.NOT_CHECKED)) and "memory" not in line


# ------------------------------------------------------------- fields, never phrases


def test_c1_the_phrase_list_is_gone():
    assert not hasattr(fill_tools, "MEMORY_WORDS")


@pytest.mark.parametrize(
    "error,reason",
    [
        ("stopped by a memory error (a step ran out of memory)", "memory is critical"),
        (None, "the load ran out of memory (Out of memory); the document was reset"),
    ],
)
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
    out["results"][2].update(
        outcome="skipped",
        method=None,
        reason=f"not tried: {why}",
        confirmed=None,
        tried=False,
        cut_by=out.get("stopped_by") or "job_error",
    )
    out["status"] = "error"
    return out


def _stopped_line(body: Dict[str, Any]) -> str:
    advice = fill_tools.shape(body, continuing=False)["advice"]
    lines = [a for a in advice if "before line(s) [6] were tried" in a]
    assert len(lines) == 1, advice
    return lines[0]


def test_c1_untried_rows_of_a_memory_stop_read_the_field(head):
    body = _untried(
        _fields(head, "memory_error", "memory_error", "error", "not_run"),
        "the job stopped (a step of another session failed)",
    )  # no memory phrase
    line = _stopped_line(body)
    print("C1 untried, memory:", line)
    assert "unknown" in line and "isabelle_memory_status()" in line
    assert "call isabelle_fill_sorries again" not in line.replace("whether and when to call", "")


@pytest.mark.parametrize("stopped_by", ["release", "close", "reap", "session_lost"])
def test_c1_untried_rows_of_another_stop_name_it(head, stopped_by):
    body = _untried(
        _fields(head, stopped_by, stopped_by, "error", "not_run"), "stopped by a memory error"
    )  # a phrase, not the field: not a memory stop
    line = _stopped_line(body)
    assert stopped_by in line and "memory" not in line


def test_c1_untried_rows_of_an_older_server_get_the_neutral_wording(head):
    body = _older(
        _untried(
            _fields(head, None, None, "error", "not_run"),
            "the job stopped (stopped by a memory error)",
        )
    )
    body["error"] = "stopped by a memory error (a step ran out of memory)"
    line = _stopped_line(body)
    print("C1 untried, older:", line)
    assert "stopped_by" in line and "call isabelle_fill_sorries again" not in line


def test_c1_the_tool_result_carries_stopped_by(head):
    out = fill_tools.shape(_fields(head, "memory_error", "memory_error", "error", "not_run"), False)
    assert out["stopped_by"] == "memory_error" and out["final_check"]["cause"] == "memory_error"


# Fourth fix round, where C1's two halves meet: the LSP's fill advice on REAL server bodies, one
# per cause (the brief's C1 test: "the LSP's answer on real HEAD bodies for each cause"). The
# bodies come from the server's own fill job on the fakes of its tests (the FILL helper's C1 tests,
# ``tests/test_round2_fixes4_c1.py``); the LSP reads only ``stopped_by`` and ``final_check.cause``.
# The MCP helper's tests check the LSP's reading of each word on a body with that word set.
#
# Replacement round (A5): the cause is worded on the line that says the lemmas were not checked
# (``lemmas: null``, CONTRACT §2). A body from a server before the lemma verdicts gets ``lemmas:
# null`` as the contract states it for a job whose final load gave no record; the server's own
# ``stopped_by`` and ``cause`` words are still checked as it wrote them.


def _ended(body: Dict[str, Any], stopped_by: Any, cause: str) -> Dict[str, Any]:
    assert (body["stopped_by"], body["final_check"]["cause"]) == (stopped_by, cause), (
        body["stopped_by"],
        body["final_check"],
    )
    body.setdefault("lemmas", None)  # no lemma record: the final load did not run or failed
    return body


def test_join_a_final_load_that_timed_out_reads_the_plain_not_checked_line():
    body = _ended(
        _run_job(
            _chain(report=dict(THREE_PATCHED, timed_out=True)), tir.THREE, tir.THREE_CMDS, try0_s=1
        ).to_dict(),
        None,
        "load_failed",
    )
    (line,) = [
        a for a in fill_tools.shape(body, continuing=False)["advice"] if a.startswith(NOT_CHECKED)
    ]
    assert line.endswith(fill_advice.NOT_CHECKED.split("own place. ", 1)[1]), line
    assert "memory" not in line


def test_join_a_memory_error_at_critical_reads_no_call_again():
    sess = c1._OomSess(  # pylint: disable=protected-access
        {
            (0, "by simp"): c1._ans(),  # pylint: disable=protected-access
            (2, "using a by simp"): c1._ans(),
        },
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=c1._hammer({2: "using a by simp"}),
    )

    async def go() -> Any:
        mgr = c1._CriticalMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await c1._until(lambda: job.status in c1.TERMINAL)  # pylint: disable=protected-access
        return job.to_dict()

    body = _ended(asyncio.run(go()), None, "memory_error")  # the load's own error (①)
    text = _advice(body)
    assert CALL_AGAIN not in text and "unknown" in text and "isabelle_memory_status()" in text, text


@pytest.mark.parametrize(
    "by",
    [fill_ends.StoppedBy.RELEASE, fill_ends.StoppedBy.CLOSE, fill_ends.StoppedBy.REAP],
    ids=lambda b: b.value,
)
def test_join_a_release_a_close_and_the_reap_read_as_themselves(by):
    body = _ended(c1._stopped(False, stopped_by=by), by.value, by.value)  # pylint: disable=protected-access
    text = _advice(body)
    assert "after a memory error" not in text and "no memory error happened" not in text, text


def test_join_max_total_s_reads_as_the_budget():
    sess = c1._chain()  # pylint: disable=protected-access
    slow, clock = sess.hammer, c1.FakeClock()

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        if i == 4:
            clock.advance(0.7)
        return slow(s, i, g, isar)

    sess.hammer = hammer

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = clock.sync(
            tir._start(  # pylint: disable=protected-access
                mgr,
                sess,
                tir.THREE,
                tir.THREE_CMDS,
                try0_s=1,
                max_total_s=0.5,
            )
        )
        await c1._until(lambda: job.status in c1.TERMINAL)  # pylint: disable=protected-access
        return job.to_dict()

    with clock:
        body = _ended(asyncio.run(go()), None, "max_total_s")
    text = _advice(body)
    assert "max_total_s" in text and "memory error" not in text, text


# C2 of the fifth fix round, the LSP side (``BUILDER_BRIEF_ROUND2_FIXES5.md`` Part C; owner Q5,
# re-audit FILLEND6-1).
#
# The server side (another helper's): the job's own memory error sets ``final_check.cause:
# memory_error`` whatever ``stopped_by`` says (``stopped_by`` stays ``cancel`` after a DELETE), and
# a DELETE whose session was discarded during it answers 404 ``session_gone`` whose body carries
# ``fill_job``, the job's record.
#
# The LSP's cancel tool (and its status tool) read that record: the result is the job's last state,
# and after ``memory_error`` the advice suggests no new job: whether one helps is unknown (owner
# M3). Before, the 404's own line said "isabelle_fill_sorries(file_path) opens the file on a new
# session, if you call it again for the rest" whatever the record said.
#
# The reviewer's scratch tests ``r6audit_FILLEND/test_r6_fillend.py::test_t1_…`` and
# ``::test_t1b_…`` printed this advice on the record (the server half is the FILL helper's); here
# the record is built as the contract says (the replacement round's §2, §3), with the fields of a
# DELETE followed by the memory death. Fakes only: no server.

AGAIN = "if you call it again for the rest"


RECORD_ERROR = (
    "the job stopped: its prover process died (error_kind prover_died), so the server "
    "discarded it; the job's prover ran out of memory and died (Run out of store - "
    "interrupting threads)"
)


def _record(stopped_by: str, cause: str, error: str = RECORD_ERROR) -> Dict[str, Any]:
    """The 404 ``fill_job`` record of a job whose session was discarded, as the replacement
    round's contract states it (§2, §3): a proved row no final load confirmed (``confirmed:
    null``), a row never tried, ``lemmas: null``, and the end's fields. (It was built from a
    running body with an ``awaiting_check`` row, an outcome the contract removed; the real
    DELETE route's record is read in ``tests/test_round2_fixes5_join_mcp.py``.)"""
    rows = [
        {
            "index": 3,
            "line": 2,
            "outcome": "proved",
            "method": "by simp",
            "reason": None,
            "rests_on": [],
            "tried": True,
            "cut_by": None,
            "confirmed": None,
        },
        {
            "index": 5,
            "line": 4,
            "outcome": "skipped",
            "method": None,
            "reason": f"not tried: {error}",
            "rests_on": [],
            "tried": False,
            "cut_by": stopped_by,
            "confirmed": None,
        },
    ]
    return {
        "status": "error",
        "n": 2,
        "done": 2,
        "filled": 1,
        "results": rows,
        "lemmas": None,
        "patched_text": "theory T imports Main begin end",
        "error": error,
        "stopped_by": stopped_by,
        "stopping": False,
        "final_check": {
            "status": "not_run",
            "loads": 0,
            "reason": error,
            "cause": cause,
            "document_holds_patched_text": False,
            "note": None,
        },
    }


def _gone(record: Dict[str, Any], method: str) -> httpx.HTTPStatusError:
    req = httpx.Request(method, "http://t/api/v1/sessions/s1/fill_sorries")
    resp = httpx.Response(
        404,
        json={
            "error": "session_gone",
            "state": "discarded",
            "retry": "new_session",
            "fill_job": record,
            "detail": "session s1 ended 0 s ago: its prover died",
        },
        request=req,
    )
    return httpx.HTTPStatusError("404", request=req, response=resp)


@pytest.fixture(name="lsp")
def _lsp():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    from tests.mcp.lsp.test_lsp_connections import LspFake, _clear  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, LspFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def _through(lsp, tmp_path, tool: str, record: Dict[str, Any]) -> Dict[str, Any]:
    """Open the file, start a job, then let ``tool`` meet the 404 with ``record``."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from tests.mcp.lsp.test_lsp_connections import _thy  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    f = _thy(tmp_path, "CG")
    json.loads(asyncio.run(lsp_app.isabelle_open(file_path=f)))
    json.loads(asyncio.run(fill_tools.isabelle_fill_sorries(file_path=f, patience_s=0.0)))

    async def gone(sid, lease_id=None):
        raise _gone(record, "DELETE" if tool == "isabelle_fill_cancel" else "GET")

    fake.fill_cancel = gone
    fake.fill_status = gone
    out = json.loads(asyncio.run(getattr(fill_tools, tool)(file_path=f)))
    out["_lost"] = pool.peek_binding(f).lost
    return out


@pytest.mark.parametrize("tool", ["isabelle_fill_cancel", "isabelle_fill_status"])
def test_c2_a_delete_then_a_memory_death_advises_no_new_job(lsp, tmp_path, tool):
    """FILLEND6-1: the record says ``stopped_by: cancel`` and ``final_check.cause:
    memory_error``. The tool shows the record, drops the session, and its advice suggests no new
    job (no "call again", no "if you call it again"): whether one helps is unknown."""
    out = _through(lsp, tmp_path, tool, _record("cancel", "memory_error"))
    text = " ".join(out["advice"]).replace("whether and when to call", "")  # a choice left open
    print("C2", tool, out["advice"])
    assert out["error"] == "session_gone" and out["_lost"] is True
    assert out["stopped_by"] == "cancel" and out["final_check"]["cause"] == "memory_error"
    assert AGAIN not in text and CALL_AGAIN not in text
    assert "unknown" in text and "isabelle_memory_status()" in text
    assert fill_advice.memory_stop(out)


def test_c2_a_memory_cut_row_alone_also_says_unknown(lsp, tmp_path):
    """A record whose only memory word is a row's ``cut_by`` (C3): no new job advised either."""
    record = _record("cancel", "session_lost", "the job stopped: its session was lost")
    record["results"][-1].update(
        outcome="skipped",
        method=None,
        confirmed=None,
        reason="not tried",
        tried=False,
        cut_by="memory_error",
    )
    text = " ".join(_through(lsp, tmp_path, "isabelle_fill_cancel", record)["advice"])
    assert AGAIN not in text and "unknown" in text
    assert CALL_AGAIN not in text.replace("whether and when to call", "")


def test_c2_control_a_lost_session_without_a_memory_error_offers_a_new_session(lsp, tmp_path):
    """No memory word in the record: the lost-session line still says that a new
    isabelle_fill_sorries opens the file on a new session."""
    out = _through(
        lsp,
        tmp_path,
        "isabelle_fill_cancel",
        _record("session_lost", "session_lost", "the job stopped: its prover died"),
    )
    text = " ".join(out["advice"])
    assert out["error"] == "session_gone" and out["_lost"] is True
    assert AGAIN in text and "memory" not in text


# Fifth fix round, the C2 join (FILLEND6-1): the LSP reads the 404 record the server's own DELETE
# route answers when the job's session dies of memory under the DELETE (the FILL helper's route
# scenario), not a record set by hand. The record says ``stopped_by: cancel`` and
# ``final_check.cause: memory_error``; the LSP's cancel and status tools show it, drop the session
# and advise no new job (whether one helps is unknown).


@pytest.mark.parametrize("tool", ["isabelle_fill_cancel", "isabelle_fill_status"])
def test_join_the_lsp_reads_the_real_delete_404_after_a_memory_death(
    monkeypatch: Any, lsp: Any, tmp_path: Any, tool: str
) -> None:
    _sess, deleted, _other = _delete_route(monkeypatch)
    assert deleted.status_code == 404, deleted.text
    record = deleted.json()["fill_job"]
    out = _through(lsp, tmp_path, tool, record)
    text = " ".join(out["advice"]).replace("whether and when to call", "")
    assert out["error"] == "session_gone" and out["_lost"] is True
    assert out["stopped_by"] == "cancel" and out["final_check"]["cause"] == "memory_error"
    assert AGAIN not in text and CALL_AGAIN not in text
    assert "unknown" in text and "isabelle_memory_status()" in text
    assert fill_advice.memory_stop(out)
