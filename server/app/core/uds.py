"""The API on a Unix socket whose directory admits only its group.

With ``ISABELLE_SERVER_UDS`` set, the server listens on that socket and on no TCP port, since
a TCP port on 127.0.0.1 admits every local account. Access is set by the socket's DIRECTORY:
clients need search permission on it and write permission on the socket. The directory must
be the server account's own, not a symlink, with no group write and no access for others
(mode 0750 with the users' group, or 0700 when one account is shared): group write would let
a member unlink the socket and bind a server of their own in its place, which would see other
users' proofs and could return false verdicts.

The server binds the socket itself instead of passing the path to uvicorn: uvicorn would set
the socket's mode to 0666, and its ``run`` removes the path in a ``finally`` even when its own
bind failed, which deletes a live server's socket (uvicorn 0.54, ``main.py:636-637``). A stale
socket (a SIGKILL or OOM kill leaves the file) is unlinked only when no server answers on it.
"""

from __future__ import annotations

import errno
import grp
import os
import socket
import stat
import sys
from pathlib import Path
from typing import Optional, Tuple

#: The longest socket path the kernel accepts (``sun_path`` less its NUL): 107 on Linux,
#: 103 on macOS and the BSDs.
MAX_PATH_BYTES = 107 if sys.platform.startswith("linux") else 103

#: The socket's own mode (the directory is the gate; this keeps others out regardless).
SOCKET_MODE = 0o660


class UdsError(RuntimeError):
    """The socket cannot be served safely; the message says why. The server does not start."""


def check_path_length(path: Path) -> None:
    n = len(os.fsencode(str(path)))
    if n > MAX_PATH_BYTES:
        raise UdsError(
            f"ISABELLE_SERVER_UDS is {n} bytes long; a socket path may have at "
            f"most {MAX_PATH_BYTES} (sun_path)"
        )


def _chgrp(path: Path, gid: int) -> None:
    try:
        os.chown(path, -1, gid, follow_symlinks=False)
    except OSError as exc:
        raise UdsError(
            f"cannot give {path} the group {gid} ({exc}); the server's account must "
            "be a member of it"
        ) from None


def check_directory(directory: Path, group: str = "") -> os.stat_result:
    """Refuse a directory that is a symlink, not the server account's, group-writable or open
    to others. ``group`` (``ISABELLE_SERVER_UDS_GROUP``) first sets the directory's group."""
    try:
        st = os.lstat(directory)
    except FileNotFoundError:
        raise UdsError(
            f"the socket directory {directory} does not exist (create it with mode "
            "0750 and the users' group, or 0700)"
        ) from None
    if stat.S_ISLNK(st.st_mode):
        raise UdsError(f"the socket directory {directory} is a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise UdsError(f"the socket directory {directory} is not a directory")
    if st.st_uid != os.geteuid():
        raise UdsError(
            f"the socket directory {directory} belongs to uid {st.st_uid}, not to "
            f"the server's uid {os.geteuid()}"
        )
    if group:
        try:
            gid = grp.getgrnam(group).gr_gid
        except KeyError:
            raise UdsError(f"ISABELLE_SERVER_UDS_GROUP: no group named {group!r}") from None
        if st.st_gid != gid:
            _chgrp(directory, gid)
            st = os.lstat(directory)
    if st.st_mode & 0o027:
        raise UdsError(
            f"the socket directory {directory} has mode {stat.S_IMODE(st.st_mode):04o}"
            "; it must give no write to its group and nothing to others (0750 or "
            "0700): a member who can write it could replace the socket"
        )
    return st


def clear_stale(path: Path, connect_timeout_s: float = 1.0) -> None:
    """Unlink a socket no server answers on; refuse a live one and anything not a socket."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(st.st_mode):
        raise UdsError(f"{path} exists and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(connect_timeout_s)
    try:
        probe.connect(str(path))
    except (ConnectionRefusedError, FileNotFoundError):
        os.unlink(path)  # stale: no process listens on it
        return
    except OSError as exc:
        raise UdsError(
            f"{path}: cannot tell whether a server runs on it ({exc}); not replacing it"
        ) from None
    finally:
        probe.close()
    raise UdsError(f"a server already answers on {path}; not starting a second one on it")


Ident = Tuple[int, int, int]


def _ident(st: os.stat_result) -> Ident:
    # The inode alone is not enough: tmpfs hands an unlinked socket's inode number to the
    # next one bound at the path (seen in the container). The change time, taken after this
    # start's own chgrp, tells two sockets at one path apart.
    return (st.st_dev, st.st_ino, st.st_ctime_ns)


def bind(path_str: str, group: str = "") -> Tuple[socket.socket, Ident]:
    """Check the directory, clear a stale socket and bind a listening one of mode 0660.
    Returns the socket and its file's identity, for ``remove_if_ours``."""
    path = Path(path_str)
    if not path.is_absolute():
        raise UdsError(f"ISABELLE_SERVER_UDS must be an absolute path, not {path_str!r}")
    check_path_length(path)
    dir_st = check_directory(path.parent, group)
    clear_stale(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o777 & ~SOCKET_MODE)  # created 0660: no window with a wider mode
    try:
        sock.bind(str(path))  # EADDRINUSE if another start bound it meanwhile: never replaced
    except OSError as exc:
        sock.close()
        if exc.errno == errno.EADDRINUSE:
            raise UdsError(f"{path} was bound by another process during this start") from None
        raise UdsError(f"cannot bind {path}: {exc}") from None
    finally:
        os.umask(old_umask)
    st = os.lstat(path)
    if st.st_gid != dir_st.st_gid:  # clients write the socket through the directory's group
        try:
            _chgrp(path, dir_st.st_gid)
        except UdsError:
            sock.close()
            os.unlink(path)
            raise
    sock.listen(2048)
    return sock, _ident(os.lstat(path))


def _answers(path_str: str) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    try:
        probe.connect(path_str)
        return True
    except OSError:
        return False
    finally:
        probe.close()


def remove_if_ours(path_str: str, ident: Optional[Ident]) -> None:
    """At shutdown (this start's socket closed), unlink the file only if it is still the one
    this start bound and no server answers on it; anything else is left for its owner (a
    stale file is cleared by the next start)."""
    if ident is None:
        return
    try:
        st = os.lstat(path_str)
    except FileNotFoundError:
        return
    if stat.S_ISSOCK(st.st_mode) and _ident(st) == ident and not _answers(path_str):
        os.unlink(path_str)


def serve(app: object, path_str: str, group: str, log_level: str) -> None:
    """Run ``app`` on the Unix socket only (no TCP port); unlink the socket at a clean exit."""
    import uvicorn  # pylint: disable=import-outside-toplevel

    sock, ident = bind(path_str, group)
    config = uvicorn.Config(
        app, uds=path_str, log_level=log_level, log_config=None, access_log=False
    )
    try:
        # A passed socket is served as it is: uvicorn neither binds, chmods nor removes it.
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        sock.close()
        remove_if_ours(path_str, ident)
