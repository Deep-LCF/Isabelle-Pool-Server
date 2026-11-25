"""C4 of the fourth fix round (``BUILDER_BRIEF_ROUND2_FIXES4.md`` Part C; owner Q4: "a light host
leaves out each problem whose heap is absent there, records it, and counts it apart; it does not
refuse the whole run"; re-audit EVAL5-1, EVAL5-2, EVAL5-4).

On a light build host the MCP-comparison preflight leaves out each problem whose heap is absent
there (its first arbiter call would build that heap inside an attempt's budget): it records the
problem, the heap and the reason in the manifest (``preflight.left_out``), prints a line, and the
run goes on with the rest. ``analyze.py`` shows those problems apart (a ``left out`` column and a
list), never in pass@1: they have no attempt. A run with no problem left is refused (exit 3, no
run folder). The check runs after the two contract probes and before any header probe (EVAL5-2).
A heap listing that answers but lacks HOL counts HOL as there: the good contract probe built on
it a moment before (EVAL5-1).

The third round refused the whole run (``tests/test_round2_fixes3_eval_c5.py``, now changed to
this rule), and with the default problems (one imports ``HOL-Computational_Algebra``, EVAL5-4)
every run on the owner's light host was refused. The reviewer's scratch tests
``r5audit_EVAL/test_eval_r5.py`` (``…empty_listing…``, ``…default_problems…``), inverted. Fakes
only: no server, no build, no model."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any, List

import pytest

from tests.eval_runner_world import HEAPS_LISTING, MCP_CMP, runner_world
from tests.test_round2_fixes_eval_d4 import _by_name, _install, _mods, _problems

DARWIN = "polyml-5.9.2_arm64_32-darwin"
NO_LIBRARY = {"heaps": [{**h, "platform": DARWIN} for h in HEAPS_LISTING["heaps"]
                        if h["session"] != "HOL-Library"]}


def _posts(srv: Any) -> List[str]:
    return [p["theory_name"] for p in srv.posts]


def _headers(srv: Any) -> List[str]:
    return [p["field"] for p in srv.posts if p["theory_name"].startswith("IPS_Preflight_Header")]


def _pre(monkeypatch: Any, tmp_path: Path, listing: Any, *imports: List[str],
         env: str | None = None, runner_os: str = "Linux") -> "tuple[Any, Any]":
    srv = _install(monkeypatch)
    srv.heaps = listing
    _a, preflight, _r, _p = _mods(monkeypatch)
    monkeypatch.setattr(preflight.platform, "system", lambda: runner_os)
    if env is not None:
        monkeypatch.setenv("ARBITER_LIGHT_HOST", env)
    out = asyncio.run(preflight.run_preflight("http://arbiter.invalid",
                                              _problems(monkeypatch, tmp_path, *imports)))
    return srv, out


# --------------------------------------------------------------- the preflight: left out, not refused


def test_c4_a_light_host_leaves_out_the_problem_whose_heap_is_absent(monkeypatch: Any,
                                                                     tmp_path: Path,
                                                                     capsys: Any) -> None:
    """The Mac's server (darwin heaps), no HOL-Library heap: Q1 is left out and recorded (problem,
    heap, reason); Q0 is probed and runs; no header probe of Q1 (no build)."""
    srv, out = _pre(monkeypatch, tmp_path, NO_LIBRARY, ["Main"], ["HOL-Library.Multiset"])
    printed = capsys.readouterr().out
    print("C4 left out:", out["left_out"])
    assert out["light_host"] is True and _headers(srv) == ["HOL"]
    (row,) = out["left_out"]
    assert row["problem"] == "Q1" and row["heaps"] == ["HOL-Library"]
    assert row["imports"] == ["HOL-Library.Multiset"] and "HOL-Library" in row["reason"]
    assert "light build host" in row["reason"] and "left out" in printed and "Q1" in printed
    assert out["problems_run"] == ["Q0"]


def test_c4_a_run_with_no_problem_left_is_refused(monkeypatch: Any, tmp_path: Path) -> None:
    srv = _install(monkeypatch)
    srv.heaps = NO_LIBRARY
    arbiter, preflight, _r, _p = _mods(monkeypatch)
    probs = _problems(monkeypatch, tmp_path, ["HOL-Library.Multiset"], ["HOL-Analysis.Analysis"])
    with pytest.raises(arbiter.PreflightRefused) as info:
        asyncio.run(preflight.run_preflight("http://arbiter.invalid", probs))
    msg = str(info.value)
    assert "no problem is left" in msg and "Q0" in msg and "Q1" in msg
    assert "HOL-Library" in msg and "HOL-Analysis" in msg and _headers(srv) == []


def test_c4_the_check_runs_after_the_contract_probes_and_before_any_header_probe(
        monkeypatch: Any, tmp_path: Path) -> None:
    """EVAL5-2: the order the docs now state: the two contract probes (on HOL), then the heap
    listing (once), then the header probes of the problems left in."""
    srv, out = _pre(monkeypatch, tmp_path, NO_LIBRARY, ["HOL-Library.Multiset"], ["Main"])
    assert _posts(srv) == ["IPS_Preflight_Bad", "IPS_Preflight_Good", "IPS_Preflight_Header_0"]
    assert srv.heap_gets == 1 and [r["problem"] for r in out["left_out"]] == ["Q0"]


# ------------------------------------------------------------------------- EVAL5-1: HOL is there


@pytest.mark.parametrize("env,runner_os", [("1", "Linux"), (None, "Darwin")])
def test_c4_a_listing_that_answers_without_hol_counts_hol_as_there(monkeypatch: Any,
                                                                   tmp_path: Path, env: Any,
                                                                   runner_os: str) -> None:
    """Reviewer's scratch test, inverted: an empty (readable) listing on a light host; the good
    contract probe built ``imports Main`` on HOL a moment before, so a Main problem is not left
    out and is probed. The facts say the build host listed no heap images, not "not asked"."""
    srv, out = _pre(monkeypatch, tmp_path, {"heaps": []}, ["Main"], env=env, runner_os=runner_os)
    assert out["light_host"] is True and out["left_out"] == [] and _headers(srv) == ["HOL"]
    assert "not asked" not in out["build_host"]["light_by"]
    if env is None:
        assert "listed no heap images" in out["build_host"]["light_by"]


# --------------------------------------------- EVAL5-4: the default problems on the light host


def test_c4_the_default_problems_on_a_light_host_run_the_one_whose_heap_is_there(
        monkeypatch: Any) -> None:
    """Reviewer's scratch test (b), inverted: ``ARBITER_LIGHT_HOST=1``, the image's heaps (HOL,
    HOL-Library): numbertheory_x5neqy2p4 imports HOL-Computational_Algebra (absent): left out;
    imo_2019_p1 (Complex_Main) runs. Before, the whole run was refused."""
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common.problems import load_problems  # pylint: disable=import-outside-toplevel
    probs = load_problems(Path(MCP_CMP) / "problems")
    print("default problems:", [(p.name, p.imports) for p in probs])
    srv = _install(monkeypatch)
    monkeypatch.setenv("ARBITER_LIGHT_HOST", "1")
    _a, preflight, _r, _p = _mods(monkeypatch)
    out = asyncio.run(preflight.run_preflight("http://arbiter.invalid", probs))
    assert [r["problem"] for r in out["left_out"]] == ["numbertheory_x5neqy2p4"]
    assert out["left_out"][0]["heaps"] == ["HOL-Computational_Algebra"]
    assert out["problems_run"] == ["imo_2019_p1"] and _headers(srv) == ["HOL"]


# ------------------------------------------------ the runner, the manifest and analyze.py


def _analyze(runs: Path, capsys: Any) -> str:
    spec = importlib.util.spec_from_file_location("mcp_cmp_analyze_c4", MCP_CMP / "analyze.py")
    analyze = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(analyze)  # type: ignore[union-attr]
    capsys.readouterr()
    analyze.summarize(runs)
    return capsys.readouterr().out


def test_c4_the_runner_runs_the_rest_records_the_left_out_and_analyze_counts_it_apart(
        monkeypatch: Any, tmp_path: Path, capsys: Any) -> None:
    """A fake light host with one absent heap (the owner's brief): P2 imports HOL-Library, which
    the Mac's server lacks. The run runs P1 (two attempts, solved), records P2 in the manifest,
    and analyze.py shows pass@1 1.00 over P1's two attempts and P2 apart as left out."""
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", _by_name(),
                         agent="done", stale=False, preflight=True)
    p2 = world.problems / "P2.thy"
    p2.write_text(p2.read_text(encoding="utf-8").replace("imports Main",
                                                         'imports "HOL-Library.Multiset"'),
                  encoding="utf-8")
    srv = _install(monkeypatch)
    srv.heaps = NO_LIBRARY
    asyncio.run(world.runner.main())
    capsys.readouterr()
    (run,) = world.run_dirs()
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    (left,) = manifest["preflight"]["left_out"]
    assert manifest["status"] == "complete"
    assert left["problem"] == "P2" and left["heaps"] == ["HOL-Library"] and left["reason"]
    assert sorted((r.problem, r.repeat) for r in world.rows()) == [("P1", 0), ("P1", 1)]
    assert not [p for p in _posts(srv) if p.startswith("P2")]  # P2 was never scored
    out = _analyze(world.runs, capsys)
    print(out)
    head = next(l for l in out.splitlines() if l.startswith("| System |"))
    cols = [c.strip() for c in head.strip("|").split("|")]
    row = next(l for l in out.splitlines() if l.startswith("| isabelle_pool_server |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[2:5] == ["2", "0", "1.00"]  # attempts, no verdict, pass@1: P1 only
    assert cells[cols.index("left out")] == "1"
    listed = out.split("left out by the preflight", 1)[1]
    assert "P2" in listed and "HOL-Library" in listed


def test_c4_a_problem_a_resume_ran_is_no_longer_counted_left_out(monkeypatch: Any,
                                                                   tmp_path: Path,
                                                                   capsys: Any) -> None:
    """The first start leaves P2 out (no HOL-Library heap); the heap is built; ``--resume`` runs
    P2's attempts in the same run. The resume's entry records no left-out problem, and analyze.py
    counts P2 in pass@1 (four attempts) and no longer as left out."""
    import sys  # pylint: disable=import-outside-toplevel
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", _by_name(),
                         agent="done", stale=False, preflight=True)
    p2 = world.problems / "P2.thy"
    p2.write_text(p2.read_text(encoding="utf-8").replace("imports Main",
                                                         'imports "HOL-Library.Multiset"'),
                  encoding="utf-8")
    srv = _install(monkeypatch)
    srv.heaps = NO_LIBRARY
    asyncio.run(world.runner.main())
    (run,) = world.run_dirs()
    srv.heaps = {"heaps": [{**h, "platform": DARWIN} for h in HEAPS_LISTING["heaps"]]}
    monkeypatch.setattr(sys, "argv", sys.argv + ["--resume", run.name])
    asyncio.run(world.runner.main())
    capsys.readouterr()
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert [r["problem"] for r in manifest["preflight"]["left_out"]] == ["P2"]
    assert manifest["resumes"][-1]["preflight"]["left_out"] == []
    assert sorted((r.problem, r.repeat) for r in world.rows()) == [
        ("P1", 0), ("P1", 1), ("P2", 0), ("P2", 1)]
    out = _analyze(world.runs, capsys)
    head = next(l for l in out.splitlines() if l.startswith("| System |"))
    cols = [c.strip() for c in head.strip("|").split("|")]
    row = next(l for l in out.splitlines() if l.startswith("| isabelle_pool_server |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[2] == "4" and cells[cols.index("left out")] == "0"
    assert "left out by the preflight" not in out


def test_c4_the_runner_refuses_when_every_problem_is_left_out(monkeypatch: Any, tmp_path: Path,
                                                             capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", _by_name(),
                         agent="done", stale=False, preflight=True)
    for name in ("P1", "P2"):
        p = world.problems / f"{name}.thy"
        p.write_text(p.read_text(encoding="utf-8").replace("imports Main",
                                                           'imports "HOL-Library.Multiset"'),
                     encoding="utf-8")
    srv = _install(monkeypatch)
    srv.heaps = NO_LIBRARY
    arbiter, _p, _r, _x = _mods(monkeypatch)
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    err = capsys.readouterr().err
    assert info.value.code == 3 and "REFUSED (nothing ran)" in err and "no problem is left" in err
    assert world.run_dirs() == [] and world.rows() == [] and _headers(srv) == []
