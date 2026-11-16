"""REPL-28 (decision D16) and REPL-34 (owner V1): the Py4J gateway gets a fresh auth token
at every start, together with IPS's settings, as one JSON line on its stdin. Its
environment holds only the OS basics and its marker. No JVM: ``subprocess.Popen`` and
``JavaGateway`` are stubbed."""

from __future__ import annotations

import io
import json
import os
from typing import Any, Dict, List

import pytest

import server.repl.src.python.repl_backend_gateway as gw_mod
from server.app.core import isabelle_env


class _Stdin(io.StringIO):
    def close(self) -> None:  # keep the text readable after the wrapper closes it
        self.closed_by_caller = True


class _FakePopen:
    calls: List[Dict[str, Any]] = []

    def __init__(self, args: Any, **kwargs: Any) -> None:
        self.stdin = _Stdin()
        _FakePopen.calls.append({"args": args, "proc": self, **kwargs})
        self.args = args
        self.pid = 4242
        self.stdout = io.StringIO("12345\n")

    def poll(self) -> None:
        return None


class _FakeJavaGateway:
    params: List[Any] = []

    def __init__(self, gateway_parameters: Any = None, **_: Any) -> None:
        _FakeJavaGateway.params.append(gateway_parameters)


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _FakePopen.calls = []
    _FakeJavaGateway.params = []
    monkeypatch.setattr(gw_mod.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(gw_mod, "JavaGateway", _FakeJavaGateway)
    monkeypatch.setattr(gw_mod, "_gateway_log_dir", lambda: tmp_path)
    monkeypatch.setenv("ISABELLE_ADMIN_TOKEN", "admin-secret-xyz")
    monkeypatch.setenv("ISABELLE_POOL_SIZE", "7")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret")


def _message(call: Dict[str, Any]) -> Dict[str, Any]:
    text = call["proc"].stdin.getvalue()
    assert text.endswith("\n") and text.count("\n") == 1, text
    return json.loads(text)


def test_token_reaches_the_jvm_on_stdin_and_the_gateway_parameters(stubbed: None) -> None:
    gw_mod.ReplBackendGatewayProcess()
    call = _FakePopen.calls[0]
    assert call["stdin"] is gw_mod.subprocess.PIPE
    token = _message(call)["token"]
    assert len(token) >= 32
    assert _FakeJavaGateway.params[0].auth_token == token
    assert getattr(call["proc"].stdin, "closed_by_caller", False)


def test_the_settings_travel_with_the_token(stubbed: None) -> None:
    gw_mod.ReplBackendGatewayProcess()
    settings = _message(_FakePopen.calls[0])["settings"]
    assert settings["ISABELLE_POOL_SIZE"] == "7"
    assert all(name.startswith("ISABELLE_") for name in settings)
    assert "OPENAI_API_KEY" not in settings


def test_the_child_environment_holds_only_the_os_basics_and_the_marker(stubbed: None) -> None:
    gw = gw_mod.ReplBackendGatewayProcess()
    env = _FakePopen.calls[0]["env"]
    assert set(env) <= set(isabelle_env.OS_BASICS) | {gw_mod.GATEWAY_MARK_KEY}
    assert env[gw_mod.GATEWAY_MARK_KEY] == gw.marker
    assert env.get("PATH") == os.environ.get("PATH")
    for secret in ("admin-secret-xyz", "sk-test-secret", _message(_FakePopen.calls[0])["token"]):
        assert secret not in env.values()


def test_token_is_in_neither_argv_nor_the_server_environment(stubbed: None) -> None:
    gw_mod.ReplBackendGatewayProcess()
    call = _FakePopen.calls[0]
    token = _message(call)["token"]
    assert all(token not in str(a) for a in call["args"])
    assert token not in os.environ.values()


def test_two_starts_give_two_tokens(stubbed: None) -> None:
    gw_mod.ReplBackendGatewayProcess()
    gw_mod.ReplBackendGatewayProcess()
    first, second = (_message(c)["token"] for c in _FakePopen.calls)
    assert first != second


def test_the_withheld_names_are_logged_without_values(stubbed: None,
                                                      caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    gw_mod.ReplBackendGatewayProcess()
    text = caplog.text
    assert "withheld from them" in text and "OPENAI_API_KEY" in text
    assert "sk-test-secret" not in text and "admin-secret-xyz" not in text


def test_the_scala_side_reads_the_message_from_stdin() -> None:
    scala = gw_mod.repl_gateway_path.read_text(encoding="utf-8")
    assert "scala.io.StdIn.readLine()" in scala
    assert "Repl_Settings.read(" in scala and ".authToken(token)" in scala
