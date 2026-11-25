"""REPL-33 (S3d): every `isabelle build` the server runs goes through our `ips_build` tool,
Isabelle's build without the user's preferences file. No Isabelle: the subprocess is
stubbed and its argv recorded."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, List

import pytest

from server.app.core.config import Heap
from server.app.bigstep.build_verify import BuildVerifier
from server.app.heaps.heap_pool import HeapPool


class _Proc:
    returncode = 0

    async def communicate(self) -> Any:
        return b"Build OK\n", b""


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> List[tuple]:
    seen: List[tuple] = []

    async def fake(*args: Any, **_: Any) -> _Proc:
        seen.append(args)
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    return seen


def test_the_tool_name_matches_the_scala_side() -> None:
    assert Heap.BUILD_TOOL == "ips_build"
    scala = (Path(__file__).resolve().parents[1] / "server/repl/src/main/scala/repl/build/ips_build.scala")
    assert f'val TOOL_NAME = "{Heap.BUILD_TOOL}"' in scala.read_text(encoding="utf-8")
    props = (Path(__file__).resolve().parents[1] / "server/repl/etc/build.props").read_text()
    assert "repl.Ips_Build_Tools" in props and "ips_build.scala" in props


def test_bigstep_runs_ips_build(calls: List[tuple], tmp_path: Path) -> None:
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    asyncio.run(v.verify(theory_name="T", theory_text="theory T imports Main begin\nend\n",
                         dependencies=["Main"], field="HOL", timeout=60))
    assert calls, "no build was started"
    assert calls[0][0] == "isabelle" and calls[0][1] == Heap.BUILD_TOOL, calls[0][:3]


def test_heap_pool_runs_ips_build(calls: List[tuple], tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "Bar.thy").write_text("theory Bar imports Main begin\nlemma b: True by simp\nend\n")
    pool = HeapPool(state_dir=str(tmp_path / "state"), allowed_roots=[str(tmp_path)])
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1", built_by="alpha"))
    builds = [c for c in calls if len(c) > 2 and c[2] == "-b"]
    assert builds, calls
    assert builds[0][1] == Heap.BUILD_TOOL, builds[0][:4]
