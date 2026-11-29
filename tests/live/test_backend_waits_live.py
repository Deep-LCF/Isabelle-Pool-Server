"""REPL-11, D12 widened, live: a reset waits like a session start, so a first document load
with a short request timeout no longer gets a 504 from the reset (B-23 evaluation, run 1)."""

from __future__ import annotations

from typing import Callable

from .support import Api


def test_a_short_document_timeout_does_not_time_out_the_reset(
    second_server: Callable[..., Api],
) -> None:
    srv = second_server()
    with srv.session(label="live-reset-wait") as s:
        r = s.document(
            'theory Reset_Wait imports Main begin\nlemma ok: "True" by simp\n', timeout=5
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json().get("success") is True, r.text[:300]
