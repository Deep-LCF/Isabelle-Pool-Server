"""C5 of the third fix round (``BUILDER_BRIEF_ROUND2_FIXES3.md`` Part C; re-audit EVAL4-5, owner
2026-11-23: "a light host refuses a problem whose heap is absent there"): on a light build host
the MCP-comparison preflight refuses the run (``PreflightRefused``: exit status 3, no run folder,
no model call) when a problem's heap is absent there, so no heap build moves into scoring.

Before, such a header's probe was skipped and "its first arbiter call builds it": that build ran
inside an attempt's ``ARBITER_BUILD_TIMEOUT_S``, and a timeout answered 200 ``retry:
larger_timeout``, which the arbiter scores **unsolved** (a false "unsolved" for the agent).

A heavy session (HOL-Analysis) whose heap is there is still not probed on a light host (skipped
and said, no probe build on the Mac); a header of HOL / HOL-Library whose heap is there is probed
as before. When the light host's listing cannot be read, only the HOL heap is known (the contract
probe built on it): a header that needs anything else is refused.

Since the fourth fix round (C4, owner Q4) such a problem is left out of the run and recorded, and
only a run with no problem left is refused (``tests/test_round2_fixes4_eval_c4.py``); the tests
below that name one problem only still see the refusal.

The reviewer's scratch test ``r4audit_EVAL/test_eval_r4.py::test_eval4_5``, inverted. Fakes
only: no server, no build, no model."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, List

import pytest

from tests.eval_runner_world import HEAPS_LISTING
from tests.test_round2_fixes_eval_d4 import _install, _mods, _problems

DARWIN = "polyml-5.9.2_arm64_32-darwin"
NO_LIBRARY = {"heaps": [{**h, "platform": DARWIN} for h in HEAPS_LISTING["heaps"]
                        if h["session"] != "HOL-Library"]}
WITH_ANALYSIS = {"heaps": [{**h, "platform": DARWIN} for h in HEAPS_LISTING["heaps"]]
                 + [{**HEAPS_LISTING["heaps"][1], "session": "HOL-Analysis", "platform": DARWIN,
                     "path": "/heaps/HOL-Analysis"}]}


def _headers(srv: Any) -> List[str]:
    return [p["field"] for p in srv.posts if p["theory_name"].startswith("IPS_Preflight_Header")]


def _refused(monkeypatch: Any, tmp_path: Path, listing: Any, *imports: List[str],
             runner_os: str = "Linux") -> "tuple[Any, str]":
    srv = _install(monkeypatch)
    srv.heaps = listing
    arbiter, preflight, _r, _p = _mods(monkeypatch)
    monkeypatch.setattr(preflight.platform, "system", lambda: runner_os)
    probs = _problems(monkeypatch, tmp_path, *imports)
    with pytest.raises(arbiter.PreflightRefused) as info:
        asyncio.run(preflight.run_preflight("http://arbiter.invalid", probs))
    return srv, str(info.value)


def test_c5_a_light_host_leaves_out_a_problem_whose_heap_is_absent(monkeypatch: Any,
                                                                   tmp_path: Path) -> None:
    """Reviewer's test_eval4_5, inverted: the Mac's server (darwin heaps), no HOL-Library heap.
    No build moves into an attempt's scoring. Since the fourth round (C4, owner Q4) the problem is
    left out and recorded, and the run goes on with Q0 (it was: the whole run refused)."""
    srv = _install(monkeypatch)
    srv.heaps = NO_LIBRARY
    _a, preflight, _r, _p = _mods(monkeypatch)
    out = asyncio.run(preflight.run_preflight(
        "http://arbiter.invalid",
        _problems(monkeypatch, tmp_path, ["Main"], ["HOL-Library.Multiset"])))
    print("\nC5:", out["left_out"])
    assert _headers(srv) == ["HOL"]  # no header probe (no build) of Q1
    (row,) = out["left_out"]
    assert row["problem"] == "Q1" and "HOL-Library" in row["reason"] and "light build host" in row["reason"]
    assert out["problems_run"] == ["Q0"]  # the Main problem's heap is there


def test_c5_a_light_host_refuses_a_heavy_problem_whose_heap_is_absent(monkeypatch: Any,
                                                                      tmp_path: Path) -> None:
    srv, msg = _refused(monkeypatch, tmp_path, NO_LIBRARY, ["HOL-Analysis.Analysis"])
    assert _headers(srv) == [] and "HOL-Analysis" in msg and "Q0" in msg


def test_c5_a_heavy_heap_that_is_there_is_skipped_not_refused(monkeypatch: Any,
                                                              tmp_path: Path, capsys: Any) -> None:
    """HOL-Analysis built there already: no probe of it on a light host (skipped and said, as
    before), but no refusal: its scoring builds no heap. HOL-Library is there: probed."""
    srv = _install(monkeypatch)
    srv.heaps = WITH_ANALYSIS
    _a, preflight, _r, _p = _mods(monkeypatch)
    probs = _problems(monkeypatch, tmp_path, ["HOL-Library.Multiset"], ["HOL-Analysis.Analysis"])
    out = asyncio.run(preflight.run_preflight("http://arbiter.invalid", probs))
    printed = capsys.readouterr().out
    assert out["light_host"] is True and _headers(srv) == ["HOL-Library"]
    (skip,) = out["skipped"]
    assert skip["problems"] == ["Q1"] and "HOL-Analysis" in skip["reason"]
    assert "skipped" in printed


def test_c5_an_unreadable_listing_on_a_light_host_knows_only_hol(monkeypatch: Any,
                                                                 tmp_path: Path) -> None:
    """The listing cannot be read and the runner is on the Mac: HOL is there (the contract probe
    built on it), so a Main header is probed; a HOL-Library header may need a build: refused."""
    srv = _install(monkeypatch)
    srv.heaps = RuntimeError("404 not_found")
    _a, preflight, _r, _p = _mods(monkeypatch)
    monkeypatch.setattr(preflight.platform, "system", lambda: "Darwin")
    out = asyncio.run(preflight.run_preflight(
        "http://arbiter.invalid", _problems(monkeypatch, tmp_path, ["Main"])))
    assert out["light_host"] is True and _headers(srv) == ["HOL"] and out["skipped"] == []
    srv2, msg = _refused(monkeypatch, tmp_path / "b", RuntimeError("x"), ["HOL-Library.Multiset"],
                         runner_os="Darwin")
    assert _headers(srv2) == [] and "HOL-Library" in msg and "could not be listed" in msg


def test_c5_a_host_that_is_not_light_still_probes_and_builds(monkeypatch: Any,
                                                             tmp_path: Path) -> None:
    """Not light (linux heaps): a missing heap is built by its probe before any agent's clock
    runs, as before."""
    srv = _install(monkeypatch)
    _a, preflight, _r, _p = _mods(monkeypatch)
    out = asyncio.run(preflight.run_preflight(
        "http://arbiter.invalid", _problems(monkeypatch, tmp_path, ["HOL-Analysis.Analysis"])))
    assert out["light_host"] is False and _headers(srv) == ["HOL-Analysis"]
    assert out["probes"][-1]["missing_heaps"] == ["HOL-Analysis"]
