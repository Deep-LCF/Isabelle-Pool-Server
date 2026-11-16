"""SRV-32 (round 3, U15, socket commit; owner O7 (b)), live: a second server on a Unix socket
whose directory admits only its group. It serves the client and both MCPs over the socket,
holds no TCP port, refuses another account at the directory, admits a member of the group,
replaces a stale socket and refuses to start on a live one or a directory it cannot trust.

The stale socket is planted (bound, never listening), which is what a SIGKILL or OOM kill
leaves; killing a real server would orphan its gateway JVM."""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator, Set

import pytest

from .support import REPO, SECOND_PORT, Api

USERS = "users"  # gid 100 in the image
USERS_GID = 100
NOBODY = 65534

CONNECT = """
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
try:
    s.connect(sys.argv[1])
    print("connected")
except OSError as exc:
    print(type(exc).__name__)
"""


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    d = Path(tempfile.mkdtemp(prefix="ips-uds-", dir="/tmp"))
    os.chmod(d, 0o750)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _connect_as(path: Path, groups: list) -> str:
    out = subprocess.run([sys.executable, "-I", "-c", CONNECT, str(path)], user=NOBODY,
                         group=NOBODY, extra_groups=groups, cwd="/", capture_output=True,
                         text=True, timeout=30, check=False)
    return out.stdout.strip() or out.stderr.strip()[-300:]


def _server_pid(path: Path) -> int:
    want = f"ISABELLE_SERVER_UDS={path}".encode()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
            env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"server.app.main" in cmd and want in env:
            return int(pid)
    raise AssertionError(f"no server process for {path}")


def _tcp_listen_ports(pid: int) -> Set[int]:
    inodes = set()
    for fd in os.listdir(f"/proc/{pid}/fd"):
        try:
            link = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue
        if link.startswith("socket:["):
            inodes.add(link[len("socket:["):-1])
    ports = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for row in Path(table).read_text().splitlines()[1:]:
            f = row.split()
            if f[3] == "0A" and f[9] in inodes:  # LISTEN
                ports.add(int(f[1].rsplit(":", 1)[1], 16))
    return ports


def _start_refused(path: Path, **env: str) -> str:
    """A start that must refuse before uvicorn and the gateway: its exit and output."""
    proc = subprocess.run([sys.executable, "-m", "server.app.main"], cwd=str(REPO),
                          env={**os.environ, "ISABELLE_SERVER_UDS": str(path),
                               "ISABELLE_SERVER_PORT": str(SECOND_PORT + 1),
                               "ISABELLE_SERVER_LOG_DIR": "/tmp/ips-uds-refused-logs",
                               **env},
                          capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode != 0, proc.stdout[-1000:] + proc.stderr[-1000:]
    return proc.stdout + proc.stderr


def test_the_api_on_a_unix_socket(second_server: Callable[..., Api], sock_dir: Path,
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    path = sock_dir / "ips.sock"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))  # what a killed server leaves
    stale.close()

    api = second_server(ISABELLE_SERVER_UDS=str(path), ISABELLE_SERVER_UDS_GROUP=USERS)
    r = api.http.get("/")
    assert r.status_code == 200 and r.json()["gateway_alive"] is True, r.text[:300]

    # the directory took the group; the socket is 0660 in it
    assert os.lstat(sock_dir).st_gid == USERS_GID
    st = os.lstat(path)
    assert stat.S_ISSOCK(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o660
    assert st.st_gid == USERS_GID

    # no TCP port: none held by the server process, and its configured port refuses
    assert _tcp_listen_ports(_server_pid(path)) == set()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", SECOND_PORT), timeout=3).close()

    # another account is refused at the directory; a member of the group is admitted
    assert _connect_as(path, []) == "PermissionError"
    assert _connect_as(path, [USERS_GID]) == "connected"

    # the client, over the socket: a session and a step
    from client.async_client import PoolAsyncClient  # pylint: disable=import-outside-toplevel

    async def client_round() -> Any:
        async with PoolAsyncClient("http://ips", timeout=600, uds=str(path)) as c:
            created = await c.create_session(theories=["Main"], field="HOL", label="uds-live")
            sid, lease = created["session_id"], created.get("lease_id")
            try:
                await c.enter_theory(sid, "Uds_Live", imports=["Main"], lease_id=lease)
                return await c.execute_command(sid, 'lemma uds_t: "True" by simp', lease_id=lease)
            finally:
                await c.close_session(sid, lease_id=lease)

    step = asyncio.run(client_round())
    assert step.get("success") is True, str(step)[:500]

    # both MCPs, from their setting
    # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp.config import Config as LspConfig
    from mcp_servers.lsp.pool import LspPool
    from mcp_servers.stepwise.config import Config as StepConfig
    from mcp_servers.stepwise.pool import SessionPool

    for config, pool_cls in ((LspConfig, LspPool), (StepConfig, SessionPool)):
        monkeypatch.setattr(config, "SERVER_UDS", str(path))
        monkeypatch.setattr(config, "GYM_URL", "http://ips")

        async def health(pool_cls: Any = pool_cls) -> Any:
            client = await pool_cls().client()
            try:
                return await client.health()
            finally:
                await client.close()

        assert asyncio.run(health())["gateway_alive"] is True, pool_cls.__name__

    # a second start on the live socket refuses and leaves it serving
    inode = os.lstat(path).st_ino
    out = _start_refused(path)
    assert "already answers" in out, out[-1000:]
    assert os.lstat(path).st_ino == inode
    assert api.http.get("/healthz").status_code == 200


@pytest.mark.parametrize("case", ["group_writable", "open_to_others", "another_owner", "symlink"])
def test_a_start_on_an_untrusted_directory_refuses(sock_dir: Path, case: str) -> None:
    target = sock_dir
    if case == "group_writable":
        os.chmod(sock_dir, 0o770)
    elif case == "open_to_others":
        os.chmod(sock_dir, 0o755)
    elif case == "another_owner":
        os.chown(sock_dir, NOBODY, NOBODY)
    else:
        real = sock_dir / "real"
        real.mkdir(mode=0o700)
        (sock_dir / "link").symlink_to(real)
        target = sock_dir / "link"
    out = _start_refused(target / "ips.sock")
    assert "not started" in out, out[-1000:]
    assert not (target / "ips.sock").exists()
