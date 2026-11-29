"""Opt-in live test layer (tracker TEST-2, decision D13).

Run inside the container, against its running server:

    docker exec isabelle-pool-server bash -lc 'cd /app && ISABELLE_LIVE_TESTS=1 python -m pytest tests/live -q'

Gate: ``ISABELLE_LIVE_TESTS=1`` and Linux (the variable ``tests/test_import_coverage_live.py``
uses). Without both, the tests are collected and skipped, so the normal suite only gains
skips.

**Light by default (owner, 2026-11-19).** A default run uses the main server alone: no
second server, no own gateway, no ``isabelle build``, and it finishes in about 10 minutes.
The permissive pass is the gate; the strict pass runs on the owner's request (the
step-by-step strict mode is frozen, owner 2026-11-19): strict-mode tests use the main server
when it is strict (restart it with ``ISABELLE_ALLOW_ML_COMMANDS=false``) and are skipped
otherwise; tests marked
``permissive`` are skipped while it is strict. Tests that need a second server, an own
gateway or a build are ``heavy``: skipped unless ``ISABELLE_LIVE_HEAVY=1``. A heavy run is an
experiment, not a test: run one only on the owner's request, never on the owner's Mac. The
layer shares the main server's cgroup; run it while the main server is otherwise idle, only
in a local container, never on a production container or on the shared Ubuntu server (its
``poly_guard`` kills every new ``poly`` process on the machine).

Seeds for pending fixes are marked ``xfail(strict=True, reason="<ID> ...")``: the commit
that fixes the item removes the mark, and the passing case is the regression test that
earns ``verified`` (docs/ISSUES.md rules). Timing-dependent output is recorded, never
asserted.

Fixtures:
- ``api``: a small synchronous client for the main server (``ISABELLE_LIVE_URL``, default
  ``http://localhost:8000``).
- ``poly_guard`` (autouse): records the poly pids before each test; afterwards it waits up to
  30 s for new ones to exit, then kills and logs the rest, and fails the test that left them
  (audit F10). Provers leave the gateway's process group (REPL-21), so nothing else would reap
  them. A ``shared_session`` module (one session for all its tests, whose loads replace its
  prover) is guarded once, at its end. ``LiveSession`` asserts its own close (a 409 is waited
  out up to ``CLOSE_RETRY_S``), so a session the server cannot close fails its test.
- Each test runs in the mode it targets: in the strict pass, only tests that use
  ``strict_api`` (and ``both_modes`` ones); mode-neutral tests run in the permissive pass.
- ``second_server``: a factory that starts ``python -m server.app.main`` on port 8001 with its
  own log directory, ``ISABELLE_POOL_SIZE=1``, ``ISABELLE_INITIAL_SESSIONS=0`` and per-test
  environment overrides; it is stopped after the test. With ``ISABELLE_SERVER_UDS`` among the
  overrides its client talks over that socket.
- ``strict_api`` (module scope): a server in the strict mode (``ISABELLE_ALLOW_ML_COMMANDS=false``).
  It is the main server when that one reports ``ml_mode: strict``; otherwise the test is
  skipped, or, with ``ISABELLE_LIVE_HEAVY=1``, a server is started on port 8002 for the
  module. A strict-only module overrides ``api`` with it.
- ``own_gateway``: a factory for a ``ReplBackendGatewayProcess`` started with environment
  overrides (small budgets), never the main server's; terminated after the test.
"""  # noqa: E501  (the docker exec line above is a command to copy whole)

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Set

import pytest

from .support import (
    GUARD_LOG,
    HERE,
    LIVE,
    LIVE_HEAVY,
    MAIN_URL,
    REPO,
    SECOND_PORT,
    Api,
    main_mode,
    poly_pids,
    wait_for_new_polys_to_exit,
)

HEAVY_FIXTURES = {"second_server", "own_gateway"}  # each starts its own JVM
HEAVY_WHY = (
    "heavy (a second server, an own gateway or an isabelle build): an experiment, "
    "run only with ISABELLE_LIVE_HEAVY=1 on the owner's request"
)
STRICT_WHY = (
    "needs a strict server: restart the main server with "
    "ISABELLE_ALLOW_ML_COMMANDS=false (or ISABELLE_LIVE_HEAVY=1 starts one on 8002)"
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", f"heavy: {HEAVY_WHY}")
    config.addinivalue_line(
        "markers", "permissive: assumes a permissive main server; skipped while it is strict"
    )
    config.addinivalue_line("markers", "both_modes: mode-neutral, but run in the strict pass too")
    config.addinivalue_line(
        "markers",
        "shared_session: the module shares one session; its "
        "provers are guarded once, at the module's end",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: List[pytest.Item]) -> None:
    """Skip every test under tests/live unless the gate is open; then the heavy ones unless
    ISABELLE_LIVE_HEAVY=1, and the permissive ones while the main server is strict."""
    live = [i for i in items if HERE in Path(str(i.fspath)).resolve().parents]
    if not LIVE:
        skip = pytest.mark.skip(
            reason="live layer: set ISABELLE_LIVE_TESTS=1 on Linux (the container)"
        )
        for item in live:
            item.add_marker(skip)
        return
    strict = main_mode() == "strict"
    for item in live:
        if not LIVE_HEAVY and (
            item.get_closest_marker("heavy")
            or HEAVY_FIXTURES & set(getattr(item, "fixturenames", ()))
        ):
            item.add_marker(pytest.mark.skip(reason=HEAVY_WHY))
        elif strict and item.get_closest_marker("permissive"):
            item.add_marker(
                pytest.mark.skip(reason="assumes a permissive main server; it is strict")
            )
        elif (
            strict
            and "strict_api" not in getattr(item, "fixturenames", ())
            and not item.get_closest_marker("both_modes")
        ):
            # each test runs in the mode it targets: a mode-neutral one in the permissive pass
            item.add_marker(pytest.mark.skip(reason="mode-neutral: runs in the permissive pass"))


def _shared(module: Any) -> bool:
    marks = getattr(module, "pytestmark", [])
    return any(m.name == "shared_session" for m in (marks if isinstance(marks, list) else [marks]))


@pytest.fixture(autouse=True, scope="module")
def module_poly_guard(request: pytest.FixtureRequest) -> Iterator[None]:
    """A ``shared_session`` module's guard: once, after its shared session is closed (each
    document load replaces the session's prover, which the per-test guard would kill)."""
    if not _shared(request.module):
        yield
        return
    before = poly_pids()
    yield
    _kill_left(request, wait_for_new_polys_to_exit(before, 30.0))


@pytest.fixture(autouse=True)
def poly_guard(request: pytest.FixtureRequest) -> Iterator[Set[int]]:
    before = poly_pids()
    yield before
    if _shared(request.module):
        return  # guarded at the module's end
    _kill_left(request, wait_for_new_polys_to_exit(before, 30.0))


def _kill_left(request: pytest.FixtureRequest, left: Set[int]) -> None:
    if not left:
        return
    for pid in sorted(left):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    entry = {
        "t": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "test": request.node.nodeid,
        "killed_poly_pids": sorted(left),
    }
    with GUARD_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    if hasattr(request.node, "user_properties"):
        request.node.user_properties.append(("poly_guard_killed", sorted(left)))
    # the kill protects the later tests; the test that left the provers fails (audit F10: a
    # session the server could not close used to pass this way)
    pytest.fail(
        f"poly_guard: {request.node.nodeid} left poly processes {sorted(left)} running "
        f"(killed; {GUARD_LOG}): a session it used was not closed",
        pytrace=False,
    )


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
        env = {"ISABELLE_POOL_SIZE": "1", **{k: str(v) for k, v in overrides.items()}}
        sock = env.get("ISABELLE_SERVER_UDS")  # SRV-32: served on that socket, no TCP port
        client = Api("http://ips" if sock else f"http://127.0.0.1:{SECOND_PORT}", uds=sock or None)
        clients.append(client)
        _start_server(SECOND_PORT, log_dir, env, client, procs)
        return client

    yield start
    for client in clients:
        client.close()
    _stop_servers(procs)


def _start_server(
    port: int, log_dir: Path, overrides: Dict[str, str], client: Api, procs: List[subprocess.Popen]
) -> None:
    """Start ``python -m server.app.main`` on ``port`` and wait until ``client`` sees it ready."""
    env = {
        **os.environ,
        "ISABELLE_SERVER_HOST": "127.0.0.1",
        "ISABELLE_SERVER_PORT": str(port),
        "ISABELLE_SERVER_LOG_DIR": str(log_dir),
        "ISABELLE_INITIAL_SESSIONS": "0",
        **overrides,
    }
    out = (log_dir / "stdout.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "server.app.main"],
        cwd=str(REPO),
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    procs.append(proc)
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server on {port} exited early ({proc.returncode}); see {log_dir}")
        if client.ready():
            return
        time.sleep(2.0)
    raise RuntimeError(f"server on {port} not ready after 300 s; see {log_dir}")


def _stop_servers(procs: List[subprocess.Popen]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)  # graceful: the lifespan stops the gateway
            try:
                proc.wait(timeout=150)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=30)


# ---------------------------------------------------------------- strict server

STRICT_PORT = SECOND_PORT + 1


@pytest.fixture(scope="module")
def strict_api(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Api]:
    """A server in the strict mode: the main one if it is strict; else skipped, or with
    ISABELLE_LIVE_HEAVY=1 one started on port 8002."""
    if main_mode() == "strict":
        main = Api(MAIN_URL)
        yield main
        main.close()
        return
    if not LIVE_HEAVY:
        pytest.skip(STRICT_WHY)
    procs: List[subprocess.Popen] = []
    client = Api(f"http://127.0.0.1:{STRICT_PORT}")
    try:
        _start_server(
            STRICT_PORT,
            tmp_path_factory.mktemp("strict_server_logs"),
            {"ISABELLE_ALLOW_ML_COMMANDS": "false", "ISABELLE_POOL_SIZE": "2"},
            client,
            procs,
        )
        assert client.http.get("/").json().get("ml_mode") == "strict"
        yield client
    finally:
        client.close()
        _stop_servers(procs)


# ---------------------------------------------------------------- own gateway


@pytest.fixture
def own_gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    """Factory: ``own_gateway(VAR="value", ...)`` starts a gateway JVM with that environment."""
    started: List[Any] = []

    def start(**env: Any) -> Any:
        for key, value in env.items():
            monkeypatch.setenv(key, str(value))
        # pylint: disable=import-outside-toplevel
        from server.app.gateway.repl_backend_gateway import ReplBackendGatewayProcess

        gw = ReplBackendGatewayProcess()
        started.append(gw)
        return gw

    yield start
    for gw in started:
        try:
            gw.terminate()
        except Exception:  # pylint: disable=broad-exception-caught
            pass
