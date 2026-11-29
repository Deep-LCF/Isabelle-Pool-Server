"""A fake JVM for the prover-death tests: one session's provers (a reset starts a new one), served
at the raw backend seam (``session_phase``, ``prover_return_code``, ``return_code_text``,
``store_lines_since``, ``ml_pid``, ``ml_heap``), with ``/proc`` liveness by pid (``install``
patches ``proc_matches``, the death check, and ``proc_running``, the sighting).

Each prover has a pid, alive or dead, Poly/ML's lines with their times and its return code. The
cgroup's OOM-kill count is ``World.oom``: a kill by the kernel raises it (``Prover.die`` with
``oom=True``), and ``make_manager`` reads it. ``Prover.kernel_kill`` and ``Prover.reaped`` follow
the kernel's own order: the count rises and SIGKILL is queued while the prover stays listed in
``/proc``, dying (neither a sighting nor a death), until its parent reaps it."""

from __future__ import annotations

import concurrent.futures
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

ROS = "Run out of store - interrupting threads"
FTR = "Failed to recover - exiting"
RC = {
    137: "Return code: 137 (KILL SIGNAL)",
    1: "Return code: 1 (ERROR)",
    0: "Return code: 0",
    130: "Return code: 130 (INTERRUPT SIGNAL)",
}


class Prover:
    def __init__(self, world: "World", pid: int) -> None:
        self.world = world
        self.pid = pid
        self.alive = True
        self.dying = False  # listed in /proc, but exiting or with SIGKILL pending
        self.rc: Optional[int] = None
        self.lines: List[Tuple[float, str]] = []

    def kernel_kill(self) -> None:
        """The kernel's OOM killer chose this prover, in the kernel's order: the cgroup's count
        rises, then SIGKILL is queued; the prover stays listed while it exits (``reaped``)."""
        self.world.oom += 1
        self.dying = True

    def reaped(self, rc: int = 137) -> None:
        """The dying prover has exited and its parent reaped it: gone from /proc."""
        self.alive, self.rc = False, rc

    def die(self, rc: int, lines: Tuple[str, ...] = (), oom: bool = False) -> None:
        """The prover ends with ``rc`` after ``lines``; ``oom``: the kernel's OOM killer sent the
        signal (the cgroup's count rises first, as the kernel does)."""
        t = time.time()
        for x in lines:
            self.lines.append((t, x))
        if oom:
            self.world.oom += 1
        self.alive, self.rc = False, rc


class World:
    """The JVM side of one session."""

    def __init__(self) -> None:
        self.provers: List[Prover] = [Prover(self, 1000)]
        self.readable = True  # the JVM answers record reads
        self.calls: Dict[str, int] = {}
        self.stop_rc = 0  # the rc Isabelle records when IPS stops the prover (stdin closed)
        self.keep_pid = False  # Scala's Heap_Watch keeps the pid asked at the start, dead or not
        self.oom = 0  # the cgroup's OOM-kill count (container-wide)
        self.late_lines: List[str] = []  # lines Isabelle delivers after the exit is recorded,
        self.late_delay = 0.0  # this long after the end was read (its dispatcher thread)
        self._late_due: Optional[float] = None

    @property
    def cur(self) -> Prover:
        return self.provers[-1]

    def _n(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    def alive(self, pid: int) -> bool:
        return any(p.pid == pid and p.alive for p in self.provers)

    def running(self, pid: int) -> bool:
        return any(p.pid == pid and p.alive and not p.dying for p in self.provers)

    # ---- raw backend methods ----
    def ml_pid(self) -> str:
        self._n("ml_pid")
        return str(self.cur.pid) if self.cur.alive or self.keep_pid else ""

    def ml_heap(self) -> str:
        self._n("ml_heap")
        return "age_ms=0\nsize_heap=104857600"

    def read_theory_header(self, text: str) -> str:  # the gateway's header read, no prover
        from tests.fakes.header import gateway_json  # pylint: disable=import-outside-toplevel

        return gateway_json(text)

    def reset(self) -> None:  # Backend_Lifecycle.reset: the old prover stops, a new one starts
        self._n("reset")
        old = self.cur
        if old.alive:
            old.die(self.stop_rc)
        self.provers.append(Prover(self, old.pid + 1))

    def rollback(self) -> None:
        self._n("rollback")

    def exit(self) -> None:  # Session_Manager.shutdown
        self._n("exit")
        if self.cur.alive:
            self.cur.die(self.stop_rc)

    def current_thy_name_string(self) -> str:
        return "T"

    def strict_after(self, *_a: Any) -> str:  # an overlay query: it fails on a corpse
        self._n("strict_after")
        if not self.cur.alive:
            raise RuntimeError(
                "the prover has ended (Isabelle: " + RC.get(self.cur.rc or 0, "?") + ")"
            )
        return ""

    def strict_before(self, *_a: Any) -> str:
        return ""

    def session_phase(self) -> str:
        self._n("session_phase")
        if not self.readable:
            raise RuntimeError("Py4J: An error occurred while calling o42.session_phase")
        p = self.cur
        return "Ready" if p.alive else f"Terminated(Process_Result({p.rc},List(),List(),1.0s))"

    def prover_return_code(self, wait_ms: int) -> int:
        self._n("prover_return_code")
        if not self.readable:
            raise RuntimeError("Py4J: An error occurred while calling o42.prover_return_code")
        p = self.cur
        if p.alive or p.rc is None:
            return -1
        if self.late_lines and self._late_due is None:  # delivered after the phase is set
            self._late_due = time.time() + self.late_delay
        return p.rc

    def return_code_text(self, rc: int) -> str:
        return RC.get(rc, f"Return code: {rc}")

    def store_lines_since(self, since_ms: int) -> str:
        self._n("store_lines_since")
        if not self.readable:
            raise RuntimeError("Py4J: An error occurred while calling o42.store_lines_since")
        if self._late_due is not None and time.time() >= self._late_due:
            self.cur.lines += [(time.time(), x) for x in self.late_lines]
            self.late_lines, self._late_due = [], None
        out = []
        for p in self.provers:
            out += [f"{int(t * 1000)}\t{x}" for t, x in p.lines if int(t * 1000) >= since_ms]
        return "\n".join(out)


class Backend:
    def __init__(self, world: World) -> None:
        self.raw = world
        self.world = world

    def submit(self, fn: Any) -> Any:
        fut: Any = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            fut.set_exception(e)
        return fut

    def close(self) -> None:  # ThreadedBackend.close -> raw.exit()
        self.world.exit()


SID = "11111111-1111-1111-1111-111111111111"
LEASE = {"X-Lease-Id": "lease-1"}
U = f"/api/v1/sessions/{SID}"


def install(monkeypatch: Any, *worlds: World) -> None:
    """``/proc`` liveness by the worlds' pids: listed (``proc_matches``), and running, not dying
    (``proc_running``)."""
    from server.app.core import procfs  # noqa: PLC0415
    from server.app.memory import memory_policy, session_memory  # noqa: PLC0415

    def alive(pid: int) -> bool:
        return any(w.alive(pid) for w in worlds)

    monkeypatch.setattr(session_memory, "proc_matches", lambda pid, st: alive(pid))
    monkeypatch.setattr(
        session_memory, "proc_running", lambda pid, st: any(w.running(pid) for w in worlds)
    )
    monkeypatch.setattr(session_memory, "read_starttime", lambda pid: 1)
    monkeypatch.setattr(procfs, "proc_matches", lambda pid, st: alive(pid))
    monkeypatch.setattr(
        memory_policy, "rss_tree", lambda pids: {p: 200 * 1024 * 1024 for p in pids if alive(p)}
    )


def make_manager(facts: Dict[str, Any], world: Optional[World] = None) -> Any:
    """A real manager whose memory facts are ``facts``; the cgroup's OOM-kill count is
    ``world.oom`` (None: the count cannot be read, as on cgroup v1)."""
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415

    sm = SessionManager()
    sm.memory_management_enabled = False
    sm.memory_policy.memory_facts = lambda *a, **k: dict(facts)  # type: ignore[method-assign]
    sm.memory.oom_kills = (lambda: world.oom) if world is not None else (lambda: None)  # type: ignore[method-assign]
    return sm


def make_session(
    sm: Any, world: World, pid_known: bool = True, sid: str = SID, lease: str = "lease-1"
) -> Any:
    from server.app.sessions.session_class import MemoryAwareSession  # noqa: PLC0415

    s = MemoryAwareSession(
        session_id=uuid.UUID(sid),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=Backend(world),
        task_group="default",
    )
    s.acquire_lease(lease)
    if pid_known:
        s.prover.record_pid(str(world.cur.pid))
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s
