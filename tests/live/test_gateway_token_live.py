"""REPL-28 (decision D16), live: the gateway accepts only connections with its per-start
token, and the token shows in no process's argv."""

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


def test_the_jvm_refuses_to_start_without_a_token() -> None:
    from server.repl.src.python.repl_backend_gateway import (  # pylint: disable=import-outside-toplevel
        GATEWAY_TOKEN_ENV, isabelle_executable, repl_gateway_path)

    env = {k: v for k, v in os.environ.items() if k != GATEWAY_TOKEN_ENV}
    proc = subprocess.run([str(isabelle_executable), "scala", str(repl_gateway_path)], env=env,
                          capture_output=True, text=True, timeout=300, check=False)
    assert proc.returncode != 0
    assert proc.stdout.strip() == ""  # no port line
    assert "refusing to start an unauthenticated gateway" in proc.stderr


def test_the_server_works_through_its_own_connection(api: Api) -> None:
    with api.session(label="live-token") as s:
        s.enter("Live_Token")
        assert s.command('lemma "True" by simp').get("success") is True
