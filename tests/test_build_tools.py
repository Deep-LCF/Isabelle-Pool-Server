"""Every build the server runs goes through one of the component's fixed-argument tools, which
ignore the user's preferences file: big-step through `ips_process_theories` (Isabelle's
`process_theories`: the theories as its private `Draft` session, no ROOT written), the heap pool
through `ips_build_heap` (Isabelle's `Build.build` of one session, its heap stored). No Isabelle:
the subprocess is stubbed, and its argv and the files of its directory are recorded."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

from server.app.core.config import Heap, Server
from server.app.bigstep.build_verify import BuildVerifier
from server.app.heaps.heap_pool import HeapPool

REPO = Path(__file__).resolve().parents[1]
BUILD_DIR = REPO / "server/repl/src/main/scala/repl/build"
TEXT = "theory T imports Main begin\nlemma t: True by simp\nend\n"


class _Proc:
    returncode = 0

    async def communicate(self) -> Any:
        return b"Finished Draft\n", b""


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    """Each subprocess: its argv, and the files of its ``-D`` directory while it "runs"."""
    seen: List[Dict[str, Any]] = []

    async def fake(*args: Any, **_: Any) -> _Proc:
        argv = [str(a) for a in args]
        files: Dict[str, str] = {}
        if "-D" in argv:
            directory = Path(argv[argv.index("-D") + 1])
            files = {p.name: p.read_text(encoding="utf-8") for p in directory.iterdir()}
        seen.append({"argv": argv, "files": files})
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    return seen


def _bigstep(tmp_path: Path, field: str = "HOL") -> None:
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    asyncio.run(v.verify(theory_name="T", theory_text=TEXT, dependencies=["Main"], field=field,
                         timeout=60))


def _tool_name(source: str) -> str:
    found = re.search(r'val TOOL_NAME = "([a-z_]+)"', (BUILD_DIR / source).read_text(encoding="utf-8"))
    assert found, source
    return found.group(1)


def test_the_tool_names_match_the_scala_side() -> None:
    assert _tool_name("ips_process_theories.scala") == Heap.PROCESS_THEORIES_TOOL
    assert _tool_name("ips_build_heap.scala") == Heap.BUILD_TOOL
    tools = (BUILD_DIR / "ips_build_tools.scala").read_text(encoding="utf-8")
    assert "Ips_Process_Theories.isabelle_tool" in tools and "Ips_Build_Heap.isabelle_tool" in tools
    props = (REPO / "server/repl/etc/build.props").read_text(encoding="utf-8")
    assert "repl.Ips_Build_Tools" in props
    for source in ("ips_process_theories.scala", "ips_build_heap.scala", "ips_build_tools.scala"):
        assert f"src/main/scala/repl/build/{source}" in props, source


def test_both_tools_call_isabelle_without_the_preferences_file() -> None:
    """Isabelle's own functions, called with ``Options.init(prefs = "")``: the user's
    preferences file is never read."""
    big = (BUILD_DIR / "ips_process_theories.scala").read_text(encoding="utf-8")
    heap = (BUILD_DIR / "ips_build_heap.scala").read_text(encoding="utf-8")
    assert "Process_Theories.process_theories(Options.init(prefs = \"\")" in big
    assert "Options.init(prefs = \"\", update = Options.Spec.ISABELLE_BUILD_OPTIONS)" in heap
    assert "Build.build(options" in heap and "build_heap = true" in heap
    for text in (big, heap):
        assert "Options.init()" not in text


def test_bigstep_runs_process_theories_with_fixed_arguments(calls: List[Dict[str, Any]],
                                                             tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True, raising=False)
    _bigstep(tmp_path, field="HOL-Library")
    assert calls, "no build was started"
    argv = calls[0]["argv"]
    directory = argv[5]
    assert argv == ["isabelle", Heap.PROCESS_THEORIES_TOOL, "-l", "HOL-Library", "-D", directory,
                    "T"], argv
    assert Path(directory).parent == tmp_path  # the request's own temporary directory
    assert calls[0]["files"] == {"T.thy": TEXT}  # the theory alone: no ROOT
    assert list(tmp_path.iterdir()) == []  # removed after the build


def test_the_strict_check_theory_is_a_second_theory_of_the_draft_session(
        calls: List[Dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False, raising=False)
    _bigstep(tmp_path)
    argv, files = calls[0]["argv"], calls[0]["files"]
    check = argv[-1]
    assert argv[:5] == ["isabelle", Heap.PROCESS_THEORIES_TOOL, "-l", "HOL", "-D"]
    assert argv[6:] == ["T", check] and check.startswith("IPS_Check_"), argv
    assert set(files) == {"T.thy", f"{check}.thy"}  # no ROOT
    assert 'imports "Draft.T"' in files[f"{check}.thy"]


def test_the_heap_pool_runs_build_heap_with_fixed_arguments(calls: List[Dict[str, Any]],
                                                           tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "Bar.thy").write_text("theory Bar imports Main begin\nlemma b: True by simp\nend\n")
    pool = HeapPool(state_dir=str(tmp_path / "state"), isabelle="isabelle",
                    allowed_roots=[str(tmp_path)])
    entry = asyncio.run(pool.build("alpha", str(proj), session_name="Hp1", built_by="alpha"))
    builds = [c["argv"] for c in calls if c["argv"][1] == Heap.BUILD_TOOL]
    assert builds == [["isabelle", Heap.BUILD_TOOL, "-d", entry["root_dir"], "Hp1"]], calls
    assert (Path(entry["root_dir"]) / "ROOT").is_file()  # the pool's scratch ROOT
