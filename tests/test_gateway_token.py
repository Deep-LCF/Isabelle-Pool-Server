"""REPL-28 (decision D16): the Py4J gateway gets a fresh auth token at every start, through
the child's environment only. No JVM: ``subprocess.Popen`` and ``JavaGateway`` are stubbed."""

from __future__ import annotations

import io
import os
from typing import Any, Dict, List

import pytest

import server.repl.src.python.repl_backend_gateway as gw_mod


class _FakePopen:
    calls: List[Dict[str, Any]] = []

    def __init__(self, args: Any, **kwargs: Any) -> None:
        _FakePopen.calls.append({"args": args, **kwargs})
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
    monkeypatch.delenv(gw_mod.GATEWAY_TOKEN_ENV, raising=False)


def test_token_reaches_the_child_env_and_the_gateway_parameters(stubbed: None) -> None:
    gw_mod.ReplBackendGatewayProcess()
    call = _FakePopen.calls[0]
    token = call["env"][gw_mod.GATEWAY_TOKEN_ENV]
    assert len(token) >= 32
    assert _FakeJavaGateway.params[0].auth_token == token


def test_token_is_in_neither_argv_nor_the_server_environment(stubbed: None) -> None:
    gw_mod.ReplBackendGatewayProcess()
    call = _FakePopen.calls[0]
    token = call["env"][gw_mod.GATEWAY_TOKEN_ENV]
    assert all(token not in str(a) for a in call["args"])
    assert gw_mod.GATEWAY_TOKEN_ENV not in os.environ
    assert token not in os.environ.values()
    # the child still inherits the rest of the environment (Isabelle settings, PATH, ...)
    assert call["env"].get("PATH") == os.environ.get("PATH")


def test_two_starts_give_two_tokens(stubbed: None) -> None:
    gw_mod.ReplBackendGatewayProcess()
    gw_mod.ReplBackendGatewayProcess()
    first, second = (c["env"][gw_mod.GATEWAY_TOKEN_ENV] for c in _FakePopen.calls)
    assert first != second


def test_the_scala_side_reads_the_same_variable() -> None:
    scala = gw_mod.repl_gateway_path.read_text(encoding="utf-8")
    assert f'val TOKEN_ENV = "{gw_mod.GATEWAY_TOKEN_ENV}"' in scala
    assert ".authToken(token)" in scala
