"""REPL-34 (owner V1): every `isabelle` process the server starts gets only the OS basics;
IPS's settings reach the gateway JVM on stdin and Scala reads them from one object. No
Isabelle: the subprocesses are stubbed."""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

from server.app.core import isabelle_env
from server.app.bigstep.build_verify import BuildVerifier
from server.app.heaps.heap_pool import HeapPool

SCALA = Path(__file__).resolve().parents[1] / "server/repl/src/main/scala/repl"


@pytest.fixture
def secrets_in_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISABELLE_ADMIN_TOKEN", "admin-secret-xyz")
    monkeypatch.setenv("GITHUB_PAT", "ghp-secret")
    monkeypatch.setenv("DATABASE_URL", "postgres://u:pw-secret@h/db")
    monkeypatch.setenv("HOME", "/home/someone")


def test_child_env_holds_only_the_os_basics(secrets_in_env: None) -> None:
    env = isabelle_env.child_env({"MARK": "m"})
    assert set(env) <= set(isabelle_env.OS_BASICS) | {"MARK"}
    assert env["HOME"] == "/home/someone" and env["MARK"] == "m"
    assert not {"admin-secret-xyz", "ghp-secret"} & set(env.values())


def test_ips_settings_are_the_isabelle_variables(secrets_in_env: None) -> None:
    settings = isabelle_env.ips_settings()
    assert "ISABELLE_ADMIN_TOKEN" in settings  # carried, ignored by Repl_Settings
    assert "GITHUB_PAT" not in settings and "DATABASE_URL" not in settings
    assert all(name.startswith("ISABELLE_") for name in settings)


def test_withheld_names_are_names_only(secrets_in_env: None) -> None:
    names = isabelle_env.withheld_names()
    assert "GITHUB_PAT" in names and "HOME" not in names
    assert "ghp-secret" not in " ".join(names)


class _Proc:
    returncode = 0

    async def communicate(self) -> Any:
        return b"Build OK\n", b""


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    seen: List[Dict[str, Any]] = []

    async def fake_async(*args: Any, **kwargs: Any) -> _Proc:
        seen.append({"args": args, **kwargs})
        return _Proc()

    def fake_run(args: Any, **kwargs: Any) -> Any:
        seen.append({"args": args, **kwargs})
        return subprocess.CompletedProcess(args, 0, stdout="/tmp/ips-home\n", stderr="")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_async)
    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def _assert_clean(call: Dict[str, Any]) -> None:
    from server.app.bigstep.build_verify import BUILD_MARK_KEY  # pylint: disable=import-outside-toplevel

    env = call.get("env")
    assert env is not None, f"{call['args'][:3]} inherits the whole environment"
    assert set(env) <= set(isabelle_env.OS_BASICS) | {BUILD_MARK_KEY}, sorted(env)
    if str(call["args"][1]) != "getenv":  # every build carries its marker (audit F9; re-audit G5),
        # a fresh random token, never a server value
        assert re.fullmatch(r"[0-9a-f]{32}", env.get(BUILD_MARK_KEY, "")), (call["args"][:2], sorted(env))


def test_bigstep_builds_get_the_os_basics_only(spawned: List[Dict[str, Any]], secrets_in_env: None,
                                               tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from server.app.bigstep import build_verify  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(build_verify, "_GLOBAL_THEORIES", None)  # the global-theories tool runs too
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    asyncio.run(v.verify(theory_name="T", theory_text="theory T imports Main begin\nend\n",
                         dependencies=["Main"], field="HOL", timeout=60))
    assert {str(c["args"][1]) for c in spawned} >= {"ips_global_theories", "ips_process_theories"}, spawned
    for call in spawned:
        _assert_clean(call)


def test_heap_pool_builds_and_getenv_get_the_os_basics_only(spawned: List[Dict[str, Any]],
                                                            secrets_in_env: None,
                                                            tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "Bar.thy").write_text("theory Bar imports Main begin\nlemma b: True by simp\nend\n")
    pool = HeapPool(state_dir=str(tmp_path / "state"), allowed_roots=[str(tmp_path)])
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1", built_by="alpha"))
    pool._isabelle_home_user()  # pylint: disable=protected-access
    pool._isabelle_home()  # pylint: disable=protected-access
    kinds = {str(c["args"][1]) for c in spawned if len(c["args"]) > 1}
    assert "getenv" in kinds, kinds
    for call in spawned:
        _assert_clean(call)


def test_no_scala_source_reads_the_environment() -> None:
    """IPS's settings come from `Repl_Settings`; `Isabelle_System.getenv` reads Isabelle's
    own settings and stays allowed."""
    bad = []
    for path in sorted(SCALA.rglob("*.scala")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\bsys\.env\b|(?<![A-Za-z_])System\.getenv", line):
                bad.append(f"{path.name}:{n}: {line.strip()}")
    assert not bad, bad


def test_every_setting_scala_reads_is_declared() -> None:
    settings = (SCALA / "gateway" / "repl_settings.scala").read_text(encoding="utf-8")
    declared = set(re.findall(r'"(ISABELLE_[A-Z_]+)"', settings.split("@volatile")[0]))
    used = set()
    for path in SCALA.rglob("*.scala"):
        used |= set(re.findall(r'Repl_Settings\.get\("([A-Z_]+)"\)', path.read_text(encoding="utf-8")))
    assert used and used <= declared, sorted(used - declared)
    assert len(declared) == 10, sorted(declared)
