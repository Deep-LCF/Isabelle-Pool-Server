"""Every failed step, chunk and document answer states what it left and whether a retry helps
(``api/v1/outcomes.py``)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from server.app.api.v1 import outcomes as oc
from server.app.api.v1.answers import exception_answer
from server.app.api.v1.schemas.answer_fields import ANSWER_RETRY
from server.app.errors import BigStepTimeCut, MemoryPressure, PoolExhausted, Retry, failure_body


# The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
# failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
# (G27), a load's rejected header says the document was reset (G13), a timeout must be positive
# (G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
# has its state and retry (outcomes.py).

def _r(**kw: Any) -> Any:
    return SimpleNamespace(**{"in_node": False, "inserted": False, "timed_out": False, **kw})


V = SimpleNamespace(rolled_back=False, error=None, error_kind=None)


@pytest.mark.parametrize("result, override, want", [
    (_r(), "prover_died", ("discarded", "new_session")),
    (_r(in_node=True, inserted=True), None, ("kept", "change_input")),
    (_r(inserted=True, timed_out=True), None, ("rolled_back", "larger_timeout")),
    (_r(inserted=True), None, ("rolled_back", "change_input")),
    (_r(), None, ("unchanged", "change_input")),
])
def test_every_failed_step_has_a_state_and_a_retry(result: Any, override: Any, want: Any) -> None:
    assert oc.step_outcome(False, result, override, V) == want
    assert oc.step_outcome(True, result, None, V) == (None, None)


def test_a_chunk_and_a_document_outcome() -> None:
    assert oc.chunk_outcome(False, {"commands": [], "error": "not begun"}, None) == ("unchanged", "change_input")
    assert oc.chunk_outcome(False, {"commands": [{}], "timed_out": True}, None) == ("rolled_back", "larger_timeout")
    strict = SimpleNamespace(error="refused")
    assert oc.document_outcome(False, strict, None, {}, False) == ("reset", "change_input")
    assert oc.document_outcome(False, V, None, {"timed_out": True}, True) == ("kept", "larger_timeout")
    assert oc.document_outcome(False, V, None, {"timed_out": True}, False) == ("reset", "larger_timeout")
    text = oc.chunk_failure_text({"commands": [{"line": 3, "status": "failed"}]}, "Failed to apply")
    assert text.startswith("line 3: Failed to apply") and "rolled back" in text


# The owner's decisions on isolation round 2's open items (2026-11-20), server side.
#
# R3 (item 3): "it is up to the caller whether to retry, so no automatic retry should be allowed".
# The memory answers (503 ``memory_pressure``, 503 ``pool_full``, 503 ``bigstep_time_cut``) say
# ``retry: unknown`` (a new word: the server cannot tell whether a retry helps; the caller decides
# from the facts) with no ``retry_after_s`` and no ``Retry-After``; the server's own memory re-reads
# before a refusal are gone.
#
# R2 (item 2 (b)): a big-step build that timed out was cut short (503 ``bigstep_time_cut``) only
# when its waits took more than max(1 s, 5 % of the timeout).

def _answer(exc: Any) -> tuple[dict[str, Any], dict[str, str]]:
    resp = exception_answer(exc, "fallback")
    return json.loads(bytes(resp.body)), dict(resp.headers)


# ---- R3: the retry word `unknown`, the memory answers without a wait ---------------------------


def test_r3_the_contract_has_the_word_unknown():
    assert Retry("unknown") is Retry.UNKNOWN
    assert failure_body("x", "d", "unchanged", Retry.UNKNOWN)["retry"] == "unknown"
    assert "unknown" in ANSWER_RETRY


def test_r3_memory_pressure_says_unknown_with_no_wait():
    body, headers = _answer(MemoryPressure("no room", facts={"state": "critical",
                                                             "retry_after_s": 5}))
    assert (body["error"], body["retry"]) == ("memory_pressure", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers
    assert body["memory_state"] == "critical"


def test_r3_pool_full_says_unknown_with_no_wait():
    body, headers = _answer(PoolExhausted("the pool is full"))
    assert (body["error"], body["retry"]) == ("pool_full", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers


def test_r3_bigstep_time_cut_says_unknown_with_no_wait():
    body, headers = _answer(BigStepTimeCut("cut", build_s=3.0, waited_s=9.0, timeout_s=12.0))
    assert (body["error"], body["retry"]) == ("bigstep_time_cut", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers
    assert body["waited_s"] == 9.0


def test_r3_no_memory_answer_text_prescribes_a_wait():
    """The words a memory refusal carries leave the choice to the caller."""
    import inspect  # noqa: PLC0415

    from server.app.memory import memory_policy  # noqa: PLC0415
    from server.app.automation import sledgehammer_slots  # noqa: PLC0415
    from server.app.bigstep import build_verify  # noqa: PLC0415
    for mod in (memory_policy, sledgehammer_slots, build_verify):
        src = inspect.getsource(mod).lower()
        assert "try again later" not in src, mod.__name__
        assert "retry after {" not in src and "retry_after_s=int(" not in src, mod.__name__
