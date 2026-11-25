"""D6 of the second fix round (``BUILDER_BRIEF_ROUND2_FIXES2.md`` Part D; re-audit EVAL3-5,
EVAL3-6, EVAL3-7):

- EVAL3-5: the preflight asks the build host (the arbiter server, ``GET
  /api/v1/heaps/available``), not the runner's OS, whether it is light and which heaps exist; on
  a light build host a header probe is sent only when its heaps already exist there.
- EVAL3-6: the manifest's config hash covers the prompt variant's text and the MCP launch
  config (hashed, never stored).
- EVAL3-7: a test that fails when D1's ``start_final_file`` deletes nothing (mutant MD1a): an
  attempt interrupted after its final write, resumed, crashing after its timer started, must
  not be scored from its old final file.

The reviewer's scratch test ``r3audit_EVAL/test_eval_r3.py::test_eval3_6``, inverted. No
Isabelle, no server, no model, no MCP server."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from tests.eval_runner_world import HEAPS_LISTING, MCP_CMP, SOLVED, runner_world
from tests.test_round2_fixes_eval_d4 import _by_name, _install, _mods, _problems

LINUX = HEAPS_LISTING
DARWIN = {"heaps": [{**h, "platform": "polyml-5.9.2_arm64_32-darwin"}
                    for h in HEAPS_LISTING["heaps"] if h["session"] != "HOL-Library"]}


def _pre(monkeypatch: Any, tmp_path: Path, listing: Any, *imports: List[str],
         runner_os: str = "Linux", env: str | None = None) -> "tuple[Any, Dict[str, Any]]":
    srv = _install(monkeypatch)
    srv.heaps = listing
    _a, preflight, _r, _p = _mods(monkeypatch)
    monkeypatch.setattr(preflight.platform, "system", lambda: runner_os)
    if env is not None:
        monkeypatch.setenv("ARBITER_LIGHT_HOST", env)
    probs = _problems(monkeypatch, tmp_path, *imports)
    out = asyncio.run(preflight.run_preflight("http://arbiter.invalid", probs))
    return srv, out


def _pre_refused(monkeypatch: Any, tmp_path: Path, listing: Any, *imports: List[str],
                 runner_os: str = "Linux", env: str | None = None) -> "tuple[Any, str]":
    """``_pre`` for a run the preflight refuses (C5, EVAL4-5): the server and the refusal."""
    srv = _install(monkeypatch)
    srv.heaps = listing
    arbiter, preflight, _r, _p = _mods(monkeypatch)
    monkeypatch.setattr(preflight.platform, "system", lambda: runner_os)
    if env is not None:
        monkeypatch.setenv("ARBITER_LIGHT_HOST", env)
    probs = _problems(monkeypatch, tmp_path, *imports)
    with pytest.raises(arbiter.PreflightRefused) as info:
        asyncio.run(preflight.run_preflight("http://arbiter.invalid", probs))
    return srv, str(info.value)


def _probed(srv: Any) -> List[str]:
    return [p["field"] for p in srv.posts if p["theory_name"].startswith("IPS_Preflight_Header")]


# --- EVAL3-5: the build host decides, and a light one builds no missing heap ------------------


def test_d6_a_light_build_host_gets_no_probe_of_a_heap_it_lacks(monkeypatch: Any,
                                                                tmp_path: Path) -> None:
    """The Mac's server (darwin heaps), HOL-Library not built yet: before, the HOL-Library
    header was probed (and its heap built on the Mac). Since the fourth round's C4 (owner Q4) that
    problem is left out (its first scoring would build the heap) and the Main one runs; the build
    host decided "light"."""
    srv, out = _pre(monkeypatch, tmp_path, DARWIN, ["Main"], ["HOL-Library.Multiset"])
    assert _probed(srv) == ["HOL"] and srv.heap_gets == 1
    (row,) = out["left_out"]
    assert row["problem"] == "Q1" and "no HOL-Library heap" in row["reason"]
    assert "build host" in out["build_host"]["light_by"]


def test_d6_the_build_host_not_the_runner_s_os_decides(monkeypatch: Any, tmp_path: Path) -> None:
    """A runner in a Linux container talking to the Mac's server: light (before: every header
    probed, HOL-Analysis built on the Mac; since C5 the absent HOL-Analysis heap refuses the
    run). And a runner on the Mac talking to a Linux build host: every header probed, the
    missing heap built by its probe."""
    srv, msg = _pre_refused(monkeypatch, tmp_path, DARWIN, ["HOL-Analysis.Analysis"],
                            runner_os="Linux")
    assert _probed(srv) == [] and "HOL-Analysis" in msg and "darwin" in msg
    srv2, out2 = _pre(monkeypatch, tmp_path / "b", LINUX, ["Main"], ["HOL-Analysis.Analysis"],
                      runner_os="Darwin")
    assert _probed(srv2) == ["HOL", "HOL-Analysis"] and out2["light_host"] is False
    assert out2["skipped"] == [] and "build host" in out2["build_host"]["light_by"]
    assert [p.get("missing_heaps") for p in out2["probes"][2:]] == [[], ["HOL-Analysis"]]


@pytest.mark.parametrize("env,light", [("1", True), ("0", False)])
def test_d6_the_operator_s_word_on_the_build_host_wins(monkeypatch: Any, tmp_path: Path,
                                                       env: str, light: bool) -> None:
    """A server in a Linux container on the Mac: the listing says linux, the operator says
    light (ARBITER_LIGHT_HOST=1)."""
    listing = LINUX if light else DARWIN
    if light:  # the HOL-Analysis heap is absent there: that problem is left out (C4, owner Q4)
        srv, out = _pre(monkeypatch, tmp_path, listing, ["Main"], ["HOL-Analysis.Analysis"],
                        env=env)
        assert "operator" in out["build_host"]["light_by"] and _probed(srv) == ["HOL"]
        assert [r["problem"] for r in out["left_out"]] == ["Q1"]
        srv, msg = _pre_refused(monkeypatch, tmp_path / "b", listing, ["HOL-Analysis.Analysis"],
                                env=env)  # no problem left: refused
        assert "operator" in msg and "HOL-Analysis" in msg and _probed(srv) == []
        srv, out = _pre(monkeypatch, tmp_path / "c", listing, ["Main"], env=env)
        assert out["light_host"] is True and _probed(srv) == ["HOL"]
        return
    srv, out = _pre(monkeypatch, tmp_path, listing, ["Main"], ["HOL-Analysis.Analysis"], env=env)
    assert out["light_host"] is light and "operator" in out["build_host"]["light_by"]
    assert _probed(srv) == ["HOL", "HOL-Analysis"]


def test_d6_an_unreadable_listing_falls_back_to_the_runner_s_os_and_says_so(
        monkeypatch: Any, tmp_path: Path) -> None:
    srv, out = _pre(monkeypatch, tmp_path, RuntimeError("404 not_found"), ["Main"],
                    runner_os="Darwin")
    host = out["build_host"]
    assert out["light_host"] is True and "runner's OS" in host["light_by"] and not host["ok"]
    # only HOL is known there (the contract probe built on it): the Main header is probed (C5)
    assert _probed(srv) == ["HOL"] and out["skipped"] == []
    srv2, out2 = _pre(monkeypatch, tmp_path / "b", RuntimeError("x"), ["Main"], runner_os="Linux")
    assert out2["light_host"] is False and _probed(srv2) == ["HOL"]
    assert out2["probes"][-1]["missing_heaps"] is None


def test_d6_the_manifest_keeps_the_build_host(monkeypatch: Any, tmp_path: Path,
                                              capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", _by_name(),
                         agent="done", stale=False, preflight=True)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    (run,) = world.run_dirs()
    pre = json.loads((run / "manifest.json").read_text())["preflight"]
    assert pre["build_host"]["ok"] and pre["build_host"]["heaps"] == ["HOL", "HOL-Library", "Pure"]
    assert pre["light_host"] is False


# --- EVAL3-6: the config hash covers the variant's text and the MCP launch config ------------


def _cfg_facts(monkeypatch: Any, env: Dict[str, str], **kw: Any) -> Dict[str, Any]:
    """The reviewer's scratch test's config (EVAL3-6)."""
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common import rundir  # pylint: disable=import-outside-toplevel
    from common.config import MCPServerConfig  # pylint: disable=import-outside-toplevel

    class _P:
        name, full_text = "P", "theory P imports Main begin end"

    model = type("M", (), {"provider": "x", "base_url": "u", "model_id": "m",
                           "temperature": 0.0, "max_tokens": 1})()
    budgets = type("B", (), {"max_rounds": 1, "problem_wall_cap_seconds": 1.0,
                             "tool_timeout_seconds": 1.0})()
    cfg = type("C", (), {"model": model, "budgets": budgets, "system_prompt": None,
                         "arbiter_gym_url": "http://a",
                         "mcp_servers": {"isabelle_pool_server_lsp":
                                         MCPServerConfig(["python", "-m", "x"], env)}})()
    return rundir.config_facts(cfg, system="isabelle_pool_server_lsp", variant="fill",
                               prompt="fill", problems=[_P()], repeats=1, **kw)


def test_d6_another_mcp_env_gives_another_config_hash(monkeypatch: Any) -> None:
    """EVAL3-6 inverted: before, two configs with another LSP MCP env had one hash."""
    from common import rundir  # pylint: disable=import-outside-toplevel
    a = _cfg_facts(monkeypatch, {"ISABELLE_MCP_LSP_FILL_TIMEOUT_S": "30"})
    b = _cfg_facts(monkeypatch, {"ISABELLE_MCP_LSP_FILL_TIMEOUT_S": "5"})
    assert rundir.config_hash(a) != rundir.config_hash(b)
    assert a["mcp_launch_sha256"] and a["mcp_launch_sha256"] != b["mcp_launch_sha256"]
    text = json.dumps(a)
    assert "ISABELLE_MCP_LSP_FILL_TIMEOUT_S" not in text and '"30"' not in text  # hash only


def test_d6_another_variant_text_gives_another_config_hash(monkeypatch: Any) -> None:
    from common import rundir  # pylint: disable=import-outside-toplevel
    env = {"K": "v"}
    a = _cfg_facts(monkeypatch, env, prompt_text="Prove it. {file_path}")
    b = _cfg_facts(monkeypatch, env, prompt_text="Prove it with sledgehammer. {file_path}")
    assert rundir.config_hash(a) != rundir.config_hash(b)
    assert a["prompt"] == "fill" and "Prove it" not in json.dumps(a)


def test_d6_the_runner_s_own_launch_config_counts(monkeypatch: Any) -> None:
    """``mcp_launch`` given (the LSP variant's capped env) wins over the config's entry."""
    from common import rundir  # pylint: disable=import-outside-toplevel
    from common.config import MCPServerConfig  # pylint: disable=import-outside-toplevel
    env = {"K": "v"}
    plain = _cfg_facts(monkeypatch, env)
    capped = _cfg_facts(monkeypatch, env,
                        mcp_launch=MCPServerConfig(["python", "-m", "x"], {**env, "P": "1"}))
    assert rundir.config_hash(plain) != rundir.config_hash(capped)


def test_d6_every_runner_hashes_its_launch_config_and_the_lsp_its_variant_text() -> None:
    import ast  # pylint: disable=import-outside-toplevel
    from tests.eval_runner_world import RUNNERS  # pylint: disable=import-outside-toplevel
    for module in RUNNERS:
        tree = ast.parse((MCP_CMP / f"{module}.py").read_text(encoding="utf-8"))
        (drive,) = [c for c in ast.walk(tree) if isinstance(c, ast.Call)
                    and ast.unparse(c.func) == "drive"]
        kw = {k.arg: ast.unparse(k.value) for k in drive.keywords}
        assert "mcp_launch" in kw, module
        if module == "run_isabelle_pool_server_lsp":
            assert kw["prompt_text"] == "_variant_text(variant)"
            assert kw["mcp_launch"] == "_variant_mcp_config(cfg, variant)"


def test_d6_a_resume_of_a_run_from_before_the_hash_says_why(monkeypatch: Any,
                                                            tmp_path: Path) -> None:
    from common import rundir  # pylint: disable=import-outside-toplevel
    now = _cfg_facts(monkeypatch, {"K": "v"})
    old = {k: v for k, v in now.items() if k not in ("mcp_launch_sha256", "prompt_text_sha256")}
    manifest = {"server": {"url": "u", "stable": {}}, "config": old,
                "config_hash": rundir.config_hash(old)}
    (changed,) = rundir.changes(manifest, config=now, server={"url": "u", "stable": {}})
    assert "mcp_launch_sha256" in changed and "predates" in changed


# --- EVAL3-7: D1's delete at an attempt's start has a test (mutant MD1a) -----------------------


@pytest.mark.parametrize("module", ["run_isabelle_pool_server", "run_isabelle_pool_server_lsp"])
def test_d6_a_resumed_attempt_is_never_scored_from_its_old_final_file(
        monkeypatch: Any, tmp_path: Path, capsys: Any, module: str) -> None:
    """P1 rep1 wrote its final file and was interrupted before its row. On resume it runs again
    and its model crashes once the timer started: the two IPS runners then have no final file,
    so the attempt is unsolved. Without D1's delete, the old (solved) file was scored."""
    world = runner_world(monkeypatch, tmp_path, module, SOLVED, agent="done", stale=False)
    asyncio.run(world.runner.main())
    (run,) = world.run_dirs()
    final = run / "P1_rep1.thy"
    assert final.is_file() and len(world.calls) == 4
    lines = (run / "results.jsonl").read_text().splitlines()
    kept = [x for x in lines if not (json.loads(x)["problem"] == "P1"
                                     and json.loads(x)["repeat"] == 1)]
    assert len(kept) == 3
    (run / "results.jsonl").write_text("".join(x + "\n" for x in kept))
    m = json.loads((run / "manifest.json").read_text())
    m.update(status="interrupted", stop_reason="KeyboardInterrupt")
    (run / "manifest.json").write_text(json.dumps(m))

    class Crash:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        async def chat(self, *_a: Any, **_k: Any) -> Any:
            raise RuntimeError("the model API is down")

    from common import model  # pylint: disable=import-outside-toplevel
    for mod in (world.runner, model):  # the LSP runner imports it from common.model at call time
        if hasattr(mod, "ModelClient"):
            monkeypatch.setattr(mod, "ModelClient", Crash)
    monkeypatch.setattr(sys, "argv", sys.argv + ["--resume", run.name])
    asyncio.run(world.runner.main())
    capsys.readouterr()
    by_pair = {(r.problem, r.repeat): r for r in world.rows()}
    again = by_pair[("P1", 1)]
    assert not again.arbiter_solved and "the model API is down" in (again.error or "")
    assert len(world.calls) == 4 and not final.exists()  # never sent to the arbiter
