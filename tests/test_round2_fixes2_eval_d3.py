"""D3 of the second fix round (``BUILDER_BRIEF_ROUND2_FIXES2.md`` Part D; owner, 2026-11-23,
Q6 (i)): ``--resume`` runs again the attempts recorded as ``setup_failed``. Such an attempt
never reached the agent, so running it again scores nothing twice. Its row leaves
``results.jsonl`` (one row per attempt stays true) and is kept in ``setup_failed.jsonl``; the
manifest's resume entry names it. A scored row, a row with no verdict and an unscored attempt
are handled as before.

Before (``22733a5``, the eval helper's choice row 3 of the re-audit): a setup-failed row counted
as done, so a run with a setup outage could not be completed by resume. No Isabelle, no server,
no model, no MCP server."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, List, Tuple

from tests.eval_runner_world import MCP_CMP, SOLVED, UNSOLVED, runner_world


def _attempts(monkeypatch: Any, world: Any) -> List[Tuple[str, int]]:
    ran: List[Tuple[str, int]] = []
    real = world.runner.run_attempt

    async def wrapped(problem: Any, repeat: int, *a: Any, **k: Any) -> None:
        ran.append((problem.name, repeat))
        await real(problem, repeat, *a, **k)

    monkeypatch.setattr(world.runner, "run_attempt", wrapped)
    return ran


def _setup_fails_at(monkeypatch: Any, world: Any, crash: List[int]) -> List[int]:
    """The MCP server does not come up for the attempts whose number (1, 2, ...) is in
    ``crash``; the others get the world's fake session. Returns the attempt counter."""
    real = world.runner.mcp_session
    n: List[int] = [0]

    @asynccontextmanager
    async def flaky(*a: Any, **k: Any) -> Any:
        n[0] += 1
        if n[0] in crash:
            raise RuntimeError("the MCP server did not come up")
        async with real(*a, **k) as session:
            yield session

    monkeypatch.setattr(world.runner, "mcp_session", flaky)
    return n


def _manifest(run: Path) -> dict:
    return json.loads((run / "manifest.json").read_text(encoding="utf-8"))


def _resume(monkeypatch: Any, run: Path) -> None:
    monkeypatch.setattr(sys, "argv", sys.argv + ["--resume", run.name])


def _pairs(rows: List[Any]) -> List[Tuple[str, int]]:
    return sorted((r.problem, r.repeat) for r in rows)


def test_d3_resume_runs_a_setup_failed_attempt_again(monkeypatch: Any, tmp_path: Path,
                                                     capsys: Any) -> None:
    """The brief's test: a resumed run with a setup-failed row runs it."""
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", SOLVED, agent="done",
                         stale=False)
    _setup_fails_at(monkeypatch, world, crash=[2])  # P1 rep1's MCP server does not come up
    asyncio.run(world.runner.main())
    (run,) = world.run_dirs()
    first = {(r.problem, r.repeat): r for r in world.rows()}
    assert first[("P1", 1)].setup_failed and len(world.calls) == 3
    _setup_fails_at(monkeypatch, world, crash=[])
    ran = _attempts(monkeypatch, world)
    _resume(monkeypatch, run)
    asyncio.run(world.runner.main())
    out = capsys.readouterr().out
    assert ran == [("P1", 1)], ran  # only the setup-failed attempt; scored rows never again
    rows = world.rows()
    assert _pairs(rows) == [("P1", 0), ("P1", 1), ("P2", 0), ("P2", 1)]  # one row per attempt
    by_pair = {(r.problem, r.repeat): r for r in rows}
    assert by_pair[("P1", 1)].arbiter_solved and not by_pair[("P1", 1)].setup_failed
    assert len(world.calls) == 4 and world.run_dirs() == [run]
    kept = [json.loads(x) for x in (run / "setup_failed.jsonl").read_text().splitlines()]
    assert [(k["problem"], k["repeat"], k["setup_failed"]) for k in kept] == [("P1", 1, True)]
    m = _manifest(run)
    assert m["status"] == "complete" and m["resumes"][-1]["rerun_setup_failed"] == [["P1", 1]]
    assert "recorded as setup failed: P1 rep1" in out


def test_d3_a_rerun_that_fails_in_setup_again_is_one_setup_failed_row(monkeypatch: Any,
                                                                       tmp_path: Path,
                                                                       capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", SOLVED,
                         agent="setup_crash", stale=False)
    asyncio.run(world.runner.main())
    (run,) = world.run_dirs()
    assert all(r.setup_failed for r in world.rows()) and world.calls == []
    ran = _attempts(monkeypatch, world)
    _resume(monkeypatch, run)
    asyncio.run(world.runner.main())  # the MCP server is still down
    capsys.readouterr()
    assert ran == [("P1", 0), ("P1", 1), ("P2", 0), ("P2", 1)]
    rows = world.rows()
    assert _pairs(rows) == [("P1", 0), ("P1", 1), ("P2", 0), ("P2", 1)]
    assert all(r.setup_failed for r in rows) and world.calls == []
    assert len((run / "setup_failed.jsonl").read_text().splitlines()) == 4
    assert _manifest(run)["resumes"][-1]["rerun_setup_failed"] == [["P1", 0], ["P1", 1],
                                                                   ["P2", 0], ["P2", 1]]


def test_d3_resume_still_never_runs_a_judged_or_no_verdict_row(monkeypatch: Any,
                                                               tmp_path: Path,
                                                               capsys: Any) -> None:
    no_verdict = SOLVED.__class__(503, json={"error": "memory_pressure", "detail": "x",
                                             "state": "unchanged", "retry": "after_seconds"},
                                  request=SOLVED.request)
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server",
                         [SOLVED, UNSOLVED, no_verdict, SOLVED], agent="done", stale=False)
    asyncio.run(world.runner.main())
    (run,) = world.run_dirs()
    before = (run / "results.jsonl").read_text()
    ran = _attempts(monkeypatch, world)
    _resume(monkeypatch, run)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    assert ran == [] and (run / "results.jsonl").read_text() == before
    assert not (run / "setup_failed.jsonl").exists()
    assert _manifest(run)["resumes"][-1]["rerun_setup_failed"] == []


def test_d3_take_setup_failed_keeps_every_other_line_as_written(monkeypatch: Any,
                                                                tmp_path: Path) -> None:
    """Rows of problems not selected and repeats beyond the run's are kept; the other lines
    stay byte for byte (a field this version does not know included)."""
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common import rundir, run_driver  # pylint: disable=import-outside-toplevel

    run = rundir.Run(tmp_path, {"run_id": "r"})
    lines = [
        {"system": "s", "problem": "P1", "repeat": 0, "setup_failed": True, "x_future": 1},
        {"system": "s", "problem": "P1", "repeat": 1, "arbiter_solved": True, "x_future": 2},
        {"system": "s", "problem": "P9", "repeat": 0, "setup_failed": True},   # not selected
        {"system": "s", "problem": "P2", "repeat": 5, "setup_failed": True},   # beyond repeats
        {"system": "s", "problem": "P2", "repeat": 1, "setup_failed": True},
    ]
    text = "".join(json.dumps(x) + "\n" for x in lines)
    run.results_path.write_text(text)

    class _P:
        def __init__(self, name: str) -> None:
            self.name = name

    taken = run_driver.take_setup_failed(run, [_P("P1"), _P("P2")], repeats=2)
    assert taken == [["P1", 0], ["P2", 1]]
    left = run.results_path.read_text().splitlines()
    assert left == [json.dumps(lines[i]) for i in (1, 2, 3)]
    kept = (tmp_path / "setup_failed.jsonl").read_text().splitlines()
    assert kept == [json.dumps(lines[i]) for i in (0, 4)]
    assert run_driver.take_setup_failed(run, [_P("P1"), _P("P2")], repeats=2) == []
