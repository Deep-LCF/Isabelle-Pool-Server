"""SRV-25 (round 3, U14): big-step's strict-mode check theory. No Isabelle: the build
subprocess is stubbed, and the files it would read are captured while it "runs". Live
coverage: tests/live/test_s3f_strict_bigstep_live.py."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List

import pytest

from server.app.core.config import Server
from server.app.strict import strict_check
from server.app.bigstep.build_verify import BuildVerifier

TEXT = 'theory T imports Main begin\nlemma t: "True" by simp\nend\n'


class _Proc:
    returncode = 0

    async def communicate(self) -> Any:
        return b"Finished\n", b""


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, str]]:
    seen: List[Dict[str, str]] = []

    async def fake(*args: Any, **_: Any) -> _Proc:
        directory = Path(args[args.index("-D") + 1])
        files = {p.name: p.read_text(encoding="utf-8") for p in directory.iterdir()}
        seen.append({**files, "<theories>": " ".join(map(str, args[args.index("-D") + 2:]))})
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    return seen


def _verify(tmp_path: Path, text: str = TEXT) -> Any:
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    return v, asyncio.run(v.verify(theory_name="T", theory_text=text, dependencies=["Main"],
                                   field="HOL", timeout=60))


def test_strict_mode_adds_the_check_theory(builds: List[Dict[str, str]], tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False, raising=False)
    _verify(tmp_path)
    files = builds[0]
    checks = [n for n in files if n.startswith("IPS_Check_")]
    assert len(checks) == 1 and files["<theories>"] == f"T {checks[0][:-4]}"
    assert "ROOT" not in files  # Isabelle's process_theories makes the session
    body = files[checks[0]]
    assert 'imports "Draft.T"' in body  # qualified: no clash with a library `T` (IR-35)
    assert 'theory_long_name ips_user = "Draft.T"' in body  # the theory checked is ours (IR-20)
    assert "structure IPS_Strict" in body and "check_file" in body
    assert "ML_file" not in body  # embedded: not a session source outside the directory


def test_permissive_mode_is_a_plain_build(builds: List[Dict[str, str]], tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True, raising=False)
    _verify(tmp_path)
    assert not [n for n in builds[0] if n.startswith("IPS_Check_")]
    assert builds[0]["<theories>"] == "T"


def test_the_cache_key_depends_on_the_mode(builds: List[Dict[str, str]], tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def twice() -> None:
        for allow in (False, True, False):
            monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", allow, raising=False)
            await v.verify(theory_name="T", theory_text=TEXT, dependencies=["Main"], field="HOL",
                           timeout=60)

    asyncio.run(twice())
    assert len(builds) == 2  # strict, permissive; the second strict call is cached


def test_every_check_theory_has_its_own_nonce(tmp_path: Path) -> None:
    names = {strict_check.write_check_theory(tmp_path, "T") for _ in range(5)}
    assert len(names) == 5 and all(n.startswith("IPS_Check_") for n in names)


def test_the_checks_message_becomes_the_error() -> None:
    log = ("Running Draft ...\n*** IPS strict check (S3f): not accepted as verified in strict "
           "mode:\n***   line 2: `sorry`\n")
    assert strict_check.check_error(log).startswith("IPS strict check (S3f)")  # type: ignore[union-attr]
    assert strict_check.check_error("Finished") is None


def test_a_duplicate_theory_name_at_the_check_is_explained() -> None:
    log = ('*** exception THEORY raised (line 383 of "context.ML"):\n***   Duplicate theory name\n'
           '*** At command "theory" (line 1 of "/tmp/b/IPS_Check_ab12.thy")\n')
    msg = strict_check.check_error(log, "IPS_Check_ab12", "List")
    assert msg is not None and msg.startswith("IPS strict check (S3f): theory_name 'List'")
    assert strict_check.check_error(log.replace("IPS_Check_ab12", "Other"), "IPS_Check_ab12",
                                    "List") is None  # only at the check theory
