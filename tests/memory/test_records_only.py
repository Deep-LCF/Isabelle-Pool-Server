"""Only Poly/ML's and Isabelle's records decide a memory error (``docs/MEMORY.md``, "A memory
error").

A memory error is Poly/ML's own out-of-store line on the prover's stderr since the call began, or,
for a dead prover, a kill by signal 9 (Isabelle's return code 137) while the cgroup's OOM-kill
count rose (``tests/test_prover_judge.py``). No message text decides it: the
message-head patterns (``ISABELLE_MEMORY_ERROR_PATTERNS``) and the ``Interrupt``-at-critical rule
are gone. ``exception Size raised`` is an ordinary failed step with Isabelle's error. The read of
Poly/ML's lines is three-way: a line, no line, or unreadable; an unreadable record is said so in
the answer (no memory word, no "not memory" either). The fill job's steps and probe read the line
too: a step whose prover printed it is that row's memory error (``cut_by: memory_error``), and the
job goes on with the next sorry.
"""

from __future__ import annotations

from types import SimpleNamespace

import asyncio
from typing import Any, List

import pytest

from server.app.memory import prover_records
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.fill import test_fill_isolation as tir
from tests.fill.test_fill_final import _ans
from tests.memory.test_memory_api import LEASE, SID, api  # noqa: F401  (fixture)
from tests.memory.test_memory_errors import _Manager, _step, _undo_session
from tests.fill.test_fill_end_record import _register
from tests.fill.test_fill_memory import NONE, STORE, _CriticalGone, _DyingSess, _until

#: the pressure test's ballast text and the error Poly/ML gives for a too-large array
BALLAST = "ML ‹val ips_garbage = length (List.tabulate (3000000, fn i => Int.toString i))›"
SIZE = 'exception Size raised (line 1 of "ML")'


def test_the_message_classifier_is_gone():
    from server.app.core.config import Memory  # noqa: PLC0415
    from server.app.memory import memory_error, memory_hooks  # noqa: PLC0415
    from server.app.smallstep import success_checker  # noqa: PLC0415

    assert not hasattr(Memory, "ERROR_PATTERNS")
    for name in ("classify_error_kind", "is_memory_head", "message_head"):
        assert not hasattr(success_checker, name), name
    for name in ("memory_error", "memory_line", "report_line", "matched", "_texts"):
        assert not hasattr(memory_error, name), name
    assert not hasattr(memory_hooks, "kind_for")


@pytest.mark.parametrize(
    "text", ["*** Out of memory", "Run out of store - interrupting threads", SIZE, "Interrupt"]
)
def test_a_failed_steps_text_alone_is_no_memory_error(api, text):
    s = _undo_session()
    s.prover.store_lines_since = lambda since: []  # type: ignore[method-assign]
    s.canned_step = SmallStepExecuteResult(
        success=False, error=text, subgoals=[], execution_time=0.1, in_node=True, inserted=True
    )
    mgr = _Manager(s)  # at critical: Interrupt was a memory error there before
    r = _step(api(mgr))
    body = r.json()
    assert r.status_code == 200 and body["success"] is False, body
    assert body["retry"] == "change_input" and body["error_kind"] is None, body
    assert text in body["error"]


def test_the_ballast_texts_size_exception_is_an_ordinary_failed_step(api):
    s = _undo_session()
    s.prover.store_lines_since = lambda since: []  # type: ignore[method-assign]
    s.canned_step = SmallStepExecuteResult(
        success=False, error=SIZE, subgoals=[], execution_time=0.1, in_node=True, inserted=True
    )
    r = api(_Manager(s)).post(
        f"/api/v1/sessions/{SID}/commands", json={"command": BALLAST}, headers=LEASE
    )
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body
    assert "exception Size raised" in body["error"] and body["state"] == "kept", body


def test_poly_mls_line_still_makes_a_memory_error(api):
    s = _undo_session()
    s.prover.store_lines_since = lambda since: [STORE]  # type: ignore[method-assign]
    s.canned_step = SmallStepExecuteResult(
        success=False,
        error="Interrupt",
        subgoals=[],
        execution_time=0.1,
        in_node=True,
        inserted=True,
    )
    body = _step(api(_Manager(s))).json()
    assert body["error"] == "memory_pressure" and STORE in body["detail"], body
    assert body["state"] == "rolled_back"


def test_an_unreadable_record_is_said_so(api):
    s = _undo_session()
    s.prover.store_lines_since = lambda since: None  # type: ignore[method-assign]  # the read failed
    s.canned_step = SmallStepExecuteResult(
        success=False,
        error="Interrupt",
        subgoals=[],
        execution_time=0.1,
        in_node=True,
        inserted=True,
    )
    body = _step(api(_Manager(s))).json()
    assert body["success"] is False and body["retry"] == "change_input", body
    assert "could not read the prover's memory record" in body["note"], body
    assert "memory_pressure" not in str(body.get("error")), body


def test_a_chunk_whose_text_says_memory_is_no_memory_error(api):
    s = _undo_session()
    s.prover.store_lines_since = lambda since: []  # type: ignore[method-assign]
    s.canned_chunk = {
        "report": {
            "success": False,
            "timed_out": False,
            "commands": [
                {
                    "i": 0,
                    "line": 1,
                    "kind": "lemma",
                    "status": "failed",
                    "messages": [{"sev": "error", "text": "*** Out of memory"}],
                }
            ],
        },
        "execution_time": 0.1,
    }
    r = api(_Manager(s)).post(
        f"/api/v1/sessions/{SID}/verify_chunk", json={"chunk": "lemma x"}, headers=LEASE
    )
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body


def test_a_load_whose_text_says_memory_is_no_memory_error(api):
    s = _undo_session()
    s.prover.store_lines_since = lambda since: []  # type: ignore[method-assign]
    s.canned_step = SmallStepExecuteResult(
        success=False, error="*** Out of memory", subgoals=[], execution_time=0.1, inserted=True
    )
    r = api(_Manager(s)).put(
        f"/api/v1/sessions/{SID}/document",
        json={"text": "theory T imports Main begin\nend\n"},
        headers=LEASE,
    )
    assert r.status_code == 200 and r.json()["retry"] == "change_input", r.json()


# --- the three-way read --------------------------------------------------------------------------


class _Raw:
    def __init__(self, out: Any) -> None:
        self.out = out

    def store_lines_since(self, ms: int) -> Any:
        if isinstance(self.out, Exception):
            raise self.out
        return self.out


def _reader(out: Any) -> Any:
    from server.app.memory.session_memory import ProverMemory  # noqa: PLC0415

    s = SimpleNamespace(status=None)  # a session stand-in, with its prover's memory
    s.prover = ProverMemory(s)
    s.session_id = "s-1"
    s.backend = type("B", (), {"raw": _Raw(out)})()
    return s


def test_the_read_is_three_way():
    line = prover_records.read_store(_reader("1700000000000\t" + STORE), 1.0)
    assert line.line == STORE and line.readable
    none = prover_records.read_store(_reader(""), 1.0)
    assert none.line is None and none.readable
    gone = prover_records.read_store(_reader(RuntimeError("Py4J")), 1.0)
    assert gone.line is None and not gone.readable


# --- the fill job's steps and probe ---------------------------------------------------------------


class _LivingSess(_DyingSess):
    """Poly/ML prints its out-of-store line in the step (or probe) that sets ``dying``; the prover
    lives."""


def _fill(where: str) -> Any:
    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        s.dying = where == "step" and i == 2
        return NONE

    sess = _LivingSess(
        {(0, "by simp"): _ans()},
        probes={0: dict(tir.ATOM, try0="by simp"), 2: tir.ATOM, 4: tir.ATOM},
        hammer=hammer,
    )
    if where == "probe":
        plain = sess.fill_queries.fill_probe_at_command

        def probe(index: int, *a: Any) -> Any:
            sess.dying = index == 2
            return plain(index, *a)

        sess.fill_queries.fill_probe_at_command = probe  # type: ignore[method-assign]

    async def go() -> Any:
        mgr = _CriticalGone()
        _register(mgr, sess)
        job = tir._start(mgr, sess, tir.THREE, tir.THREE_CMDS, try0_s=1)  # pylint: disable=protected-access
        await _until(lambda: job.task.done())
        return job

    return asyncio.run(go())


def test_a_fill_step_whose_prover_printed_the_line_is_that_rows_memory_error():
    body = _fill("step").to_dict()
    rows = body["results"]
    row_b = rows[1]
    assert row_b["cut_by"] == "memory_error", row_b
    assert STORE in (row_b["reason"] or ""), row_b
    assert body["stopped_by"] is None, body  # the job went on: its prover lives
    assert len(rows) == 3 and rows[2]["outcome"] != "skipped", rows[2]


def test_the_probe_whose_prover_printed_the_line_says_so():
    body = _fill("probe").to_dict()
    row_b = body["results"][1]
    assert row_b["nitpick"] == "not_run" and row_b["outcome"] == "error", row_b
    assert row_b["cut_by"] == "memory_error" and STORE in (row_b["reason"] or ""), row_b
    assert body["stopped_by"] is None, body
    assert body["results"][2]["cut_by"] != "memory_error", body["results"][2]  # the next sorry ran


def test_a_steps_memory_error_is_not_split_nor_retried_as_isar():
    """A row whose step ran out of memory keeps its memory error: no intro split (a second pass
    on the prover that just ran out) and no Isar retry overwrite it."""
    calls: List[Any] = []

    def hammer(s: Any, i: int, g: int, isar: bool) -> Any:
        calls.append((i, isar))
        s.dying = True
        return {
            "found": False,
            "subgoals": 1,
            "results": ["e: Proof reconstruction failed (the proof may be wrong)"],
        }

    sess = _LivingSess({}, probes={0: tir.CONJ}, hammer=hammer)

    async def go() -> Any:
        mgr = _CriticalGone()
        _register(mgr, sess)
        job = tir._start(
            mgr,
            sess,
            'lemma c: "C & D" sorry\n',  # pylint: disable=protected-access
            [tir._cmd(0, "lemma", 1), tir._cmd(1, "sorry", 1, 18)],  # pylint: disable=protected-access
            split=True,
            isar=True,
        )
        await _until(lambda: job.task.done())
        return job

    row = asyncio.run(go()).to_dict()["results"][0]
    assert row["outcome"] == "error" and row["cut_by"] == "memory_error", row
    assert calls == [(0, False)], calls  # no Isar retry, no leaf of a split
