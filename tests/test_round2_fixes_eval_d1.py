"""D1 of the round-2 fixes (``BUILDER_BRIEF_ROUND2_FIXES.md`` Part D; owner, 2026-11-21, decision
9 = the reviewer's recommendation): re-audit EVAL2-2.

Every runner deletes its final ``.thy`` when an attempt starts, so a crashed attempt is never
scored from an earlier run's file (before: a false "solved"). An attempt that crashes before the
agent's first round is **setup failed**: the arbiter is not asked, the row is counted apart in
``analyze.py`` and left out of pass@1, not "unsolved".

The reviewer's scratch tests ``r2audit_EVAL/test_eval_r2.py::E2`` and
``eval_d9/test_eval_d9.py::D4``, with their assertions inverted. No Isabelle, no server, no model,
no MCP server: ``tests/eval_runner_world.py``."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import Any, List

import pytest

from tests.eval_runner_world import MCP_CMP, RUNNERS, SOLVED, UNSOLVED, runner_world


def _summary(runs: Path, capsys: Any, system: str = "isabelle_pool_server") -> List[str]:
    """analyze.py's row for ``system``: attempts, no verdict, pass@1, solved, setup failed."""
    spec = importlib.util.spec_from_file_location("mcp_cmp_analyze_d1", MCP_CMP / "analyze.py")
    analyze = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(analyze)  # type: ignore[union-attr]
    capsys.readouterr()
    analyze.summarize(runs)
    out = capsys.readouterr().out
    row = next(l for l in out.splitlines() if l.startswith(f"| {system} |"))
    return [c.strip() for c in row.strip("|").split("|")][2:7]


@pytest.mark.parametrize("module", list(RUNNERS))
def test_d1_a_setup_crash_is_never_scored_from_an_earlier_run_s_final_file(
        monkeypatch: Any, tmp_path: Path, capsys: Any, module: str) -> None:
    """EVAL2-2 (scratch E2, inverted): the final files of an earlier run lie in runs/<system>/
    and every attempt fails at its start. No arbiter call, no "solved"; each row is setup
    failed, and the earlier files are gone."""
    world = runner_world(monkeypatch, tmp_path, module, SOLVED, agent="setup_crash", stale=True)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    rows = world.rows()
    assert world.calls == [], f"{module}: the arbiter was asked {len(world.calls)} times"
    assert len(rows) == 4
    assert all(getattr(r, "setup_failed", False) for r in rows), [r.error for r in rows]
    assert not any(r.arbiter_solved for r in rows)
    assert world.finals() == [], f"{module}: an earlier run's final file survived"
    cells = _summary(world.runs, capsys, RUNNERS[module])
    assert cells == ["4", "0", "-", "0", "4"], cells  # attempts, no verdict, pass@1, solved, setup


@pytest.mark.parametrize("module", list(RUNNERS))
def test_d1_a_setup_crash_is_setup_failed_not_unsolved(monkeypatch: Any, tmp_path: Path,
                                                       capsys: Any, module: str) -> None:
    """Scratch D4, inverted: with no stale files and every attempt failing at setup, the rows
    are not "unsolved" (which would lower the system's pass@1 for an infrastructure fault)."""
    world = runner_world(monkeypatch, tmp_path, module, SOLVED, agent="setup_crash", stale=False)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    rows = world.rows()
    assert len(rows) == 4 and world.calls == []
    unsolved = [r for r in rows if not r.arbiter_solved and not r.arbiter_no_verdict
                and not getattr(r, "setup_failed", False)]
    assert unsolved == [], f"{module}: {len(unsolved)} setup crashes scored unsolved"


@pytest.mark.parametrize("module", list(RUNNERS))
def test_d1_a_crash_in_the_agent_s_first_round_is_judged(monkeypatch: Any, tmp_path: Path,
                                                         capsys: Any, module: str) -> None:
    """Once the agent's timer started, a crash is the attempt's own: never setup failed. The
    two file runners score the agent's work file; the two IPS runners have no final file
    (they write it at a normal end only) and score unsolved, with no earlier file used."""
    world = runner_world(monkeypatch, tmp_path, module, UNSOLVED, agent="round_crash", stale=True)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    rows = world.rows()
    assert len(rows) == 4
    assert not any(getattr(r, "setup_failed", False) for r in rows)
    assert not any(r.arbiter_solved or r.arbiter_no_verdict for r in rows)
    copies_work_file = module in ("run_isabelle_mcp", "run_autocorrode_iq")
    assert len(world.calls) == (4 if copies_work_file else 0), (module, len(world.calls))
    assert all("the model API is down" in (r.error or "") for r in rows), [r.error for r in rows]


@pytest.mark.parametrize("module", list(RUNNERS))
def test_d1_an_attempt_that_fails_before_its_own_handler_is_setup_failed(
        monkeypatch: Any, tmp_path: Path, capsys: Any, module: str) -> None:
    """``main``'s own handler (``run_attempt`` raised before its ``try``) records setup failed."""
    world = runner_world(monkeypatch, tmp_path, module, SOLVED, agent="setup_crash", stale=False)

    async def broken(*_a: Any, **_k: Any) -> None:
        raise OSError("cannot open the session log")

    monkeypatch.setattr(world.runner, "run_attempt", broken)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    rows = world.rows()
    assert len(rows) == 4 and all(getattr(r, "setup_failed", False) for r in rows)
    assert all("cannot open the session log" in (r.error or "") for r in rows)


def test_d1_analyze_counts_setup_failed_apart_and_prints_a_dash(monkeypatch: Any, tmp_path: Path,
                                                               capsys: Any) -> None:
    """One solved, one unsolved, two setup failed: pass@1 is 1/2, and the setup failures are
    their own column and error class. A variant with no judged attempt prints "-" (FILL-8)."""
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common.metrics import AttemptResult, append_result  # pylint: disable=import-outside-toplevel
    results = tmp_path / "runs" / "isabelle_pool_server" / "results.jsonl"
    for i, (solved, setup) in enumerate([(True, False), (False, False), (False, True),
                                         (False, True)]):
        append_result(results, AttemptResult(system="isabelle_pool_server", problem="P",
                                             repeat=i, arbiter_solved=solved,
                                             setup_failed=setup, error=None if solved else "x"))
    cells = _summary(tmp_path / "runs", capsys)
    assert cells == ["4", "0", "0.50", "1", "2"], cells
    out_dir = tmp_path / "runs2" / "isabelle_pool_server"
    append_result(out_dir / "results.jsonl", AttemptResult(
        system="isabelle_pool_server", problem="P", repeat=0, setup_failed=True, error="x"))
    assert _summary(tmp_path / "runs2", capsys) == ["1", "0", "-", "0", "1"]
