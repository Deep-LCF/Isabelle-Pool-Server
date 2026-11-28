"""SRV-32 (round 3, U15, socket commit; owner O7 (b)): the API on a Unix socket whose directory
admits only its group. No Isabelle: the socket checks run on real sockets in a temporary
directory, the serving loop is faked."""

from __future__ import annotations

import asyncio
import http.server
import os
import shutil
import socket
import socketserver
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from server.app.core import uds


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    """A 0700 directory short enough for sun_path (pytest's tmp_path can exceed it on macOS)."""
    d = Path(tempfile.mkdtemp(prefix="ips-", dir="/tmp"))
    os.chmod(d, 0o700)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _listening(path: Path) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(path))
    s.listen(4)
    return s


# ---------------------------------------------------------------- the directory


@pytest.mark.parametrize("mode", [0o700, 0o750, 0o710])
def test_a_private_or_group_readable_directory_is_accepted(sock_dir: Path, mode: int) -> None:
    os.chmod(sock_dir, mode)
    sock, _ = uds.bind(str(sock_dir / "ips.sock"))
    try:
        assert stat.S_IMODE(os.lstat(sock_dir / "ips.sock").st_mode) == uds.SOCKET_MODE
    finally:
        sock.close()


@pytest.mark.parametrize("mode", [0o770, 0o705, 0o701, 0o755, 0o777, 0o720])
def test_group_write_or_any_access_for_others_is_refused(sock_dir: Path, mode: int) -> None:
    os.chmod(sock_dir, mode)
    with pytest.raises(uds.UdsError, match="mode"):
        uds.bind(str(sock_dir / "ips.sock"))
    assert not (sock_dir / "ips.sock").exists()


def test_a_symlinked_directory_is_refused(sock_dir: Path) -> None:
    real = sock_dir / "real"
    real.mkdir(mode=0o700)
    (sock_dir / "link").symlink_to(real)
    with pytest.raises(uds.UdsError, match="symlink"):
        uds.bind(str(sock_dir / "link" / "ips.sock"))


def test_a_directory_of_another_account_is_refused(sock_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uds.os, "geteuid", lambda: os.lstat(sock_dir).st_uid + 1)
    with pytest.raises(uds.UdsError, match="belongs to uid"):
        uds.bind(str(sock_dir / "ips.sock"))


def test_a_missing_directory_and_a_relative_path_are_refused(sock_dir: Path) -> None:
    with pytest.raises(uds.UdsError, match="does not exist"):
        uds.bind(str(sock_dir / "nowhere" / "ips.sock"))
    with pytest.raises(uds.UdsError, match="absolute"):
        uds.bind("ips.sock")


def test_a_path_longer_than_sun_path_is_refused(sock_dir: Path) -> None:
    name = "s" * (uds.MAX_PATH_BYTES - len(str(sock_dir)))  # one byte over with the slash
    with pytest.raises(uds.UdsError, match="sun_path"):
        uds.bind(str(sock_dir / name))
    ok = "s" * (uds.MAX_PATH_BYTES - len(str(sock_dir)) - 1)
    sock, _ = uds.bind(str(sock_dir / ok))
    sock.close()


def test_an_unknown_group_is_refused(sock_dir: Path) -> None:
    with pytest.raises(uds.UdsError, match="no group named"):
        uds.bind(str(sock_dir / "ips.sock"), group="ips-no-such-group-xyz")


# ---------------------------------------------------------------- stale and live sockets


def test_a_stale_socket_is_replaced(sock_dir: Path) -> None:
    path = sock_dir / "ips.sock"
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(path))  # bound, never listening: what a killed server leaves
    dead.close()
    assert path.exists()
    sock, ident = uds.bind(str(path))
    try:
        assert uds._ident(os.lstat(path)) == ident  # pylint: disable=protected-access
    finally:
        sock.close()


def test_a_live_socket_is_refused_and_left_intact(sock_dir: Path) -> None:
    path = sock_dir / "ips.sock"
    live = _listening(path)
    before = os.lstat(path).st_ino
    try:
        with pytest.raises(uds.UdsError, match="already answers"):
            uds.bind(str(path))
        assert os.lstat(path).st_ino == before
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.connect(str(path))  # still served
        probe.close()
    finally:
        live.close()


def test_a_file_that_is_not_a_socket_is_refused(sock_dir: Path) -> None:
    (sock_dir / "ips.sock").write_text("x")
    with pytest.raises(uds.UdsError, match="not a socket"):
        uds.bind(str(sock_dir / "ips.sock"))
    assert (sock_dir / "ips.sock").read_text() == "x"


def test_shutdown_removes_only_the_socket_this_start_bound(sock_dir: Path) -> None:
    path = sock_dir / "ips.sock"
    sock, ident = uds.bind(str(path))
    sock.close()
    os.unlink(path)
    other = _listening(path)  # another server's socket at the same path
    try:
        uds.remove_if_ours(str(path), ident)
        assert path.exists()
    finally:
        other.close()
    sock, ident = uds.bind(str(path))
    sock.close()
    uds.remove_if_ours(str(path), ident)
    assert not path.exists()


# ---------------------------------------------------------------- serving


class _FakeServer:
    runs: List[Any] = []

    def __init__(self, config: Any) -> None:
        self.config = config

    def run(self, sockets: Any = None) -> None:
        _FakeServer.runs.append((self.config, sockets))


def test_serve_passes_only_the_unix_socket_and_removes_it_after(sock_dir: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn  # pylint: disable=import-outside-toplevel

    _FakeServer.runs = []
    monkeypatch.setattr(uvicorn, "Server", _FakeServer)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("uvicorn.run binds TCP"))
    path = sock_dir / "ips.sock"
    uds.serve(object(), str(path), "", "info")
    (config, sockets), = _FakeServer.runs
    assert [s.family for s in sockets] == [socket.AF_UNIX]
    assert config.uds == str(path)
    assert not path.exists()


def test_the_entry_point_serves_the_socket_when_it_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn  # pylint: disable=import-outside-toplevel

    from server.app import main  # pylint: disable=import-outside-toplevel

    seen: List[Any] = []
    monkeypatch.setattr(main.Server, "UDS", "/run/ips/ips.sock")
    monkeypatch.setattr(main.Server, "UDS_GROUP", "ipsusers")
    monkeypatch.setattr(uds, "serve", lambda app, path, group, level: seen.append((path, group)))
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("TCP while a socket is set"))
    main.run()
    assert seen == [("/run/ips/ips.sock", "ipsusers")]

    def refuse(*a: Any) -> None:
        raise uds.UdsError("the socket directory /run/ips has mode 0770")

    monkeypatch.setattr(uds, "serve", refuse)
    with pytest.raises(SystemExit, match="0770"):
        main.run()


# ---------------------------------------------------------------- clients


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802  (http.server's name)
        body = b'{"service": "over the socket"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.fixture
def socket_http(sock_dir: Path) -> Iterator[str]:
    path = str(sock_dir / "ips.sock")
    server = _UnixHTTPServer(path, _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield path
    finally:
        server.shutdown()
        server.server_close()


def test_the_client_talks_over_the_socket(socket_http: str) -> None:
    from client.async_client import PoolAsyncClient  # pylint: disable=import-outside-toplevel

    async def go() -> Any:
        async with PoolAsyncClient("http://ips", uds=socket_http) as c:
            return await c.health()

    assert asyncio.run(go()) == {"service": "over the socket"}


@pytest.mark.parametrize("pkg", ["lsp", "stepwise"])
def test_both_mcps_build_a_socket_client_from_their_setting(socket_http: str, pkg: str,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    # pylint: disable=import-outside-toplevel
    if pkg == "lsp":
        from mcp_servers.lsp.config import Config
        from mcp_servers.lsp.pool import LspPool as Pool
    else:
        from mcp_servers.stepwise.config import Config  # type: ignore[assignment]
        from mcp_servers.stepwise.pool import SessionPool as Pool  # type: ignore[assignment]
    monkeypatch.setattr(Config, "SERVER_UDS", socket_http)
    monkeypatch.setattr(Config, "GYM_URL", "http://ips")

    async def go() -> Any:
        client = await Pool().client()
        try:
            return await client.health()
        finally:
            await client.close()

    assert asyncio.run(go()) == {"service": "over the socket"}


@pytest.mark.parametrize("prefix", ["ISABELLE_MCP_LSP_", "ISABELLE_MCP_"])
def test_the_mcp_setting_is_read_from_the_environment(prefix: str) -> None:
    import subprocess  # pylint: disable=import-outside-toplevel
    import sys  # pylint: disable=import-outside-toplevel

    mod = "mcp_servers.lsp.config" if prefix.endswith("LSP_") else "mcp_servers.stepwise.config"
    out = subprocess.run([sys.executable, "-c", f"from {mod} import Config; print(Config.SERVER_UDS)"],
                         env={**os.environ, prefix + "SERVER_UDS": "/run/ips/ips.sock",
                              "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
                         capture_output=True, text=True, timeout=60, check=True)
    assert out.stdout.strip() == "/run/ips/ips.sock"
