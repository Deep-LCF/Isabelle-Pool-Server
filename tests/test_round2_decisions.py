"""The owner's decisions on isolation round 2's open items (2026-11-20), server side.

R3 (item 3): "it is up to the caller whether to retry, so no automatic retry should be allowed".
The memory answers (503 ``memory_pressure``, 503 ``pool_full``, 503 ``bigstep_time_cut``) say
``retry: unknown`` (a new word: the server cannot tell whether a retry helps; the caller decides
from the facts) with no ``retry_after_s`` and no ``Retry-After``; the server's own memory re-reads
before a refusal are gone.
"""
from __future__ import annotations

import json
from typing import Any

from server.app.api.v1.answers import exception_answer
from server.app.api.v1.schemas.answer_fields import ANSWER_RETRY
from server.app.errors import (BigStepTimeCut, MemoryPressure, PoolExhausted, Retry,
                               failure_body)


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

    from server.app.services import build_verify, memory_policy, sledgehammer_slots  # noqa: PLC0415
    for mod in (memory_policy, sledgehammer_slots, build_verify):
        src = inspect.getsource(mod).lower()
        assert "try again later" not in src, mod.__name__
        assert "retry after {" not in src and "retry_after_s=int(" not in src, mod.__name__
