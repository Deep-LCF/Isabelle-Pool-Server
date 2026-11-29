"""The process table through psutil: trees, the processes an environment marker names, and
ending whole trees.

An Isabelle prover runs as ``bash_process -> bash -> poly`` (plus children such as
ATPs). ``bash_process`` calls ``setsid``, so the prover lives in its own session and
process group, apart from the gateway JVM's group: a signal to the gateway's group
does not reach it, and a signal to one pid leaves the rest of the tree running.
``kill_trees`` signals every process in the given trees AND their process groups,
first SIGTERM, then SIGKILL for whatever is still running after the grace period.

The server's own process group is never signalled. psutil reads the table on Linux and macOS
alike; the records only Linux keeps (a process's start time, its dying state, its OOM score)
are ``procfs``'s. The walks share one scan of the table (``scan``): psutil's own walk reads the
whole table on every call, and the sweep and the solvers' sampler walk every prover's subtree.
"""

from __future__ import annotations

import os
import signal
import time
from typing import Dict, Iterable, List, Optional, Set, Tuple

import psutil

#: The states of an ended process: a zombie only waits for its parent to collect it.
_ENDED = frozenset({psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD})


#: Process groups that are never ended as a tree or signalled as a group: the
#: gateway's own group (registered by ReplBackendGatewayProcess). Its leader is an
#: ancestor of every prover, so without this a prover that shares the gateway's
#: group (no setsid in bash_process) would make ``tree_root`` pick the gateway.
_protected_groups: Set[int] = set()


def protect_group(pgid: int) -> None:
    _protected_groups.add(pgid)


def unprotect_group(pgid: int) -> None:
    _protected_groups.discard(pgid)


def _handle(pid: int) -> Optional[psutil.Process]:
    """psutil's handle of ``pid`` (it holds the process's start time, so the handle never
    reaches a process that took the pid later), or None when ``pid`` is not listed."""
    try:
        return psutil.Process(pid)
    except (psutil.Error, ValueError):
        return None


def _ended(proc: psutil.Process) -> bool:
    """True once the process of ``proc`` is gone (its pid unlisted or taken by another) or is a
    zombie: a zombie has ended, it only waits for its parent to collect it."""
    try:
        return not proc.is_running() or proc.status() in _ENDED
    except psutil.Error:
        return True


def running(pid: int) -> bool:
    """True while ``pid`` exists and is not a zombie (a zombie has ended; it only
    waits for its parent to collect it)."""
    proc = _handle(pid)
    return proc is not None and not _ended(proc)


def scan() -> Dict[int, Tuple[int, str]]:
    """``pid -> (ppid, name)`` of every process, from one psutil scan of the table."""
    found: Dict[int, Tuple[int, str]] = {}
    for proc in psutil.process_iter(["ppid", "name"]):
        ppid, name = proc.info.get("ppid"), proc.info.get("name")
        if isinstance(ppid, int):
            found[proc.pid] = (ppid, name or "")
    return found


def children_map(procs: Optional[Dict[int, Tuple[int, str]]] = None) -> Dict[int, List[int]]:
    """ppid -> child pids, of ``procs`` (one ``scan``; a new scan when None)."""
    result: Dict[int, List[int]] = {}
    for pid, (ppid, _name) in (scan() if procs is None else procs).items():
        result.setdefault(ppid, []).append(pid)
    return result


def descendants(
    pid: int, children: Optional[Dict[int, List[int]]] = None, exclude: Iterable[int] = ()
) -> List[int]:
    """All descendants of ``pid`` (not ``pid`` itself), parents before children; the subtrees
    rooted at ``exclude`` are left out."""
    children = children_map() if children is None else children
    out: List[int] = []
    todo = list(children.get(pid, []))
    seen: Set[int] = set(exclude)
    while todo:
        p = todo.pop(0)
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
        todo.extend(children.get(p, []))
    return out


def rss(pid: int) -> Optional[int]:
    """Resident set size of one process in bytes; None when it is gone or cannot be read."""
    try:
        return int(psutil.Process(pid).memory_info().rss)
    except (psutil.Error, ValueError):
        return None


def marked(key: str, value: str) -> List[int]:
    """Pids of the running processes whose environment has ``key=value`` (the
    environment at exec). A marker set on one process is inherited by every
    descendant, whoever adopts it later, and no unrelated process carries it, so a
    reused pid is never mistaken for one of them. A process whose environment cannot
    be read (another user's; on macOS a system binary) is not found by it."""
    me = os.getpid()
    out: List[int] = []
    for proc in psutil.process_iter(["environ", "status"]):
        env = proc.info.get("environ")
        if (
            proc.pid != me
            and isinstance(env, dict)
            and env.get(key) == value
            and proc.info.get("status") not in _ENDED
        ):
            out.append(proc.pid)
    return out


def pgid_of(pid: int) -> Optional[int]:
    try:
        return os.getpgid(pid)
    except (ProcessLookupError, OSError):
        return None


def parents(pid: int) -> List[int]:
    """Parent, grandparent, ... of ``pid``, up to the table's first process (psutil's chain:
    each parent's start time is checked, so a reused pid is never taken for a parent)."""
    try:
        return [p.pid for p in psutil.Process(pid).parents()]
    except (psutil.Error, ValueError):
        return []


def ancestors(pid: int) -> List[int]:
    """Parent, grandparent, ... of ``pid`` (up to, not including, pid 1)."""
    out: List[int] = []
    for p in parents(pid):
        if p <= 1:
            break
        out.append(p)
    return out


def tree_root(pid: int) -> int:
    """The leader of ``pid``'s process group when that leader is an ancestor of
    ``pid``, else ``pid``. For a prover's ``poly`` this is the ``bash`` that
    ``bash_process`` started with ``setsid``: ending the tree from there ends
    the whole prover group."""
    pgid = pgid_of(pid)
    if (
        pgid is not None
        and pgid != pid
        and pgid not in _protected_groups
        and pgid in ancestors(pid)
    ):
        return pgid
    return pid


def _signal_all(procs: Iterable[psutil.Process], groups: Iterable[int], sig: int) -> None:
    for g in groups:
        try:
            os.killpg(g, sig)
        except OSError:
            pass
    for proc in procs:
        try:
            proc.send_signal(sig)  # never to a process that took the pid meanwhile
        except psutil.Error:
            pass


def _wait_ended(procs: Iterable[psutil.Process], timeout: float, poll: float) -> None:
    """Wait up to ``timeout`` seconds until every one of ``procs`` has ended (``_ended``). A poll,
    not psutil's ``wait_procs``: that collects the server's own children (``waitpid``), whose
    exit status their owner reads (the gateway's ``Popen``, a build's asyncio watcher), and
    counts another parent's zombie as alive until that parent collects it."""
    procs = list(procs)
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline and not all(_ended(p) for p in procs):
        time.sleep(poll)


def kill_trees(
    roots: Iterable[int],
    *,
    grace: float = 3.0,
    protect_pgids: Iterable[int] = (),
    poll: float = 0.05,
) -> List[int]:
    """End every process in the trees rooted at ``roots`` (roots included).

    SIGTERM to each process and to each of their process groups, wait up to
    ``grace`` seconds, then SIGKILL to whatever still runs (with the
    descendants found at that time). The server's own process group and
    ``protect_pgids`` are never signalled as groups. Returns the pids that were
    signalled. Pids that are already gone are ignored.

    The process group of an ancestor of a root is not signalled either (that
    group holds processes outside the trees, e.g. the gateway JVM), unless the
    root leads that group itself.
    """
    protected = {os.getpgrp(), 0, 1, *protect_pgids, *_protected_groups}
    me = os.getpid()
    children = children_map()
    targets: Dict[int, psutil.Process] = {}
    for root in roots:
        if root in (None, 0, 1, me) or not running(root) or root in _protected_groups:
            continue
        for a in ancestors(root):
            g = pgid_of(a)
            if g is not None and g != root:
                protected.add(g)
        for pid in [root, *descendants(root, children)]:
            proc = None if pid == me or pid in targets else _handle(pid)
            if proc is not None:
                targets[pid] = proc
    if not targets:
        return []

    def groups_of(pids: Iterable[int]) -> Set[int]:
        found = {pgid_of(p) for p in pids}
        return {g for g in found if g is not None and g not in protected}

    groups = groups_of(targets)
    _signal_all(targets.values(), groups, signal.SIGTERM)
    _wait_ended(targets.values(), grace, poll)

    survivors = {pid: proc for pid, proc in targets.items() if not _ended(proc)}
    if survivors:
        children = children_map()
        everyone = dict(survivors)
        for pid in (d for p in survivors for d in descendants(p, children)):
            proc = None if pid == me or pid in everyone else targets.get(pid) or _handle(pid)
            if proc is not None:
                everyone[pid] = proc
        _signal_all(everyone.values(), groups | groups_of(everyone), signal.SIGKILL)
        for pid, proc in everyone.items():
            targets.setdefault(pid, proc)
        _wait_ended(everyone.values(), 2.0, poll)
    return list(targets)
