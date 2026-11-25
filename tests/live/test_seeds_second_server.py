"""Live seeds that need a second server process with their own settings (port 8001).

- REPL-11: the plan v2 §4 budget-0 sequence (2026-11-15 plan, S7).
- SRV-23: ``claude-work/2026-11-15-research-decision-evaluations/b23_live.py`` a2-a4 with the
  bound S16 added (``ISABELLE_KEEP_MAX_S``): fixed in S16, a regression test now.

Each starts its own gateway JVM, so each takes a minute or two before its first call.
"""

from __future__ import annotations

import time
from typing import Callable, Set


from .support import Api, cpu_seconds, poly_pids


def test_repl11_budget0_verify_chunk_discards_the_chunk(second_server: Callable[..., Api]) -> None:
    """REPL-11, fixed in S7: a regression test now. Also the document path at budget 0."""
    srv = second_server(ISABELLE_REPL_SUBGOALS_TIMEOUT="0")
    with srv.session(label="live-repl11") as s:
        s.enter("Probe_Budget0")
        first = s.verify_chunk('lemma foo: "True" by simp')
        second = s.verify_chunk('lemma foo: "True" by simp')
        source = s.get("source")
        assert first.status_code == 200 and second.status_code == 200, (first.text[:300],
                                                                        second.text[:300])
        b1, b2 = first.json(), second.json()
        assert b1.get("success") is False and b1.get("error_kind") == "probe_failed", b1
        assert "Duplicate" not in (b2.get("error") or ""), b2
        assert b2.get("error_kind") == "probe_failed", b2
        assert "lemma foo" not in source.text, source.text[:500]
    with srv.session(label="live-repl11-doc") as s:
        # no trailing `end`, or no probe runs
        doc = s.document('theory Probe_Doc imports Main begin\nlemma foo: "True" by simp', timeout=120)
        body = doc.json()
        assert body.get("error_kind") == "probe_failed", body
        rep = body.get("report") or {}
        assert rep.get("proof_open") is None and rep.get("probe_error"), rep


def test_srv23_a_kept_run_is_stopped_by_the_bound(second_server: Callable[..., Api],
                                                   poly_guard: Set[int]) -> None:
    srv = second_server(ISABELLE_KEEP_MAX_S="20", ISABELLE_CLEANUP_INTERVAL="5")
    head = 'theory B23a imports Main begin\nlemma ok1: "True" by simp\n'
    loop = 'lemma loop: "(a::nat) = b"\n  by (rule trans)+\n'
    with srv.session(label="live-srv23") as s:
        assert s.document(head, timeout=60).status_code == 200
        kept = s.document(head + loop + 'lemma mid: "True" by simp\n', timeout=5)
        assert kept.status_code == 200, kept.text[:300]
        assert (kept.json().get("report") or {}).get("timed_out") is True, kept.text[:300]
        assert s.info().json().get("background_since"), "the kept run is not shown"
        time.sleep(20 + 3 * 5)  # the bound plus a few sweeps
        new = poly_pids() - poly_guard
        a = cpu_seconds(new)
        time.sleep(4)
        b = cpu_seconds(new)
        gained = sum(b[p] - a[p] for p in b if p in a)
        assert gained <= 1, f"the kept run still uses CPU: {gained} s over 4 s ({sorted(new)})"
        assert s.info().json().get("background_since") is None
        fresh = s.document(head, timeout=60)
        assert "ISABELLE_KEEP_MAX_S" in (fresh.json().get("output") or ""), fresh.text[:300]
