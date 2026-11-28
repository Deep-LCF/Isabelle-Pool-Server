"""The Linux /proc records the server reads itself (``server/app/core/procfs.py``), each on a
single file: the stat line (state, flags, start time in one read), the pending SIGKILL, the OOM
score, the meminfo fields and the server's own cgroup line. A file that is missing, unreadable
or malformed reads as nothing; no test here needs a process tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from server.app.core import procfs

START = 4711


def _stat(state: str = "S", flags: int = 0x400100, start: int = START, comm: str = "poly") -> str:
    """A /proc/<pid>/stat line: after the command name the state is field [0], the flags [6]
    and the start time [19] (52 fields in all, as the kernel writes them)."""
    rest = [state, "1", "42", "42", "0", "-1", str(flags)] + ["0"] * 12 + [str(start)] + ["0"] * 32
    return f"42 ({comm}) " + " ".join(rest) + "\n"


@pytest.fixture()
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base = tmp_path / "proc"
    (base / "42").mkdir(parents=True)
    monkeypatch.setattr(procfs, "PROC_ROOT", str(base))
    return base


def test_one_stat_read_gives_the_state_the_flags_and_the_start_time(root: Path) -> None:
    (root / "42" / "stat").write_text(_stat("R", 0x404104, comm="po ly) (x"))  # ')' in the name
    assert procfs.stat(42) == procfs.Stat("R", 0x404104, START)
    assert procfs.read_starttime(42) == START
    assert procfs.stat(43) is None and procfs.read_starttime(43) is None  # not listed


@pytest.mark.parametrize("line", ["", "42 (poly) S 1 42 42\n", "42 (poly) S x 42\n"])
def test_a_malformed_stat_line_reads_as_nothing(root: Path, line: str) -> None:
    (root / "42" / "stat").write_text(line)
    assert procfs.stat(42) is None and procfs.proc_matches(42, None) is False


def test_the_identity_is_the_pid_and_its_start_time(root: Path) -> None:
    (root / "42" / "stat").write_text(_stat())
    assert procfs.proc_matches(42, START) and procfs.proc_matches(42, None)
    assert not procfs.proc_matches(42, START + 1)  # the pid was reused: another process
    (root / "42" / "stat").write_text(_stat("Z"))
    assert procfs.proc_matches(42, START)  # a zombie is still listed


@pytest.mark.parametrize("sigpnd, shdpnd, pending", [
    (0, 0, False), (1 << 14, 0, False),  # SIGTERM is no kill
    (1 << 8, 0, True), (0, 1 << 8, True),  # SIGKILL queued for the thread or the process
])
def test_a_pending_sigkill_is_read_from_both_masks(root: Path, sigpnd: int, shdpnd: int,
                                                   pending: bool) -> None:
    (root / "42" / "status").write_text(
        f"Name:\tpoly\nSigPnd:\t{sigpnd:016x}\nShdPnd:\t{shdpnd:016x}\nSigBlk:\t0\n")
    assert procfs.kill_pending(42) is pending


@pytest.mark.parametrize("text", [None, "Name:\tpoly\nSigPnd:\t0000000000000000\n",
                                  "SigPnd:\tzz\nShdPnd:\t0\n"])
def test_masks_that_cannot_be_read_tell_nothing(root: Path, text: str) -> None:
    if text is not None:
        (root / "42" / "status").write_text(text)
    assert procfs.kill_pending(42) is None


def test_the_oom_score_is_read_and_written(root: Path) -> None:
    assert not procfs.oom_score_adj_supported()  # no /proc/self/oom_score_adj here
    (root / "self").mkdir()
    (root / "self" / "oom_score_adj").write_text("0\n")
    assert procfs.oom_score_adj_supported()
    assert procfs.read_oom_score_adj(42) is None and procfs.write_oom_score_adj(43, 800) == "gone"
    (root / "42" / "oom_score_adj").write_text("0\n")
    assert procfs.write_oom_score_adj(42, 800) is None
    assert procfs.read_oom_score_adj(42) == 800


def test_meminfo_gives_the_named_fields_in_bytes(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "meminfo"
    path.write_text("MemTotal:       1000 kB\nMemFree:  10 kB\nMemAvailable:   bad kB\n")
    monkeypatch.setattr(procfs, "MEMINFO", str(path))
    assert procfs.meminfo("MemTotal", "MemAvailable") == {"MemTotal": 1000 * 1024}  # as stated
    monkeypatch.setattr(procfs, "MEMINFO", str(tmp_path / "absent"))
    assert procfs.meminfo("MemTotal") == {}


@pytest.mark.parametrize("text, path", [
    ("0::/user.slice/exp.scope\n", "/user.slice/exp.scope"),
    ("12:memory:/x\n0::/\n", "/"),  # the root cgroup (a container)
    ("12:memory:/x\n", None),  # cgroup v1 only
    (None, None),
])
def test_the_servers_own_cgroup_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     text: str, path: str) -> None:
    file = tmp_path / "cgroup"
    if text is not None:
        file.write_text(text)
    monkeypatch.setattr(procfs, "SELF_CGROUP", str(file))
    assert procfs.own_cgroup() == path
