"""SRV-29 (round 3, U8), live: a run kept by a timed-out incremental `PUT …/document` that
finishes by itself is not reset when the bound passes. The marker is cleared only by a later
load, and the LSP MCP does not reload an unchanged file, so before the fix the sweep reset
the finished document after ISABELLE_KEEP_MAX_S and later reads saw an empty node (IR-9)."""

from __future__ import annotations

import time
from typing import Callable

from .support import Api


def test_a_kept_run_that_finishes_is_not_reset(second_server: Callable[..., Api]) -> None:
    srv = second_server(ISABELLE_KEEP_MAX_S="15", ISABELLE_CLEANUP_INTERVAL="3")
    head = 'theory B29 imports Main begin\nlemma ok1: "True" by simp\n'
    slow = 'lemma slow: "True" by (sleep 6, simp)\n'  # Pure's `sleep`: finishes after 6 s
    with srv.session(label="live-srv29") as s:
        assert s.document(head, timeout=60).status_code == 200
        kept = s.document(head + slow, timeout=2)
        assert kept.status_code == 200, kept.text[:300]
        assert (kept.json().get("report") or {}).get("timed_out") is True, kept.text[:300]
        assert s.info().json().get("background_since"), "the kept run is not shown"
        time.sleep(15 + 3 * 3 + 3)  # past the bound, a few sweeps
        assert s.info().json().get("background_since") is None
        source = s.get("source").json().get("source") or ""
        assert "lemma slow" in source, source[-300:]  # not reset
