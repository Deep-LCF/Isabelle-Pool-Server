"""D3 of the round-2 fixes (``BUILDER_BRIEF_ROUND2_FIXES.md`` Part D; decision 9 = 9e): each run
writes into its own folder ``runs/<system>[/<variant>]/<run_id>/`` with its final files, its
``results.jsonl`` and a manifest (the server's ``GET /`` facts, ``ml_mode``, a hash of the
config, start and end, the stop's reason). ``analyze.py`` shows one run per row and refuses a
stopped or running run unless asked. Rows in ``runs/<system>/results.jsonl`` show as "legacy";
nothing is rewritten. Re-audit EVAL2-3 (a stopped run's prefix scored, and counted twice by a
rerun) and EVAL2-5 (rows with no date or rule).

The reviewer's scratch tests ``r2audit_EVAL/test_eval_r2.py::E3`` (inverted) and
``eval_d9/test_eval_d9.py::D5`` (with manifests). No Isabelle, no server, no model."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, List, Optional

import pytest

from tests.eval_runner_world import MCP_CMP, RUNNERS, SOLVED, UNSOLVED, answer, runner_world


def _analyze(runs: Path, capsys: Any, include: bool = False) -> str:
    spec = importlib.util.spec_from_file_location("mcp_cmp_analyze_d3", MCP_CMP / "analyze.py")
    analyze = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(analyze)  # type: ignore[union-attr]
    capsys.readouterr()
    if include:
        analyze.summarize(runs, include_incomplete=True)
    else:
        analyze.summarize(runs)
    return capsys.readouterr().out


def _rows_of(out: str, system: str) -> List[List[str]]:
    """Each summary row of ``system``: variant, attempts, no verdict, pass@1, solved."""
    return [[c.strip() for c in l.strip("|").split("|")][1:6]
            for l in out.splitlines() if l.startswith(f"| {system} |")]


def _manifest(folder: Path) -> dict:
    return json.loads((folder / "manifest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("module", list(RUNNERS))
def test_d3_each_run_writes_its_own_folder_with_a_manifest(monkeypatch: Any, tmp_path: Path,
                                                           capsys: Any, module: str) -> None:
    """Two runs of the same runner: two folders, each with its manifest, its four rows, its
    final files and logs. Before: one results.jsonl in runs/<system>/ with eight rows."""
    world = runner_world(monkeypatch, tmp_path, module, SOLVED, agent="done", stale=False)
    asyncio.run(world.runner.main())
    asyncio.run(world.runner.main())
    capsys.readouterr()
    runs = world.run_dirs()
    assert len(runs) == 2 and all(r.parent == world.system_dir for r in runs), runs
    for run in runs:
        m = _manifest(run)
        assert m["status"] == "complete" and m["run_id"] == run.name and m["system"] == RUNNERS[module]
        assert m["started_at"] and m["ended_at"] and m["stop_reason"] is None
        assert m["ml_mode"] == "strict" and m["server"]["stable"]["service"] == "Isabelle Pool Server"
        assert len(m["config_hash"]) == 64 and m["config"]["repeats"] == 2
        assert [p["name"] for p in m["config"]["problems"]] == ["P1", "P2"]
        assert m["arbiter_rule"]
        rows = [json.loads(l) for l in (run / "results.jsonl").read_text().splitlines()]
        assert len(rows) == 4 and all(r["arbiter_solved"] for r in rows)
        assert all(r["run_id"] == run.name and r["recorded_at"] and r["arbiter_rule"] for r in rows)
        assert sorted(p.name for p in run.glob("*_rep*.thy")) == [
            "P1_rep0.thy", "P1_rep1.thy", "P2_rep0.thy", "P2_rep1.thy"]
        assert len(list((run / "logs").glob("*.log"))) == 4
    assert not (world.system_dir / "results.jsonl").exists()
    if module in ("run_autocorrode_iq", "run_isabelle_mcp"):  # the agent's work folder stays
        assert (world.system_dir / "work" / "P1.thy").is_file()
    out = _analyze(world.runs, capsys)
    rows = _rows_of(out, RUNNERS[module])
    assert sorted(r[0] for r in rows) == sorted(r.name for r in runs)
    assert all(r[1:5] == ["4", "0", "1.00", "4"] for r in rows), rows


def test_d3_a_stopped_run_is_marked_and_analyze_refuses_it(monkeypatch: Any, tmp_path: Path,
                                                           capsys: Any) -> None:
    """EVAL2-3 (scratch E3, inverted). Run 1 meets a server older than the caller contract
    (solved, solved, then a failed answer with no retry): it stops, and its manifest says so.
    Run 2 (solved, solved, unsolved, unsolved) goes into a folder of its own. analyze.py shows
    run 2 alone (0.50, not 0.67), names run 1 as refused, and shows it only when asked."""
    old_fail = answer(200, {"success": False, "theory_verified": False, "error": "Failed"})
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server",
                         [SOLVED, SOLVED, old_fail, SOLVED, SOLVED, UNSOLVED, UNSOLVED],
                         agent="done", stale=False)
    with pytest.raises(BaseException) as info:  # pylint: disable=broad-exception-caught
        asyncio.run(world.runner.main())
    assert type(info.value).__name__ == "ArbiterStop"
    (stopped,) = world.run_dirs()
    m = _manifest(stopped)
    assert m["status"] == "stopped" and "no `retry`" in m["stop_reason"] and m["ended_at"]
    asyncio.run(world.runner.main())
    capsys.readouterr()
    complete = [r for r in world.run_dirs() if r != stopped]
    assert len(complete) == 1 and _manifest(complete[0])["status"] == "complete"
    out = _analyze(world.runs, capsys)
    assert _rows_of(out, "isabelle_pool_server") == [[complete[0].name, "4", "0", "0.50", "2"]]
    assert "Refused" in out and stopped.name in out and "stopped" in out
    shown = _rows_of(_analyze(world.runs, capsys, include=True), "isabelle_pool_server")
    assert [stopped.name + " [stopped]", "2", "0", "1.00", "2"] in shown, shown


def test_d3_analyze_reports_each_run_on_its_own_row(monkeypatch: Any, tmp_path: Path,
                                                    capsys: Any) -> None:
    """Scratch D5 with manifests: two complete runs are two rows, never one sum."""
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common.metrics import AttemptResult, append_result  # pylint: disable=import-outside-toplevel
    base = tmp_path / "runs" / "isabelle_pool_server"
    for run_id, outcomes in (("20261121T100000Z-aaaaaa", [True, True]),
                             ("20261121T120000Z-bbbbbb", [True, True, False, False])):
        (base / run_id).mkdir(parents=True)
        (base / run_id / "manifest.json").write_text(json.dumps(
            {"run_id": run_id, "status": "complete"}), encoding="utf-8")
        for i, ok in enumerate(outcomes):
            append_result(base / run_id / "results.jsonl",
                          AttemptResult(system="isabelle_pool_server", problem=f"P{i // 2}",
                                        repeat=i % 2, arbiter_solved=ok, error=None if ok else "x"))
    rows = _rows_of(_analyze(tmp_path / "runs", capsys), "isabelle_pool_server")
    assert rows == [["20261121T100000Z-aaaaaa", "2", "0", "1.00", "2"],
                    ["20261121T120000Z-bbbbbb", "4", "0", "0.50", "2"]]
    loaded = [json.loads(l) for l in (base / "20261121T120000Z-bbbbbb" / "results.jsonl")
              .read_text().splitlines()]
    assert all(r["run_id"] == "20261121T120000Z-bbbbbb" for r in loaded)  # stamped from the manifest


def test_d3_legacy_rows_show_as_legacy_and_are_not_rewritten(monkeypatch: Any, tmp_path: Path,
                                                             capsys: Any) -> None:
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common.metrics import AttemptResult  # pylint: disable=import-outside-toplevel
    base = tmp_path / "runs" / "isabelle_pool_server"
    base.mkdir(parents=True)
    rows = [AttemptResult(system="isabelle_pool_server", problem="P", repeat=i,
                          arbiter_solved=i == 0, error=None if i == 0 else "x") for i in range(2)]
    text = "".join(r.to_json() + "\n" for r in rows)
    (base / "results.jsonl").write_text(text, encoding="utf-8")
    out = _analyze(tmp_path / "runs", capsys)
    assert _rows_of(out, "isabelle_pool_server") == [[". (legacy)", "2", "0", "0.50", "1"]]
    assert (base / "results.jsonl").read_text(encoding="utf-8") == text


def test_d3_the_lsp_variant_keeps_its_own_folder_of_runs(monkeypatch: Any, tmp_path: Path,
                                                         capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server_lsp", SOLVED,
                         agent="done", stale=False)
    monkeypatch.setattr(sys, "argv", sys.argv + ["--prompt-variant", "fill_sorries"])
    asyncio.run(world.runner.main())
    capsys.readouterr()
    (run,) = world.run_dirs()
    assert run.parent == world.system_dir / "fill_sorries"
    m = _manifest(run)
    assert m["variant"] == "fill_sorries" and m["config"]["prompt"] == "fill_sorries"
    assert all(r.variant == "fill_sorries" for r in world.rows())
    assert (run / "work").is_dir()  # the LSP runner's per-attempt work folders are the run's


class _Boom(Exception):
    pass


@pytest.mark.parametrize("exc,status", [(None, "complete"), (KeyboardInterrupt(), "interrupted"),
                                        (_Boom("disk full"), "crashed")],
                         ids=["complete", "interrupted", "crashed"])
def test_d3_the_manifest_says_how_the_run_ended(monkeypatch: Any, tmp_path: Path,
                                                exc: Optional[BaseException], status: str) -> None:
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common import rundir  # pylint: disable=import-outside-toplevel
    run = rundir.create_run(tmp_path / "runs" / "s", system="s", variant=None, config={"a": 1},
                            server={"stable": {"ml_mode": "strict"}}, argv=["x"])
    assert _manifest(run.dir)["status"] == "running"
    try:
        with rundir.recording(run):
            if exc is not None:
                raise exc
    except BaseException:  # pylint: disable=broad-exception-caught
        pass
    m = _manifest(run.dir)
    assert m["status"] == status and m["ended_at"], m
    if status == "crashed":
        assert "disk full" in m["stop_reason"]


def test_d3_the_config_hash_follows_the_config(monkeypatch: Any, tmp_path: Path) -> None:
    import dataclasses  # pylint: disable=import-outside-toplevel
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common import config as cfgmod, rundir  # pylint: disable=import-outside-toplevel
    from common.problems import Problem  # pylint: disable=import-outside-toplevel
    cfg = cfgmod.load()
    probs = [Problem(name="P", theorem_name="t", imports=["Main"], statement="s", full_text="T",
                     path=tmp_path / "P.thy")]

    def h(c: Any, ps: Any = probs, repeats: int = 2) -> str:
        return rundir.config_hash(rundir.config_facts(c, system="s", variant=None, prompt="p",
                                                      problems=ps, repeats=repeats))

    same = h(cfg)
    assert h(cfg) == same
    warmer = dataclasses.replace(cfg, model=dataclasses.replace(cfg.model, temperature=0.9))
    assert h(warmer) != same
    assert h(cfg, repeats=3) != same
    edited = [dataclasses.replace(probs[0], full_text="T2")]
    assert h(cfg, ps=edited) != same
