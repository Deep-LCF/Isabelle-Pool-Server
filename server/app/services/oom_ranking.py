"""L10 of the memory safety net: the kernel's OOM killer follows the ladder (round 2 decision 8,
brief F3; ``claude-work/2026-11-20-review-round2/EVAL_D8b.md`` §3).

On Linux the server raises ``oom_score_adj`` of its own processes by class, so that when the host
(or a cgroup) runs out of memory the kernel kills in the ladder's order:

====================================  =====
class                                 value
====================================  =====
``solver`` (an ATP/SMT process)        1000
``build`` (big-step, heap build)        900
``session_unleased`` (no lease)         800
``session_leased_idle``                 500
``session_leased_running`` (an op)      300
====================================  =====

The gateway JVM and the server itself are never written. A session's value follows its state
(``rank_session``: an operation's start and end, a lease taken or released, its prover first
seen); the sweep ranks the whole pool again (``rank_pool``), with every prover the gateway runs
that no session knows yet (a prewarmed session: no lease known, 800) and every solver.

The kernel's rule (``fs/proc/base.c``, ``__set_oom_adj``): a write needs no capability for any
value at or above the process's ``oom_score_adj_min``; below it the write fails with EACCES
unless the writer has CAP_SYS_RESOURCE. ``oom_score_adj_min`` is set only by a CAP_SYS_RESOURCE
writer (to the value it wrote) and is inherited at fork; it is 0 where no privileged writer set
one. So an unprivileged server can always raise a value, and can lower it back only down to that
minimum: under a service unit whose ``OOMScoreAdjust`` is above 300 (a privileged write), a
session cannot go back to 300. Lowering cannot be relied on everywhere, so: the server writes
every change; the first lowering the kernel refuses switches it to ``raise_only`` for the rest of
its life (logged once, recorded, shown as ``mode``), and from then on a process keeps the highest
value it was given. A process is never ranked below its class.

Universal and best effort: another OS (no ``/proc/self/oom_score_adj``) or a write that fails
logs once and goes on; nothing here raises into a call, the sweep or the start. Only the server's
own descendants are written (the walk from the pid up must reach the server), so a stale or
foreign pid is never touched. Each value change is recorded in ``safety_net`` (kind
``oom_score_adj``: ``cls``, ``value``; never the pid, an internal handle: second fix round F4,
NET3-11); ``table()`` is its section there.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from server.app.core.logging import get_logger
from server.app.services import memory_monitor, safety_net
from server.repl.src.python import process_tree

logger = get_logger(__name__)

SOLVER = "solver"
BUILD = "build"
SESSION_UNLEASED = "session_unleased"
SESSION_LEASED_IDLE = "session_leased_idle"
SESSION_LEASED_RUNNING = "session_leased_running"
VALUES: Dict[str, int] = {
    SOLVER: 1000,
    BUILD: 900,
    SESSION_UNLEASED: 800,
    SESSION_LEASED_IDLE: 500,
    SESSION_LEASED_RUNNING: 300,
}
MODE_DYNAMIC = "dynamic"
MODE_RAISE_ONLY = "raise_only"
PROVER_COMM = "poly"  # a session's prover under the gateway (memory_monitor.ATP_EXCLUDED_COMMS)

_lock = threading.Lock()
_written: Dict[int, Tuple[str, int, int]] = {}  # pid -> (class, value now, start time)
_state: Dict[str, Any] = {"mode": MODE_DYNAMIC, "supported": None, "gateway_pid": None}
_logged: Set[str] = set()


def _log_once(key: str, msg: str, *args: Any) -> None:
    if key not in _logged:
        _logged.add(key)
        logger.warning(msg, *args)


def _supported(root: str) -> bool:
    ok = os.path.exists(f"{root}/self/oom_score_adj")
    _state["supported"] = ok
    if not ok:
        _log_once("unsupported", "oom_score_adj is not available here (no %s/self/oom_score_adj): "
                  "L10 is off, nothing else changes", root)
    return ok


def _ours(pid: int, root: str) -> bool:
    """The server is an ancestor of ``pid`` (provers, builds and solvers all are)."""
    me, cur, seen = os.getpid(), pid, set()
    for _ in range(64):
        fields = process_tree.stat_fields(cur, root)
        if not fields or len(fields) < 2 or not fields[1].isdigit():
            return False
        ppid = int(fields[1])
        if ppid == me:
            return True
        if ppid <= 1 or ppid in seen:
            return False
        seen.add(ppid)
        cur = ppid
    return False


def _read(root: str, pid: int) -> Optional[int]:
    try:
        with open(f"{root}/{pid}/oom_score_adj", "r", encoding="ascii") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _write(root: str, pid: int, value: int) -> Optional[str]:
    """None when written; else ``gone``, ``denied`` or ``oserror:<errno>``."""
    try:
        with open(f"{root}/{pid}/oom_score_adj", "w", encoding="ascii") as fh:
            fh.write(str(value))
        return None
    except FileNotFoundError:
        return "gone"
    except PermissionError:
        return "denied"
    except OSError as exc:
        return f"oserror:{exc.errno}"


def _refused(root: str, pid: int, cls: str, value: int, start: int) -> None:
    """A denied write: a lowering the kernel refuses switches to raise-only; anything else logs."""
    current = _read(root, pid)
    if current is None or current <= value:
        _log_once("denied", "oom_score_adj of pid %s could not be set to %s (permission denied); "
                  "L10 goes on without it", pid, value)
        return
    _written[pid] = (cls, current, start)  # it keeps its higher value
    if _state["mode"] != MODE_RAISE_ONLY:
        _state["mode"] = MODE_RAISE_ONLY
        safety_net.record("oom_score_adj_refused", cls=cls, value=value, current=current,
                          mode=MODE_RAISE_ONLY)  # no pid: an internal handle (NET3-11)
        _log_once("raise_only", "the kernel refused to lower oom_score_adj of pid %s from %s to %s "
                  "(below oom_score_adj_min, set by a privileged writer): from now on values "
                  "are only raised", pid, current, value)


def _apply(pid: int, cls: str) -> bool:
    value = VALUES[cls]
    root = memory_monitor.proc_root()
    if not _supported(root):
        return False
    with _lock:
        if pid in (os.getpid(), _state["gateway_pid"]):
            return False  # the server and the gateway JVM are never changed
        start = memory_monitor.read_starttime(pid)
        prev = _written.get(pid)
        if start is None or (prev is not None and prev[2] != start):
            _written.pop(pid, None)  # gone, or a reused pid: a new process
            prev = None
            if start is None:
                return False
        if prev is None and not _ours(pid, root):
            return False
        if prev is not None and prev[1] == value:
            _written[pid] = (cls, value, start)
            return True
        if prev is not None and value < prev[1] and _state["mode"] == MODE_RAISE_ONLY:
            _written[pid] = (cls, prev[1], start)
            return False  # it keeps its higher value
        failure = _write(root, pid, value)
        if failure is None:
            _written[pid] = (cls, value, start)
            safety_net.record("oom_score_adj", cls=cls, value=value)  # no pid (NET3-11)
            return True
        if failure == "gone":
            _written.pop(pid, None)
        elif failure == "denied":
            _refused(root, pid, cls, value, start)
        else:
            _log_once(failure, "oom_score_adj of pid %s could not be set (%s); L10 goes on "
                      "without it", pid, failure)
        return False


def apply(pid: Any, cls: str) -> bool:
    """Give ``pid`` its class's value; True when the process holds it now. Never raises."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or cls not in VALUES:
        return False
    try:
        return _apply(pid, cls)
    except Exception:  # pylint: disable=broad-exception-caught
        if "error" not in _logged:
            _logged.add("error")
            logger.exception("oom_score_adj ranking failed (ignored from now on)")
        return False


def session_class(session: Any) -> str:
    """The ladder's class of a session: no lease, leased and idle, or leased with an operation."""
    if not getattr(session, "leased", False):
        return SESSION_UNLEASED
    return SESSION_LEASED_RUNNING if getattr(session, "in_use", False) else SESSION_LEASED_IDLE


def rank_session(session: Any) -> bool:
    """The session's prover gets its class's value (no-op until the prover's pid is known)."""
    try:
        return apply(getattr(session, "ml_pid", None), session_class(session))
    except Exception:  # pylint: disable=broad-exception-caught
        return False


def mark_build(process: Any) -> bool:
    """A build just started: ``process`` (a pid, or a process with ``pid``) gets 900; its JVM and
    Poly/ML, forked later, inherit it."""
    return apply(getattr(process, "pid", process), BUILD)


def rank_gateway_tree(tree: Iterable[Tuple[int, str]]) -> None:
    """``memory_monitor.gateway_descendants`` with the known provers left out: every prover no
    session knows yet gets the no-lease value, every solver 1000; the plumbing stays."""
    for pid, comm in tree:
        if comm == PROVER_COMM:
            apply(pid, SESSION_UNLEASED)
        elif comm not in memory_monitor.ATP_EXCLUDED_COMMS:
            apply(pid, SOLVER)


def prune() -> None:
    """Forget every process that has ended (or whose pid was reused)."""
    with _lock:
        for pid, (_cls, _value, start) in list(_written.items()):
            if not memory_monitor.proc_matches(pid, start):
                del _written[pid]


def rank_pool(manager: Any) -> None:
    """The sweep's pass: every session by its state, the gateway's other provers and solvers,
    then forget the ended processes. Never raises."""
    try:
        gw_pid = getattr(getattr(getattr(manager, "gateway", None), "process", None), "pid", None)
        _state["gateway_pid"] = gw_pid if isinstance(gw_pid, int) else None
        if not _supported(memory_monitor.proc_root()):
            return
        lru, lock = getattr(manager, "_lru", None), getattr(manager, "_lock", None)
        if lru is None or lock is None:
            sessions: List[Any] = []
        else:
            with lock:
                sessions = list(lru.values())
        known = []
        for session in sessions:
            rank_session(session)
            pid = getattr(session, "ml_pid", None)
            if isinstance(pid, int):
                known.append(pid)
        if _state["gateway_pid"] is not None:
            rank_gateway_tree(memory_monitor.gateway_descendants(_state["gateway_pid"], known))
        prune()
    except Exception:  # pylint: disable=broad-exception-caught
        if "pool" not in _logged:
            _logged.add("pool")
            logger.exception("oom_score_adj pool ranking failed (ignored from now on)")


def table() -> Dict[str, Any]:
    """The safety net's section: each class's value, whether the OS has the file, the mode, and
    how many processes the server holds at each class now (pruned at each sweep)."""
    with _lock:
        counts: Dict[str, int] = {cls: 0 for cls in VALUES}
        for cls, _value, _start in _written.values():
            counts[cls] = counts.get(cls, 0) + 1
    return {"values": dict(VALUES), "supported": _state["supported"], "mode": _state["mode"],
            "processes": counts}


def reset() -> None:
    """Back to the start state (tests)."""
    with _lock:
        _written.clear()
        _logged.clear()
        _state.update(mode=MODE_DYNAMIC, supported=None, gateway_pid=None)


safety_net.register("oom_score_adj", table)
