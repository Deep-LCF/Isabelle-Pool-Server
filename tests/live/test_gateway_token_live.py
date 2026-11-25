"""REPL-28 (decision D16), live: the gateway accepts only connections with its per-start
token, and the token shows in no process's argv. Since REPL-34 the token arrives on stdin."""

from __future__ import annotations

import os
import subprocess
from typing import Any, Callable

import pytest
from py4j.java_gateway import GatewayParameters, JavaGateway

from .support import Api


def _alive(port: int, token: Any) -> Any:
    client = JavaGateway(gateway_parameters=GatewayParameters(port=port, auth_token=token,
                                                              read_timeout=20))
    try:
        return client.jvm.repl.ReplBackendGateway.alive()
    finally:
        client.close()


def test_only_the_token_opens_the_gateway(own_gateway: Callable[..., Any]) -> None:
    gw = own_gateway()
    port = gw.gateway.gateway_parameters.port
    token = gw.gateway.gateway_parameters.auth_token
    assert token
    assert gw.gateway.jvm.repl.ReplBackendGateway.alive() is True  # the owner's connection
    with pytest.raises(Exception) as no_token:
        _alive(port, None)
    with pytest.raises(Exception) as wrong:
        _alive(port, "not-the-token")
    print(f"\nno token -> {type(no_token.value).__name__}; wrong token -> {type(wrong.value).__name__}")
    args = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True,
                          check=True).stdout
    assert token not in args
    assert gw.gateway.jvm.repl.ReplBackendGateway.alive() is True  # still serves its owner


def _start_bare(stdin_text: str) -> "subprocess.CompletedProcess[str]":
    from server.app.core.isabelle_env import child_env  # pylint: disable=import-outside-toplevel
    from server.repl.src.python.repl_backend_gateway import (  # pylint: disable=import-outside-toplevel
        isabelle_executable, repl_gateway_path)

    return subprocess.run([str(isabelle_executable), "scala", str(repl_gateway_path)],
                          env=child_env(), input=stdin_text, capture_output=True, text=True,
                          timeout=300, check=False)


@pytest.mark.parametrize("stdin_text", ["", "not json\n", '{"settings": {}}\n'],
                         ids=["no message", "malformed", "no token"])
def test_the_jvm_refuses_to_start_without_a_token(stdin_text: str) -> None:
    """REPL-34: the token arrives on stdin; with none, or a bad message, the JVM refuses."""
    proc = _start_bare(stdin_text)
    assert proc.returncode != 0
    assert proc.stdout.strip() == ""  # no port line
    assert "refusing to start an unauthenticated gateway" in proc.stderr


def test_the_server_works_through_its_own_connection(api: Api) -> None:
    with api.session(label="live-token") as s:
        s.enter("Live_Token")
        assert s.command('lemma t: "True" by simp').get("success") is True  # named: both modes
