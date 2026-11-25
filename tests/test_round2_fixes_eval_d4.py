"""D4 of the round-2 fixes (``BUILDER_BRIEF_ROUND2_FIXES.md`` Part D; decision 9 = 9d;
EVAL-D9-1): a preflight before the first attempt.

``GET /`` must give an IPS answer with ``ml_mode``; a known-bad theory must score unsolved
(``retry: change_input``) and a known-good one solved, with the run's own
``ARBITER_BUILD_TIMEOUT_S``; one probe per distinct problem header must build. The runner
refuses to start (exit status 3, no run folder, no model call) against an old server, a wrong
path, a timeout above the server's cap, or a header that cannot build. On macOS a header that
needs a heavy session (HOL-Analysis) is not probed: the probe builds run on the Mac only for HOL
and HOL-Library; since the third fix round (C5, EVAL4-5) such a header is skipped and said so
only when its heap is there, and a heap absent there refuses the run. Each probe is sent once.

The reviewer's scratch test ``eval_d9/test_eval_d9.py::D2`` (an undefined parent session scores
unsolved), inverted. Fakes only: no server, no build."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest

from tests.eval_runner_world import (HEAPS_LISTING, MCP_CMP, MEMORY_FACTS, SERVER_ROOT, SOLVED,
                                     UNSOLVED, answer, runner_world)

UNDEFINED = answer(200, {"success": False, "theory_verified": False, "retry": "change_input",
                         "error": '*** Undefined session(s): "HOL-Nonexistent"'})
TIMEOUT_422 = answer(422, {"error": "invalid_request", "state": "unchanged", "retry": "change_input",
                           "detail": [{"type": "less_than_equal", "loc": ["body", "timeout"],
                                       "msg": "Input should be less than or equal to 3600"}]})
BUSY_503 = answer(503, {"error": "memory_pressure", "detail": "used 91%", "state": "unchanged",
                        "retry": "unknown"})


def _mods(monkeypatch: Any) -> Any:
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common import arbiter, preflight, rundir  # pylint: disable=import-outside-toplevel
    from common.problems import Problem  # pylint: disable=import-outside-toplevel
    return arbiter, preflight, rundir, Problem


def _by_name(overrides: Optional[Dict[str, httpx.Response]] = None) -> Callable[[Dict[str, Any]], Any]:
    """Answers by theory name: the bad probe unsolved, everything else solved, unless
    ``overrides`` names the theory (or its field, as ``field:<name>``)."""
    overrides = overrides or {}

    def pick(kw: Dict[str, Any]) -> Any:
        name, field = kw.get("theory_name"), kw.get("field")
        if name in overrides:
            return overrides[name]
        if f"field:{field}" in overrides:
            return overrides[f"field:{field}"]
        return UNSOLVED if name == "IPS_Preflight_Bad" else SOLVED

    return pick


class _Server:
    """A ``PoolAsyncClient`` for the preflight: ``GET /`` answers ``root`` (or raises it), the
    big-step calls answer ``pick``; every request is recorded."""

    def __init__(self, root: Any, pick: Callable[[Dict[str, Any]], Any]) -> None:
        self.root, self.pick = root, pick
        self.gets = 0
        self.memory: Any = dict(MEMORY_FACTS)  # GET /api/v1/memory (round 5's preflight reads it)
        self.memory_gets = 0
        self.heaps: Any = HEAPS_LISTING  # GET /api/v1/heaps/available (round 5, EVAL3-5)
        self.heap_gets = 0
        self.posts: List[Dict[str, Any]] = []
        server = self

        class _Client:
            def __init__(self, **_kw: Any) -> None:
                pass

            async def __aenter__(self) -> "_Client":
                return self

            async def __aexit__(self, *a: Any) -> None:
                return None

            async def health(self) -> Any:
                server.gets += 1
                if isinstance(server.root, BaseException):
                    raise server.root
                return server.root

            async def memory_status(self) -> Any:
                server.memory_gets += 1
                if isinstance(server.memory, BaseException):
                    raise server.memory
                return server.memory

            async def list_available_heaps(self) -> Any:
                server.heap_gets += 1
                if isinstance(server.heaps, BaseException):
                    raise server.heaps
                return server.heaps

            async def verify_bigstep_text(self, **kw: Any) -> Any:
                server.posts.append(kw)
                ans = server.pick(kw)
                if isinstance(ans, BaseException):
                    raise ans
                return ans

        self.client = _Client


def _install(monkeypatch: Any, root: Any = None,
             pick: Optional[Callable[[Dict[str, Any]], Any]] = None) -> _Server:
    arbiter, _pre, rundir, _p = _mods(monkeypatch)
    monkeypatch.delenv("ARBITER_LIGHT_HOST", raising=False)
    srv = _Server(dict(SERVER_ROOT) if root is None else root, pick or _by_name())
    monkeypatch.setattr(arbiter, "PoolAsyncClient", srv.client)
    monkeypatch.setattr(rundir, "PoolAsyncClient", srv.client)
    return srv


def _problems(monkeypatch: Any, tmp_path: Path, *imports: List[str]) -> List[Any]:
    *_x, Problem = _mods(monkeypatch)
    return [Problem(name=f"Q{i}", theorem_name=f"q{i}", imports=list(imp), statement='"True"',
                    full_text="", path=tmp_path / f"Q{i}.thy") for i, imp in enumerate(imports)]


def _run(monkeypatch: Any, problems: List[Any], light: bool = False) -> Any:
    _a, preflight, _r, _p = _mods(monkeypatch)
    return asyncio.run(preflight.run_preflight("http://arbiter.invalid", problems, light=light))


def _refused(monkeypatch: Any, problems: List[Any], light: bool = False) -> str:
    arbiter, *_x = _mods(monkeypatch)
    with pytest.raises(arbiter.PreflightRefused) as info:
        _run(monkeypatch, problems, light)
    return str(info.value)


def test_d4_a_good_server_passes_and_each_probe_is_sent_once(monkeypatch: Any,
                                                             tmp_path: Path) -> None:
    srv = _install(monkeypatch)
    probs = _problems(monkeypatch, tmp_path, ["Main"], ["Main"], ["Complex_Main", "HOL-Library.Multiset"])
    out = _run(monkeypatch, probs)
    names = [p["theory_name"] for p in srv.posts]
    assert names == ["IPS_Preflight_Bad", "IPS_Preflight_Good", "IPS_Preflight_Header_0",
                     "IPS_Preflight_Header_1"], names
    assert srv.gets == 1
    assert [p["field"] for p in srv.posts] == ["HOL", "HOL", "HOL", "HOL-Library"]
    assert 'imports "Complex_Main" "HOL-Library.Multiset"' in srv.posts[3]["theory_text"]
    assert [p["outcome"] for p in out["probes"]] == ["unsolved", "solved", "solved", "solved"]
    assert out["probes"][2]["problems"] == ["Q0", "Q1"] and out["skipped"] == []
    assert out["server"]["stable"]["ml_mode"] == "strict"


def test_d4_a_server_older_than_the_contract_is_refused(monkeypatch: Any, tmp_path: Path) -> None:
    old = {k: v for k, v in SERVER_ROOT.items() if k != "ml_mode"}
    srv = _install(monkeypatch, root=old)
    msg = _refused(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert "no ml_mode" in msg and "caller contract" in msg, msg
    assert srv.posts == []


@pytest.mark.parametrize("root", [httpx.ConnectError("connection refused"),
                                  ValueError("Expecting value: line 1 column 1"),
                                  httpx.HTTPStatusError("404 not_found: Not Found (retry=never)",
                                                        request=httpx.Request("GET", "http://x/"),
                                                        response=httpx.Response(404))],
                         ids=["no server", "not JSON", "a wrong path"])
def test_d4_no_server_a_foreign_one_or_a_wrong_path_is_refused(monkeypatch: Any, tmp_path: Path,
                                                               root: BaseException) -> None:
    srv = _install(monkeypatch, root=root)
    msg = _refused(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert "GET /" in msg and "arbiter.gym_url" in msg, msg
    assert srv.posts == []


def test_d4_a_timeout_above_the_server_s_cap_is_refused(monkeypatch: Any, tmp_path: Path) -> None:
    srv = _install(monkeypatch, pick=lambda kw: TIMEOUT_422)
    msg = _refused(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert "body.timeout" in msg and "ARBITER_BUILD_TIMEOUT_S" in msg, msg
    assert len(srv.posts) == 1  # not sent again


@pytest.mark.parametrize("imports", [["HOL-Nonexistent.Foo"],
                                     ["HOL-Library.Multiset", "HOL-Computational_Algebra.Primes"]],
                         ids=["a parent session the server lacks", "imports from two sessions"])
def test_d4_a_header_that_cannot_build_is_refused(monkeypatch: Any, tmp_path: Path,
                                                  imports: List[str]) -> None:
    """EVAL-D9-1 (scratch D2, inverted): before, every attempt of such a problem scored
    "unsolved", in every system."""
    srv = _install(monkeypatch, pick=_by_name({"IPS_Preflight_Header_1": UNDEFINED}))
    probs = _problems(monkeypatch, tmp_path, ["Main"], imports)
    msg = _refused(monkeypatch, probs)
    assert "Q1" in msg and "does not build" in msg and "Undefined session" in msg, msg
    assert [p["theory_name"] for p in srv.posts][-1] == "IPS_Preflight_Header_1"


def test_d4_a_server_that_verifies_a_false_lemma_is_refused(monkeypatch: Any, tmp_path: Path) -> None:
    _install(monkeypatch, pick=lambda kw: SOLVED)
    msg = _refused(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert "IPS_Preflight_Bad" in msg and "solved" in msg, msg


@pytest.mark.parametrize("ans", [BUSY_503, httpx.ReadTimeout("read timed out")],
                         ids=["503 memory_pressure", "no answer"])
def test_d4_a_probe_with_no_verdict_refuses_and_is_not_retried(monkeypatch: Any, tmp_path: Path,
                                                               ans: Any) -> None:
    srv = _install(monkeypatch, pick=lambda kw: ans)
    msg = _refused(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert "IPS_Preflight_Bad" in msg and ("no verdict" in msg or "no answer" in msg), msg
    assert len(srv.posts) == 1


def test_d4_on_macos_a_heavy_header_is_skipped_and_said(monkeypatch: Any, tmp_path: Path,
                                                        capsys: Any) -> None:
    """The preflight never builds HOL-Analysis on the Mac: the probe is skipped, the manifest
    facts say so, and a line is printed. HOL and HOL-Library are probed. (C5: the HOL-Analysis
    heap is there; an absent one refuses the run, test_round2_fixes3_eval_c5.)"""
    srv = _install(monkeypatch)
    srv.heaps = {"heaps": list(HEAPS_LISTING["heaps"]) + [
        {**HEAPS_LISTING["heaps"][1], "session": "HOL-Analysis", "path": "/heaps/HOL-Analysis"}]}
    probs = _problems(monkeypatch, tmp_path, ["Main"], ["HOL-Library.Multiset"],
                      ["HOL-Analysis.Analysis"], ["HOL-Library.Multiset", "HOL-Analysis.Analysis"])
    out = _run(monkeypatch, probs, light=True)
    printed = capsys.readouterr().out
    assert all(p["field"] in ("HOL", "HOL-Library") for p in srv.posts), srv.posts
    assert not any("HOL-Analysis" in p["theory_text"] for p in srv.posts)
    assert [s["problems"] for s in out["skipped"]] == [["Q2"], ["Q3"]]
    assert all("HOL-Analysis" in s["reason"] for s in out["skipped"]) and out["light_host"]
    assert printed.count("skipped") == 2 and "HOL-Analysis" in printed
    _a, preflight, _r, _p = _mods(monkeypatch)
    monkeypatch.setattr(preflight.platform, "system", lambda: "Darwin")
    assert preflight.light_host() is True
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    assert preflight.light_host() is False


def test_d4_a_runner_refuses_to_start_against_an_old_server(monkeypatch: Any, tmp_path: Path,
                                                            capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", SOLVED, agent="done",
                         stale=False, preflight=True)
    old = {k: v for k, v in SERVER_ROOT.items() if k != "ml_mode"}
    srv = _install(monkeypatch, root=old)
    arbiter, _p, rundir, _x = _mods(monkeypatch)

    async def old_facts(url: str, *_a: Any, **_k: Any) -> Dict[str, Any]:
        return {"url": url, "ok": True, "root": old, "error": None,
                "stable": {k: old.get(k) for k in rundir.STABLE_FACTS}}

    monkeypatch.setattr(rundir, "read_server_facts", old_facts)  # the world's facts had ml_mode
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    err = capsys.readouterr().err
    assert info.value.code == 3 and "REFUSED" in err and "ml_mode" in err, err
    assert world.run_dirs() == [] and world.rows() == [] and srv.posts == []


def test_d4_a_runner_keeps_the_preflight_in_the_manifest(monkeypatch: Any, tmp_path: Path,
                                                         capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", _by_name(),
                         agent="done", stale=False, preflight=True)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    import json  # pylint: disable=import-outside-toplevel
    (run,) = world.run_dirs()
    pre = json.loads((run / "manifest.json").read_text())["preflight"]
    assert [p["name"] for p in pre["probes"]] == ["IPS_Preflight_Bad", "IPS_Preflight_Good",
                                                  "IPS_Preflight_Header_0"]
    assert len(world.calls) == 3 + 4  # three probes, then four attempts
    assert all(r.arbiter_solved for r in world.rows())
