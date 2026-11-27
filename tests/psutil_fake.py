"""A stand-in for the psutil calls of ``server/app/core/process_tree.py``, over a process table
given as data: a tree test needs no real processes and no ``/proc``. ``install`` puts it in
``process_tree``'s place of psutil; the exceptions and the status words are psutil's own.

    fake = install(monkeypatch, {10: Proc(1, "poly", rss=1000 * 1024), 11: Proc(10, "bash")})
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

import psutil


@dataclass
class Proc:
    """One row of the fake table."""

    ppid: int
    name: str = ""
    rss: int = 0
    status: str = psutil.STATUS_SLEEPING
    environ: Optional[Dict[str, str]] = None  # None: it cannot be read (AccessDenied)
    signals: List[int] = field(default_factory=list)  # every signal sent to it, in order


class _Mem(NamedTuple):
    rss: int


class Process:
    """``psutil.Process`` over the fake table: a pid not in it raises ``NoSuchProcess``."""

    def __init__(self, table: "FakePsutil", pid: int) -> None:
        if pid not in table.procs:
            raise psutil.NoSuchProcess(pid)
        self._table, self.pid = table, pid
        self.info: Dict[str, Any] = {}

    def _row(self) -> Proc:
        row = self._table.procs.get(self.pid)
        if row is None:
            raise psutil.NoSuchProcess(self.pid)
        return row

    def ppid(self) -> int:
        return self._row().ppid

    def name(self) -> str:
        return self._row().name

    def status(self) -> str:
        return self._row().status

    def memory_info(self) -> _Mem:
        return _Mem(self._row().rss)

    def environ(self) -> Dict[str, str]:
        env = self._row().environ
        if env is None:
            raise psutil.AccessDenied(self.pid)
        return dict(env)

    def is_running(self) -> bool:
        return self.pid in self._table.procs

    def parents(self) -> List["Process"]:
        out: List[Process] = []
        ppid = self._row().ppid
        while ppid in self._table.procs and ppid not in [p.pid for p in out]:
            out.append(Process(self._table, ppid))
            ppid = self._table.procs[ppid].ppid
        return out

    def send_signal(self, sig: int) -> None:
        self._row().signals.append(sig)
        self._table.signalled.append((self.pid, sig))


class FakePsutil:
    """The module-level names ``process_tree`` reads of psutil."""

    Error = psutil.Error
    NoSuchProcess = psutil.NoSuchProcess
    AccessDenied = psutil.AccessDenied
    ZombieProcess = psutil.ZombieProcess
    STATUS_ZOMBIE = psutil.STATUS_ZOMBIE
    STATUS_DEAD = psutil.STATUS_DEAD

    def __init__(self, procs: Dict[int, Proc]) -> None:
        self.procs = procs
        self.signalled: List[Tuple[int, int]] = []

    def Process(self, pid: int) -> Process:  # noqa: N802  (psutil's name)
        if pid < 0:
            raise ValueError(pid)
        return Process(self, pid)

    def process_iter(self, attrs: Iterable[str] = (), ad_value: Any = None) -> Iterator[Process]:
        for pid in sorted(self.procs):
            proc = Process(self, pid)
            for name in attrs:
                try:
                    proc.info[name] = getattr(proc, name)()
                except (psutil.AccessDenied, psutil.ZombieProcess):
                    proc.info[name] = ad_value
            yield proc


def install(monkeypatch: Any, procs: Dict[int, Proc]) -> FakePsutil:
    """Put a fake over ``procs`` in ``process_tree``'s place of psutil."""
    from server.app.core import process_tree  # pylint: disable=import-outside-toplevel

    fake = FakePsutil(procs)
    monkeypatch.setattr(process_tree, "psutil", fake)
    return fake
