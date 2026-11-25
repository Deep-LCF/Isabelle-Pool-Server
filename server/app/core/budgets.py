"""Wall-clock budgets for sledgehammer runs.

Isabelle's sledgehammer `timeout` bounds each prover, not the run: preplay
and minimisation follow, and on a hard goal they take about as long again as
the provers. The plain-arm P2 run of 2026-11-09 saw 148 s for timeout_s=120
and then two runs past the old fixed 150 s wall, which surfaced as HTTP 500
"Internal server error" and made the client retry with a *longer* ATP budget
against the same 30 s grace. The grace is now half the ATP budget, 30 s at
least, on both sides: here (the Python future waits in Session) and in
Backend_Probes.sledgehammer_grace_ms (the Scala overlay budget), with the
Python wait a margin above the Scala budget so the backend's own answer
arrives first.
"""
from __future__ import annotations

#: The import-coverage check's JVM budget (import_coverage.uncovered_imports).
COVERAGE_TIMEOUT_S = 30.0
#: How long the sweep lets a kept run finish before it counts as still running (SRV-29;
#: kept_runs).
SETTLED_CHECK_MS = 2000

GRACE_MIN_S = 30.0
PY_MARGIN_TIP_S = 15.0    # Session.sledgehammer waits this much past the Scala budget
PY_MARGIN_AT_S = 25.0     # Session.sledgehammer_at (one more hop: line -> command)


def grace_s(timeout_s: float) -> float:
    """Grace beyond the ATP budget before a run is abandoned."""
    return max(GRACE_MIN_S, float(timeout_s) / 2.0)


def http_wait_tip_s(timeout_s: float) -> float:
    return timeout_s + grace_s(timeout_s) + PY_MARGIN_TIP_S


def http_wait_at_s(timeout_s: float) -> float:
    return timeout_s + grace_s(timeout_s) + PY_MARGIN_AT_S


def fill_probe_wait_s(try0_s: float, nitpick_s: float) -> float:
    """The fill probe's wait: try0 tries four methods, then nitpick, then the overlay's own
    margin (session_memory.fill_probe_at_command; backend_waits' table, IR-32)."""
    return float(try0_s) * 4.0 + float(nitpick_s) + 45.0


#: The fill check's replay timeout: never below this (a found proof is replayed once more).
FILL_CHECK_MIN_S = 10
#: Scala ``Document_Utils.fill_check_budget_ms``: the replay's timeout and this margin.
FILL_CHECK_MARGIN_S = 30.0


def fill_check_s(timeout_s: float, cap_s: float = 300.0) -> int:
    """The replay timeout of the fill job's check of a proof it found (FILL2-10): the job's
    per-step budget, at least ``FILL_CHECK_MIN_S``, at most ``cap_s``."""
    return int(max(FILL_CHECK_MIN_S, min(float(timeout_s), cap_s)))


def fill_check_budget_s(check_s: float) -> float:
    """The JVM's overlay budget for one check (Scala ``fill_check_budget_ms``)."""
    return float(check_s) + FILL_CHECK_MARGIN_S

