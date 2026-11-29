"""Sledgehammer's answers as Sledgehammer gives them (``automation/sledgehammer_results.py``): the
outcome words and the method from its structured lines, the text fallback, a reconstruction that
failed, the status lines of a proof resting on sorry left out of what is shown, and the routes'
success only for a proof."""

from __future__ import annotations

import contextlib
import functools
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import List

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_session_manager
from server.app.automation import sledgehammer_results as sc
from server.app.automation.sledgehammer_results import (
    SH_NONE,
    SH_PROVED,
    SH_TIMEOUT,
    classify_sledgehammer,
    sledgehammer_fields,
)
from server.app.fill.fill_patch import _split_method
from server.app.fill.fill_stages import needs_isar_retry
from server.app.main import app
from server.app.memory.prover_records import ProverEndState

from tests.fakes.prover import prover_of
from tests.automation.test_interactive_check import _both_routes


# REPL-29 (I-4 part b, decision D14; owner O4): sledgehammer answers carry Sledgehammer's own
# outcome and method (structured lines from IPS_Text.outcome_lines); the text is only a fallback. A proof whose
# preplay timed out is found, flagged, and its method is clean, so the fill job patches it.

D14 = (
    Path(__file__).resolve().parents[2]
    / "claude-work/2026-11-15-research-decision-evaluations"
    / "d14_sledgehammer_text_check.json"
)


@pytest.mark.skipif(
    not D14.exists(), reason="the D14 evaluation's sample lives in claude-work (local)"
)
def test_the_text_fallback_on_the_d14_sample_is_unchanged() -> None:
    for row in json.loads(D14.read_text())["rows"]:
        outcome, method = classify_sledgehammer(row["lines"])
        assert outcome == row["ips_outcome"], row["case"]
        assert method == row["ips_method"], row["case"]


def test_the_structured_lines_win_over_the_text() -> None:
    lines = [
        "Try this: by (metis foo) (> 1.0 s, timed out)",
        "Done",
        "outcome=some",
        "method=by (metis foo)",
        "preplay=timed_out",
    ]
    outcome, method = classify_sledgehammer(lines)
    assert outcome == SH_PROVED and method == "by (metis foo)"
    shown, fields = sledgehammer_fields(lines)
    assert shown == lines[:2] and fields["preplay"] == "timed_out"
    assert _split_method(method) is not None  # the fill job can patch it


def test_sledgehammers_own_none_and_timeout() -> None:
    assert classify_sledgehammer(["No proof found", "Timed out", "outcome=none"]) == (SH_NONE, None)
    assert classify_sledgehammer(["outcome=timeout"]) == (SH_TIMEOUT, None)
    assert classify_sledgehammer(["outcome=unknown"])[0] == SH_NONE


def test_a_found_proof_without_a_method_line_falls_back_to_the_text() -> None:
    lines = ["Try this: by simp (0.4 ms)", "outcome=some"]
    assert classify_sledgehammer(lines) == (SH_PROVED, "by simp")


# REPL-37 (round 3, U6; IR-7, IR-13e): a Sledgehammer proof whose one-line reconstruction
# failed is not `proved`. Sledgehammer returns `SH_Some` whatever the preplay result (I26
# HOL/Tools/Sledgehammer/sledgehammer.ML:277), and a failed preplay prints "One-line proof
# reconstruction failed:" with no sendback (sledgehammer_proof_methods.ML:255-264), so
# IPS_Text.outcome_lines reports `outcome=some` with no `method=` line. Before the fix
# `/sledgehammer` answered success with nothing to paste, and the fill job's Isar retry never ran.

TEXT_ML = Path(__file__).resolve().parents[2] / "server/repl/src/ml/IPS_Text.ML"


FAILED = [
    "Proof found...",
    "cvc5: One-line proof reconstruction failed: by (metis foo bar)",
    "outcome=some",
]


def test_reconstruction_failed_is_none_with_no_method() -> None:
    assert classify_sledgehammer(FAILED) == (SH_NONE, None)


def test_the_fill_jobs_isar_retry_runs_on_it() -> None:
    assert needs_isar_retry(FAILED[:2])


def test_a_found_proof_with_a_method_stays_proved() -> None:
    lines = ["Try this: by (metis foo) (12 ms)", "outcome=some", "method=by (metis foo)"]
    assert classify_sledgehammer(lines) == (SH_PROVED, "by (metis foo)")


def test_one_prover_failed_another_found() -> None:
    lines = [
        "cvc5: One-line proof reconstruction failed: by (metis a)",
        "zipperposition: Try this: by (metis b) (4 ms)",
        "outcome=some",
        "method=by (metis b)",
    ]
    assert classify_sledgehammer(lines) == (SH_PROVED, "by (metis b)")


def test_the_preplay_flag_reads_the_reported_methods_own_line() -> None:
    """IR-13e rests on the code (no live input reproduces it): IPS_Text.outcome_lines sets
    `preplay=timed_out` from the first "Try this:" line that carries the reported method,
    not from any timed-out line."""
    ml = TEXT_ML.read_text(encoding="utf-8")
    body = ml[ml.index("fun outcome_lines") : ml.index("\nend;", ml.index("fun outcome_lines"))]
    assert "find_first" in body and "String.isSubstring m l" in body, body


# R-1 (fourth fix round A6; the reviewer's Low on the third round's A5): for a suggestion that
# rests on sorry, Sledgehammer's status line of that prover is not shown either when the prover is a
# proof method.
#
# Isabelle2026 schedules try0's methods as provers (sledgehammer.ML:409-418: a name that
# ``Try0.get_proof_method`` knows is a tactic prover). Such a prover prints "<prover> found a
# proof..." (sledgehammer.ML:563-565) and "<prover>: Try this: <its method>" (:374-377,
# sledgehammer_proof_methods.ML:248-253), or "<prover>: Duplicate proof" when another prover printed
# the same line first (:587-592). A5 removed the "Try this:" line of a proof that rests on sorry,
# but "simp found a proof..." still told the agent which method works. The rule: a status line of
# a prover whose name is the method of a suggestion that rests on sorry (or could not be checked)
# is left out: such a line names the method. An ATP's line names only the prover and stays.

RESTING_SIMP = [
    "simp found a proof...",
    "simp: Try this: apply simp (0.4 ms)",
    "Done",
    "outcome=some",
    "rests_on_sorry=bad\tapply simp",
]


def _shown(lines: List[str]) -> List[str]:
    return [str(s) for s in sc.sledgehammer_fields(lines)[0]]


def test_r1_a_tactic_prover_s_status_line_is_not_shown_for_its_resting_proof() -> None:
    assert _shown(RESTING_SIMP) == ["Done"]
    tip, at = _both_routes(RESTING_SIMP)
    for body, shown in ((tip, tip["suggestions"]), (at, at["results"])):
        assert all("simp" not in s for s in shown), body
    assert "simp" not in tip["raw_output"], tip
    assert tip["rests_on_sorry"][0]["method"] == "apply simp"  # still named where it belongs


def test_r1_a_duplicate_line_of_a_method_prover_is_not_shown_either() -> None:
    """An ATP printed the resting line first; simp, a method, found the same proof."""
    lines = [
        "cvc5 found a proof...",
        "cvc5: Try this: by simp (1 ms)",
        "simp found a proof...",
        "simp: Duplicate proof",
        "Done",
        "outcome=some",
        "rests_on_sorry=bad\tby simp",
    ]
    assert _shown(lines) == ["cvc5 found a proof...", "Done"]


def test_r1_an_atp_s_status_line_stays_and_a_clean_proof_keeps_its_lines() -> None:
    atp = [
        "cvc5 found a proof...",
        "cvc5: Try this: by (metis bad) (12 ms)",
        "outcome=some",
        "rests_on_sorry=bad\tby (metis bad)",
    ]
    assert _shown(atp) == ["cvc5 found a proof..."]
    clean = [
        "simp found a proof...",
        "simp: Try this: by simp (0.4 ms)",
        "Done",
        "outcome=some",
        "method=by simp",
    ]
    assert _shown(clean) == ["simp found a proof...", "simp: Try this: by simp (0.4 ms)", "Done"]
    # a clean simp proof and a resting one with the same method: the clean line stays
    both = [
        "simp found a proof...",
        "simp: Try this: by simp (0.4 ms)",
        "simp: Try this: by (simp add: bad) (0.5 ms)",
        "outcome=some",
        "method=by simp",
        "rests_on_sorry=bad\tby (simp add: bad)",
    ]
    assert "simp: Try this: by simp (0.4 ms)" in _shown(both)
    assert all("add: bad" not in s for s in _shown(both))


def test_r1_a_method_with_arguments_names_its_prover_too() -> None:
    """try0 prints a method with its facts in parentheses: the method is the word after them."""
    lines = [
        "simp found a proof...",
        "simp: Try this: by (simp add: bad) (1 ms)",
        "outcome=some",
        "rests_on_sorry=bad\tby (simp add: bad)",
    ]
    assert _shown(lines) == []
    prefer = [
        "force found a proof...",
        "force: Try this: using bad prefer 2 apply (force simp: x) (3 ms)",
        "outcome=some",
        "rests_on_sorry=bad\tusing bad prefer 2 apply (force simp: x)",
    ]
    assert _shown(prefer) == []


def test_r1_an_unchecked_method_prover_s_status_line_is_not_shown() -> None:
    lines = [
        "auto found a proof...",
        "auto: Try this: by auto (2 ms)",
        "outcome=some",
        "unchecked=no time was left to check it\tby auto",
    ]
    assert _shown(lines) == []


# fill_sorries stage 1a (plan 2026-10-18 §1.1 / review S1, B1): the sledgehammer
# outcome classifier, the session mixin that hosts sledgehammer on a report index,
# the memory-hooks move, and the `success` semantics of both sledgehammer routes.
# No Isabelle: fake backends and dependency overrides.

SID = "11111111-1111-1111-1111-111111111111"


LEASE = {"X-Lease-Id": "lease-1"}


# ------------------------------------------------------------------ classifier


@pytest.mark.parametrize(
    "lines,outcome,method",
    [
        (
            ["simp found a proof...", "simp: Try this: by simp (1 ms)"],
            "proved",
            "by simp",
        ),
        (["Try this: using assms by metis (6 ms)"], "proved", "using assms by metis"),
        (
            ["zipperposition: Try this: using assms by blast (0.8 ms)"],
            "proved",
            "using assms by blast",
        ),
        (["Try this: by (metis foo bar) (1.2 s)"], "proved", "by (metis foo bar)"),
        (["Try this: by (simp add: x) (auto)"], "proved", "by (simp add: x) (auto)"),
        (
            ["No proof found", "Timed out"],
            "none",
            None,
        ),  # a false goal prints both: sledgehammer's verdict wins
        (["Timed out"], "timeout", None),
        (["e: Timeout"], "timeout", None),
        (["error=No subgoal 3"], "error", None),
        ([], "none", None),
        (None, "none", None),
    ],
)
def test_classify_sledgehammer(lines, outcome, method):
    assert sc.classify_sledgehammer(lines) == (outcome, method)


# ---------------------------------------------------------------- routes


class _Monitor:
    last_state = "ok"


class _Session:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)
    session_id = uuid.UUID(SID)
    field = "HOL"
    leased = True
    in_use = False
    ml_pid = None

    def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
        pass

    def _release_request(self) -> None:
        pass

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass

    def __init__(self, lines, at=None):
        self.lines = lines
        self.at = at
        self.prover_end_state = ProverEndState()  # the prover's end state, as a session keeps it

    def sledgehammer(self, timeout_s):
        return list(self.lines)

    def sledgehammer_at(self, line, subgoal, timeout_s):
        return self.at

    def prover_alive(self):
        return None

    def prover_running(self):
        return None

    def check_prover_dead(self):
        return False


class _Manager:
    gateway = None  # the pool's gateway JVM: none in this fake

    def __init__(self, session):
        self.memory = _Monitor()
        self.session = session
        self.memory_management_enabled = False
        self.atp = SimpleNamespace(
            track_sledgehammer=lambda _s: contextlib.nullcontext()
        )  # no solver to attribute

    def get_session(self, session_id, lease_id=None, require_lease=True):
        return self.session

    def discard_dead(self, sid, reason="prover_died"):
        return True


@pytest.fixture()
def api():
    def _make(session):
        app.dependency_overrides[get_session_manager] = lambda: _Manager(session)
        return TestClient(app, raise_server_exceptions=False)

    try:
        yield _make
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


def test_tip_sledgehammer_no_proof_is_not_success(api):
    body = (
        api(_Session(["No proof found", "Timed out"]))
        .post(f"/api/v1/sessions/{SID}/sledgehammer", json={"timeout_s": 5}, headers=LEASE)
        .json()
    )
    assert body["success"] is False and body["outcome"] == "none" and body["method"] is None
    assert body["suggestions"] == ["No proof found", "Timed out"]


def test_tip_sledgehammer_proof_is_success(api):
    body = (
        api(_Session(["simp: Try this: by simp (1 ms)"]))
        .post(f"/api/v1/sessions/{SID}/sledgehammer", json={"timeout_s": 5}, headers=LEASE)
        .json()
    )
    assert body["success"] is True and body["outcome"] == "proved" and body["method"] == "by simp"


def test_positional_found_requires_a_proof(api):
    at = {
        "found": True,
        "results": ["No proof found"],
    }  # the backend's flag is true whenever it answered
    body = (
        api(_Session([], at=at))
        .post(
            f"/api/v1/sessions/{SID}/sledgehammer_at",
            json={"line": 3, "subgoal": 1, "timeout_s": 5},
            headers=LEASE,
        )
        .json()
    )
    assert body["found"] is False and body["outcome"] == "none"
    at = {"found": True, "results": ["Try this: using assms by metis (6 ms)"]}
    body = (
        api(_Session([], at=at))
        .post(
            f"/api/v1/sessions/{SID}/sledgehammer_at",
            json={"line": 3, "subgoal": 1, "timeout_s": 5},
            headers=LEASE,
        )
        .json()
    )
    assert body["found"] is True and body["method"] == "using assms by metis"
    at = {"found": False, "error": "no open goal at line 3"}
    body = (
        api(_Session([], at=at))
        .post(
            f"/api/v1/sessions/{SID}/sledgehammer_at",
            json={"line": 3, "subgoal": 1, "timeout_s": 5},
            headers=LEASE,
        )
        .json()
    )
    assert body["found"] is False and body["outcome"] == "error" and body["error"]
