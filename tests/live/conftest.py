"""Opt-in live test layer (tracker TEST-2, decision D13).

Run inside the container, against its running server:

    docker exec isabelle-pool-server bash -lc 'cd /app && ISABELLE_LIVE_TESTS=1 python -m pytest tests/live -q'

Gate: ``ISABELLE_LIVE_TESTS=1`` and Linux (the variable ``tests/test_import_coverage_live.py``
uses). Without both, the tests are collected and skipped, so the normal suite only gains
skips.

**Cost and hosts.** The layer shares the main server's cgroup (``mem_limit`` in
``docker-compose.yml``): a second server or an own gateway starts its own JVM and provers
inside the same limit. Run it while the main server is otherwise idle, only in a local
container, never on a production container or on the shared Ubuntu server while it serves
users.

Seeds for pending fixes are marked ``xfail(strict=True, reason="<ID> ...")``: the commit
that fixes the item removes the mark, and the passing case is the regression test that
earns ``verified`` (docs/ISSUES.md rules). Timing-dependent output is recorded, never
asserted.

Fixtures:
- ``api``: a small synchronous client for the main server (``ISABELLE_LIVE_URL``, default
  ``http://localhost:8000``).
- ``poly_guard`` (autouse): records the poly pids before each test; afterwards it waits up to
  30 s for new ones to exit, then kills and logs the rest. Provers leave the gateway's
  process group (REPL-21), so nothing else would reap them.
- ``second_server``: a factory that starts ``python -m server.app.main`` on port 8001 with its
  own log directory, ``ISABELLE_POOL_SIZE=1``, ``ISABELLE_INITIAL_SESSIONS=0`` and per-test
  environment overrides; it is stopped after the test. With ``ISABELLE_SERVER_UDS`` among the
  overrides its client talks over that socket.
- ``own_gateway``: a factory for a ``ReplBackendGatewayProcess`` started with environment
  overrides (small budgets), never the main server's; terminated after the test.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator, List, Set

import pytest

from .support import (GUARD_LOG, HERE, LIVE, MAIN_URL, REPO, SECOND_PORT, Api, poly_pids,
                      wait_for_new_polys_to_exit)


def pytest_collection_modifyitems(config: pytest.Config, items: List[pytest.Item]) -> None:
    """Skip every test under tests/live unless the gate is open."""
    if LIVE:
        return
    skip = pytest.mark.skip(reason="live layer: set ISABELLE_LIVE_TESTS=1 on Linux (the container)")
    for item in items:
        if HERE in Path(str(item.fspath)).resolve().parents:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def poly_guard(request: pytest.FixtureRequest) -> Iterator[Set[int]]:
    before = poly_pids()
    yield before
    left = wait_for_new_polys_to_exit(before, 30.0)
    if not left:
        return
    for pid in sorted(left):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "test": request.node.nodeid,
             "killed_poly_pids": sorted(left)}
    with GUARD_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    request.node.user_properties.append(("poly_guard_killed", sorted(left)))
    print(f"\npoly_guard: killed leftover poly processes {sorted(left)} ({GUARD_LOG})")


@pytest.fixture
def api() -> Iterator[Api]:
    client = Api(MAIN_URL)
    if not client.ready():
        client.close()
        pytest.skip(f"main server not ready at {MAIN_URL}")
    yield client
    client.close()


# ---------------------------------------------------------------- second server


@pytest.fixture
def second_server(tmp_path: Path) -> Iterator[Callable[..., Api]]:
    """Factory: ``second_server(VAR="value", ...)`` starts a second server on port 8001."""
    procs: List[subprocess.Popen] = []
    clients: List[Api] = []

    def start(**overrides: Any) -> Api:
        assert not procs, "one second server per test"
        log_dir = tmp_path / "second_server_logs"
        log_dir.mkdir()
        env = {**os.environ,
               "ISABELLE_SERVER_HOST": "127.0.0.1",
               "ISABELLE_SERVER_PORT": str(SECOND_PORT),
               "ISABELLE_SERVER_LOG_DIR": str(log_dir),
               "ISABELLE_POOL_SIZE": "1",
               "ISABELLE_INITIAL_SESSIONS": "0",
               **{k: str(v) for k, v in overrides.items()}}
        out = (log_dir / "stdout.log").open("w", encoding="utf-8")
        proc = subprocess.Popen([sys.executable, "-m", "server.app.main"], cwd=str(REPO),
                                env=env, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
        procs.append(proc)
        sock = env.get("ISABELLE_SERVER_UDS")  # SRV-32: served on that socket, no TCP port
        client = Api("http://ips" if sock else f"http://127.0.0.1:{SECOND_PORT}", uds=sock or None)
        clients.append(client)
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"second server exited early ({proc.returncode}); see {log_dir}")
            if client.ready():
                return client
            time.sleep(2.0)
        raise RuntimeError(f"second server not ready after 300 s; see {log_dir}")

    yield start
    for client in clients:
        client.close()
    for proc in procs:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)  # graceful: the lifespan stops the gateway
            try:
                proc.wait(timeout=150)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=30)


# ---------------------------------------------------------------- own gateway


@pytest.fixture
def own_gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    """Factory: ``own_gateway(VAR="value", ...)`` starts a gateway JVM with that environment."""
    started: List[Any] = []

    def start(**env: Any) -> Any:
        for key, value in env.items():
            monkeypatch.setenv(key, str(value))
        # pylint: disable=import-outside-toplevel
        from server.repl.src.python.repl_backend_gateway import ReplBackendGatewayProcess

        gw = ReplBackendGatewayProcess()
        started.append(gw)
        return gw

    yield start
    for gw in started:
        try:
            gw.terminate()
        except Exception:  # pylint: disable=broad-exception-caught
            pass
