"""D5 of the round-2 fixes (``BUILDER_BRIEF_ROUND2_FIXES.md`` Part D; decision 9: resume).

``--resume <run_id>`` runs only the attempts not yet run and never scores a scored row again. A
stopped attempt's final file is kept as "unscored" (``pending.jsonl``), and resume scores it.
Resume refuses when the server's facts or the config differ from the manifest's, unless
``--allow-changed``. No Isabelle, no server, no model, no MCP server."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, List, Tuple

import pytest

import tests.eval_runner_world as erw
from tests.eval_runner_world import MCP_CMP, SOLVED, UNSOLVED, answer, runner_world

OLD_FAIL = answer(200, {"success": False, "theory_verified": False, "error": "Failed"})  # no retry


def _arbiter(monkeypatch: Any) -> Any:
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common import arbiter  # pylint: disable=import-outside-toplevel
    return arbiter


def _attempts(monkeypatch: Any, world: Any) -> List[Tuple[str, int]]:
    """The attempts the runner starts, recorded."""
    ran: List[Tuple[str, int]] = []
    real = world.runner.run_attempt

    async def wrapped(problem: Any, repeat: int, *a: Any, **k: Any) -> None:
        ran.append((problem.name, repeat))
        await real(problem, repeat, *a, **k)

    monkeypatch.setattr(world.runner, "run_attempt", wrapped)
    return ran


def _stopped_run(monkeypatch: Any, tmp_path: Path, answers: List[Any]) -> Any:
    """A run that stops at its second attempt (P1 rep1: an answer with no retry)."""
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", answers, agent="done",
                         stale=False)
    with pytest.raises(BaseException) as info:  # pylint: disable=broad-exception-caught
        asyncio.run(world.runner.main())
    assert type(info.value).__name__ == "ArbiterStop"
    return world


def _manifest(run: Path) -> dict:
    return json.loads((run / "manifest.json").read_text(encoding="utf-8"))


def _pending(run: Path) -> List[dict]:
    path = run / "pending.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []


def _resume(monkeypatch: Any, run: Path, *extra: str) -> None:
    monkeypatch.setattr(sys, "argv", sys.argv + ["--resume", run.name, *extra])


def test_d5_a_stopped_attempt_is_kept_unscored_with_its_final_file(monkeypatch: Any,
                                                                   tmp_path: Path,
                                                                   capsys: Any) -> None:
    world = _stopped_run(monkeypatch, tmp_path, [SOLVED, OLD_FAIL])
    err = capsys.readouterr().err
    (run,) = world.run_dirs()
    assert [(r.problem, r.repeat) for r in world.rows()] == [("P1", 0)]
    (kept,) = _pending(run)
    assert (kept["problem"], kept["repeat"]) == ("P1", 1) and not kept["arbiter_solved"]
    assert Path(kept["final_thy_path"]) == run / "P1_rep1.thy" and (run / "P1_rep1.thy").is_file()
    log = (run / "logs" / "P1_rep1.log").read_text()
    assert "kept as unscored" in log and "session closed" in log
    assert f"--resume {run.name}" in err


def test_d5_resume_after_a_stop_scores_each_attempt_once(monkeypatch: Any, tmp_path: Path,
                                                         capsys: Any) -> None:
    """The brief's test: resume scores the unscored attempt, runs only P2's two attempts, and
    every pair ends with exactly one row."""
    world = _stopped_run(monkeypatch, tmp_path, [SOLVED, OLD_FAIL, UNSOLVED, SOLVED, SOLVED])
    (run,) = world.run_dirs()
    ran = _attempts(monkeypatch, world)
    _resume(monkeypatch, run)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    assert ran == [("P2", 0), ("P2", 1)], ran
    assert world.run_dirs() == [run]  # the same folder, no new run
    rows = world.rows()
    assert sorted((r.problem, r.repeat) for r in rows) == [("P1", 0), ("P1", 1), ("P2", 0), ("P2", 1)]
    by_pair = {(r.problem, r.repeat): r for r in rows}
    assert by_pair[("P1", 1)].arbiter_solved is False and not by_pair[("P1", 1)].arbiter_no_verdict
    assert by_pair[("P1", 1)].run_id == run.name
    assert len(world.calls) == 5 and _pending(run) == []
    m = _manifest(run)
    assert m["status"] == "complete" and len(m["resumes"]) == 1
    assert m["resumes"][0]["previous_status"] == "stopped" and m["resumes"][0]["changed"] == []
    log = (run / "logs" / "P1_rep1.log").read_text()
    assert "(on resume)" in log


def test_d5_resume_never_scores_a_scored_row_again(monkeypatch: Any, tmp_path: Path,
                                                   capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", SOLVED, agent="done",
                         stale=False)
    asyncio.run(world.runner.main())
    (run,) = world.run_dirs()
    before = (run / "results.jsonl").read_text()
    calls = len(world.calls)
    ran = _attempts(monkeypatch, world)
    _resume(monkeypatch, run)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    assert ran == [] and len(world.calls) == calls
    assert (run / "results.jsonl").read_text() == before


def test_d5_a_second_stop_keeps_the_attempt_unscored_once(monkeypatch: Any, tmp_path: Path,
                                                          capsys: Any) -> None:
    world = _stopped_run(monkeypatch, tmp_path, [SOLVED, OLD_FAIL, OLD_FAIL])
    (run,) = world.run_dirs()
    ran = _attempts(monkeypatch, world)
    _resume(monkeypatch, run)
    with pytest.raises(BaseException) as info:  # pylint: disable=broad-exception-caught
        asyncio.run(world.runner.main())
    capsys.readouterr()
    assert type(info.value).__name__ == "ArbiterStop" and ran == []
    assert [(p["problem"], p["repeat"]) for p in _pending(run)] == [("P1", 1)]
    assert [(r.problem, r.repeat) for r in world.rows()] == [("P1", 0)]
    assert _manifest(run)["status"] == "stopped"


def test_d5_resume_refuses_when_the_server_changed(monkeypatch: Any, tmp_path: Path,
                                                   capsys: Any) -> None:
    world = _stopped_run(monkeypatch, tmp_path, [SOLVED, OLD_FAIL, UNSOLVED, SOLVED, SOLVED])
    (run,) = world.run_dirs()
    monkeypatch.setitem(erw.SERVER_ROOT, "ml_mode", "permissive")
    ran = _attempts(monkeypatch, world)
    _resume(monkeypatch, run)
    arbiter = _arbiter(monkeypatch)
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    err = capsys.readouterr().err
    assert info.value.code == 3 and "ml_mode 'strict' -> 'permissive'" in err, err
    assert ran == [] and _manifest(run)["status"] == "stopped" and len(_pending(run)) == 1
    monkeypatch.setattr(sys, "argv", sys.argv + ["--allow-changed"])
    asyncio.run(world.runner.main())
    capsys.readouterr()
    m = _manifest(run)
    assert m["status"] == "complete" and m["resumes"][-1]["allowed_changed"] is True
    assert any("ml_mode" in c for c in m["resumes"][-1]["changed"])
    assert ran == [("P2", 0), ("P2", 1)]


def test_d5_resume_refuses_a_changed_config(monkeypatch: Any, tmp_path: Path,
                                            capsys: Any) -> None:
    world = _stopped_run(monkeypatch, tmp_path, [SOLVED, OLD_FAIL] + [SOLVED] * 5)
    (run,) = world.run_dirs()
    argv = [a if a != "2" else "3" for a in sys.argv]  # --repeats 3
    monkeypatch.setattr(sys, "argv", argv + ["--resume", run.name])
    arbiter = _arbiter(monkeypatch)
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    assert info.value.code == 3 and "the config" in capsys.readouterr().err
    ran = _attempts(monkeypatch, world)
    monkeypatch.setattr(sys, "argv", argv + ["--resume", run.name, "--allow-changed"])
    asyncio.run(world.runner.main())
    capsys.readouterr()
    assert ran == [("P1", 2), ("P2", 0), ("P2", 1), ("P2", 2)], ran
    assert len(world.rows()) == 6


def test_d5_resume_of_an_unknown_run_is_refused(monkeypatch: Any, tmp_path: Path,
                                                capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", SOLVED, agent="done",
                         stale=False)
    monkeypatch.setattr(sys, "argv", sys.argv + ["--resume", "20990101T000000Z-000000"])
    arbiter = _arbiter(monkeypatch)
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    assert info.value.code == 3 and "no readable run" in capsys.readouterr().err
    assert world.run_dirs() == [] and world.calls == []


def test_d5_a_run_that_still_runs_is_not_resumed(monkeypatch: Any, tmp_path: Path,
                                                 capsys: Any) -> None:
    world = _stopped_run(monkeypatch, tmp_path, [SOLVED, OLD_FAIL])
    (run,) = world.run_dirs()
    m = _manifest(run)
    m.update(status="running", pid=os.getppid())  # a live process on this host, not this one
    (run / "manifest.json").write_text(json.dumps(m))
    _resume(monkeypatch, run)
    arbiter = _arbiter(monkeypatch)
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    assert info.value.code == 3 and "still running" in capsys.readouterr().err


def test_d5_every_runner_takes_resume(monkeypatch: Any, tmp_path: Path) -> None:
    import importlib  # pylint: disable=import-outside-toplevel
    import ast  # pylint: disable=import-outside-toplevel
    for module in erw.RUNNERS:
        tree = ast.parse((MCP_CMP / f"{module}.py").read_text(encoding="utf-8"))
        calls = {ast.unparse(c.func): c for c in ast.walk(tree) if isinstance(c, ast.Call)}
        assert "add_run_args" in calls, module
        kw = {k.arg: ast.unparse(k.value) for k in calls["drive"].keywords}
        assert kw.get("resume") == "args.resume" and kw.get("allow_changed") == "args.allow_changed"
    del importlib
