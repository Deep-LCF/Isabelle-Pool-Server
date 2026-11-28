"""IR-20 (round 3 review; SRV-27 reopened): big-step refuses a `theory_name` that Isabelle
resolves to a global theory, in both modes, before anything is written or built. The names
come from `isabelle ips_global_theories` (Isabelle's `Sessions.Structure.global_theories`),
read once. No Isabelle: subprocesses are stubbed. Live: tests/live/test_ir20_global_theory_live.py."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, List

import pytest

from server.app.core.config import Heap, Server
from server.app.errors import TheoryNameRefused
from server.app.bigstep import build_verify
from server.app.bigstep.build_verify import BuildVerifier

REPO = Path(__file__).resolve().parents[1]
TEXT = 'theory {n} imports Main begin\nlemma bad: "False" by simp\nend\n'


class _Proc:
    def __init__(self, rc: int, out: bytes, err: bytes = b"") -> None:
        self.returncode, self._out, self._err = rc, out, err

    async def communicate(self) -> Any:
        return self._out, self._err


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> List[tuple]:
    seen: List[tuple] = []

    async def fake(*args: Any, **_: Any) -> _Proc:
        seen.append(args)
        if args[1] == Heap.GLOBAL_THEORIES_TOOL:
            return _Proc(0, b"Complex_Main\nMain\nPure\n")
        return _Proc(0, b"Finished\n")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    return seen


def test_the_tool_name_matches_the_scala_side() -> None:
    scala = (REPO / "server/repl/src/main/scala/repl/build/ips_global_theories.scala").read_text()
    assert f'val TOOL_NAME = "{Heap.GLOBAL_THEORIES_TOOL}"' in scala
    assert "Ips_Global_Theories.isabelle_tool" in (
        REPO / "server/repl/src/main/scala/repl/build/ips_build_tools.scala").read_text()
    assert "ips_global_theories.scala" in (REPO / "server/repl/etc/build.props").read_text()


@pytest.mark.parametrize("allow_ml", [True, False], ids=["permissive", "strict"])
@pytest.mark.parametrize("name", ["Main", "Complex_Main", "Pure"])
def test_a_global_name_is_refused_before_any_build(calls: List[tuple], tmp_path: Path, name: str,
                                                   allow_ml: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", allow_ml, raising=False)
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    with pytest.raises(TheoryNameRefused, match="global theories"):
        asyncio.run(v.verify(theory_name=name, theory_text=TEXT.format(n=name), field="HOL",
                             timeout=60))
    assert calls == [] and list(tmp_path.iterdir()) == []  # nothing written, nothing run


def test_another_name_builds(calls: List[tuple], tmp_path: Path) -> None:
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    out = asyncio.run(v.verify(theory_name="List", theory_text=TEXT.format(n="List"),
                               field="HOL", timeout=60))
    assert out.theory_verified and calls[0][1] == Heap.PROCESS_THEORIES_TOOL


def test_the_table_is_read_once_from_the_tool(calls: List[tuple], tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_verify, "_GLOBAL_THEORIES", None)
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def twice() -> None:
        for _ in range(2):
            with pytest.raises(TheoryNameRefused):
                await v.verify(theory_name="Main", theory_text=TEXT.format(n="Main"),
                               field="HOL", timeout=60)

    asyncio.run(twice())
    assert calls == [("isabelle", Heap.GLOBAL_THEORIES_TOOL)]
    assert build_verify._GLOBAL_THEORIES == frozenset({"Complex_Main", "Main", "Pure"})


@pytest.mark.parametrize("rc,out", [(1, b""), (0, b"")], ids=["exit 1", "empty"])
def test_a_failing_tool_verifies_nothing(tmp_path: Path, rc: int, out: bytes,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_verify, "_GLOBAL_THEORIES", None)
    seen: List[tuple] = []

    async def fake(*args: Any, **_: Any) -> _Proc:
        seen.append(args)
        return _Proc(rc, out, b"boom")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    res = asyncio.run(v.verify(theory_name="T", theory_text=TEXT.format(n="T"), field="HOL",
                               timeout=60))
    assert res.theory_verified is False and "global theories" in (res.error or "")
    assert [a[1] for a in seen] == [Heap.GLOBAL_THEORIES_TOOL]  # no build started
    assert build_verify._GLOBAL_THEORIES is None  # retried next time
