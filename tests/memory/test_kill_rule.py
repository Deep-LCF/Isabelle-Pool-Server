"""The kill rule's window (``docs/MEMORY.md``, "A prover's death"): a kill by signal 9 is a
memory death only when the cgroup's OOM-kill count rose since the prover was last seen alive.
The count of each sighting is kept on the session's prover state: at
the session's start, at each hooked call's start and end, and at each sweep. So a kernel kill
between calls (the usual victim: the ``oom_score_adj`` ranking puts idle sessions first) is told
as memory, and an OOM kill of another process while this prover lived is not this prover's."""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict

import pytest

from server.app.core import process_tree, procfs
from server.app.memory import prover_records, session_memory
from server.app.smallstep.internal_models import SmallStepExecuteResult

from tests.fakes import prover_world as W
from tests.fakes.processes import Proc, install
from tests.memory.test_memory_api import FACTS, api  # noqa: F401  (fixture)


OK = SmallStepExecuteResult(success=True, output="", subgoals=[], execution_time=0.1)


def _setup(monkeypatch: Any) -> Any:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    return world, sm, s


def _step(client: Any) -> Any:
    return client.post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE)


def test_a_kernel_kill_between_calls_is_the_containers_memory(api: Any, monkeypatch: Any) -> None:
    world, sm, _s = _setup(monkeypatch)
    client = api(sm)
    assert _step(client).json()["success"] is True  # the prover is seen alive at the call's end
    world.cur.die(137, oom=True)  # between calls: the kernel's OOM killer (the count rises)
    r = _step(client)
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "discarded" and body["memory_scope"] == "container", body
    assert body["memory_cause"] == "kernel_oom_kill" and body["call_ran"] is False, body
    nxt = client.get(W.U, headers=W.LEASE).json()
    assert nxt["memory_cause"] == "kernel_oom_kill" and "OOM-kill count" in nxt["detail"], nxt


def test_a_bare_kill_between_calls_is_a_death_whose_sender_is_unknown(api: Any,
                                                                     monkeypatch: Any) -> None:
    world, sm, _s = _setup(monkeypatch)
    client = api(sm)
    assert _step(client).json()["success"] is True
    world.cur.die(137)  # an operator's kill: no OOM-kill count
    body = _step(client).json()
    assert body["error_kind"] == "prover_died" and body["state"] == "discarded", body
    assert body["killed_by"] == "signal_9" and body["memory_cause"] == "unknown", body
    assert "cannot tell who sent it" in body["error"], body


def test_an_oom_kill_of_another_process_while_the_prover_lived_is_not_its_own(
        api: Any, monkeypatch: Any) -> None:
    """The kernel killed another process during an earlier call while this prover lived; a later
    bare kill of this prover is no memory death: the count of the sighting at that call's end
    already holds the other kill."""
    world, sm, s = _setup(monkeypatch)

    def step_while_another_is_killed(*_a: Any, **_k: Any) -> Any:
        world.oom += 1  # a solver or another prover, not this one
        return OK

    s.execute_command = step_while_another_is_killed  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    world.cur.die(137)
    body = _step(client).json()
    assert body["error_kind"] == "prover_died" and body["memory_cause"] == "unknown", body


def test_the_sweep_judges_a_kernel_kill_against_its_last_sighting(monkeypatch: Any) -> None:
    world, sm, s = _setup(monkeypatch)
    s.release_lease()
    sm.reaper.reap_orphan_backends = lambda: []  # type: ignore[method-assign]
    asyncio.run(sm.sweep.cleanup_once())  # the sweep sees the prover alive
    assert uuid.UUID(W.SID) in sm._lru  # pylint: disable=protected-access
    world.cur.die(137, oom=True)
    asyncio.run(sm.sweep.cleanup_once())
    assert uuid.UUID(W.SID) not in sm._lru  # pylint: disable=protected-access
    gone = sm.missing(uuid.UUID(W.SID))
    assert "OOM-kill count" in str(gone), str(gone)
    assert gone.extra()["memory_cause"] == "kernel_oom_kill", gone.extra()


def test_a_kill_with_no_readable_count_says_the_count_is_not_read(api: Any,
                                                                monkeypatch: Any) -> None:
    """Where the cgroup's OOM-kill count cannot be read (cgroup v1, a native host), a kill says so,
    never "the kernel recorded no OOM kill"."""
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)  # no counter
    s = W.make_session(sm, world)
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    world.cur.die(137)
    body = _step(client).json()
    assert body["error_kind"] == "prover_died" and body["memory_cause"] == "unknown", body
    assert "recorded no OOM kill" not in body["error"], body
    assert "cannot tell who sent it" in body["error"], body


def test_a_session_is_seen_alive_at_its_start(monkeypatch: Any) -> None:
    """The sighting at the session's start: its count is the baseline of a kill before any call."""
    from server.app.memory import session_memory  # noqa: PLC0415
    from tests.memory.test_pool_bound import _manager  # noqa: PLC0415
    from tests.memory.test_external_pressure import _FakeRaw  # noqa: PLC0415
    monkeypatch.setattr(_FakeRaw, "ml_pid", lambda self: "4242", raising=False)
    monkeypatch.setattr(session_memory, "proc_matches", lambda pid, st: True)
    monkeypatch.setattr(session_memory, "proc_running", lambda pid, st: True)
    monkeypatch.setattr(session_memory, "read_starttime", lambda pid: 1)
    sm = _manager(pool_size=2, memory_on=False)
    sm.memory.oom_kills = lambda: 7  # type: ignore[method-assign]
    session = asyncio.run(sm._create_session(["Main"], "HOL", lease_id="L"))  # pylint: disable=protected-access
    try:
        assert session.prover.prover_end_state.oom_seen == 7
    finally:
        session.close()


# The prover's sightings, the baseline of the kill rule (``docs/MEMORY.md``, "A prover's death"):
# a kill by signal 9 is a memory death only when the cgroup's OOM-kill count rose since the prover
# was last seen alive.
#
# - A sighting reads the count first, then ``/proc``: the kernel raises the count before it queues
#   its SIGKILL (mm/oom_kill.c), so a prover seen running after the count was read was not yet the
#   victim of a kill that count holds.
# - A sighting is a prover the kernel does not record as dying (``procfs.proc_running``):
#   not a zombie or dead (state ``Z``, ``X``), not exiting (``PF_EXITING``), no SIGKILL pending
#   (``SigPnd``, ``ShdPnd``). The death check is unchanged: a dying prover is still listed, so it is
#   neither a sighting nor a death until it is reaped.
# - Only a sighting sets the baseline: a call's start with the pid unknown is no sighting.
# - A reset keeps the last sighting's count: it is older than the new prover, so a later kill's
#   window is wider, never narrower.
#
# Two fakes: a fake ``/proc`` of real ``stat`` and ``status`` files read by the real
# ``proc_matches``, ``read_starttime`` and ``proc_running``, with the prover's row in a fake process
# table (``tests/fakes/processes.py``) where the sweep reads its size; and ``tests/fakes/prover_world.py``,
# whose ``Prover.kernel_kill`` and ``Prover.reaped`` follow the kernel's order.

GONE = SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=0.1,
                              error="the prover has ended")


NO_KILL = "recorded no OOM kill"


START = 777  # the prover's start time (field 22 of /proc/<pid>/stat)


#: The flags of a running poly and of a zombie as the container's kernel shows them
#: (0x40810c: PF_EXITING 0x4 set).
FLAGS_RUNNING, FLAGS_ZOMBIE = 0x400100, 0x40810C


SIGKILL, SIGTERM = 1 << 8, 1 << 14


def _write(root: Path, pid: int, state: str = "S", flags: int = FLAGS_RUNNING,
           sigpnd: int = 0, shdpnd: int = 0, start: int = START, comm: str = "poly",
           status: bool = True) -> None:
    d = root / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    rest = [state, "1", str(pid), str(pid), "0", "-1", str(flags)] + ["0"] * 10 + [
        "9", "0", str(start), "0", "0"]
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(rest) + "\n")
    if status:
        (d / "status").write_text(f"Name:\t{comm}\nState:\t{state}\nVmRSS:\t  204800 kB\n"
                                  f"Threads:\t9\nSigPnd:\t{sigpnd:016x}\nShdPnd:\t{shdpnd:016x}\n")
    elif (d / "status").exists():
        (d / "status").unlink()


# ---------------------------------------------------------------- proc_running on a fake /proc


@pytest.fixture()
def proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "proc"
    root.mkdir()
    monkeypatch.setattr(procfs, "PROC_ROOT", str(root))
    install(monkeypatch, {})
    return root


@pytest.mark.parametrize("kw, running", [
    ({}, True),
    ({"state": "R"}, True),
    ({"state": "D"}, True),                       # an uninterruptible wait with no kill
    ({"sigpnd": SIGTERM}, True),                  # another signal pending is no kill
    ({"state": "Z", "flags": FLAGS_ZOMBIE}, False),
    ({"state": "X"}, False),
    ({"state": "R", "flags": FLAGS_RUNNING | 0x4}, False),   # PF_EXITING
    ({"state": "D", "sigpnd": SIGKILL}, False),   # SIGKILL queued, not yet acted on
    ({"state": "D", "shdpnd": SIGKILL}, False),   # the OOM killer's kill of the whole process
    ({"start": START + 1}, False),                # a reused pid
    ({"status": False}, False),                   # unreadable: no sighting
    ({"comm": "po ly) (x"}, True),                # the comm may hold spaces and ')'
], ids=["S", "R", "D", "sigterm", "Z", "X", "exiting", "sigpnd_kill", "shdpnd_kill", "reused",
        "unreadable", "comm"])
def test_proc_running_reads_the_kernels_dying_records(proc: Path, kw: Dict[str, Any],
                                                      running: bool) -> None:
    _write(proc, 4242, **kw)
    assert procfs.proc_running(4242, START) is running
    if kw.get("state") in ("Z", "X") or kw.get("sigpnd") == SIGKILL:
        assert procfs.proc_matches(4242, START) is True  # the death check: still listed


def test_proc_running_is_false_for_a_pid_not_listed(proc: Path) -> None:
    assert procfs.proc_running(4242, START) is False


# ---------------------------------------------------------------- end to end, real /proc reads


class Kernel:
    """The kernel side of one prover: its /proc entry, its row in the process table and the
    cgroup's count (``world.oom``)."""

    def __init__(self, root: Path, world: W.World) -> None:
        self.root, self.world = root, world
        self.pid = world.cur.pid
        _write(root, self.pid)
        self.table = process_tree.psutil.procs  # the fake's table (``proc`` installs it)
        self.table[self.pid] = Proc(1, "poly", rss=204800 * 1024)

    def oom_kill(self, phase: str = "pending") -> None:
        """The count rises, then SIGKILL is queued; ``phase`` is how far the victim got when the
        sighting looks: pending (D, SIGKILL in SigPnd/ShdPnd), exiting (PF_EXITING), zombie (Z)."""
        self.world.oom += 1
        self.dying(phase)

    def dying(self, phase: str) -> None:
        if phase == "pending":
            _write(self.root, self.pid, state="D", sigpnd=SIGKILL, shdpnd=SIGKILL)
        elif phase == "exiting":
            _write(self.root, self.pid, state="R", flags=FLAGS_RUNNING | 0x4, shdpnd=SIGKILL)
        else:
            _write(self.root, self.pid, state="Z", flags=FLAGS_ZOMBIE, shdpnd=SIGKILL)
            self.table[self.pid].status = "zombie"

    def reaped(self, rc: int = 137) -> None:
        shutil.rmtree(self.root / str(self.pid))
        self.table.pop(self.pid, None)
        self.world.cur.alive, self.world.cur.rc = False, rc


def _on_proc(proc: Path) -> Any:
    world = W.World()
    kernel = Kernel(proc, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)  # record_pid reads the start time from the fake stat
    assert s.prover.ml_starttime == START
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    return world, kernel, sm, s


@pytest.mark.parametrize("phase", ["pending", "exiting", "zombie"])
def test_a_calls_end_that_sees_the_dying_victim_keeps_the_old_baseline(api: Any, proc: Path,
                                                                     phase: str) -> None:
    """The kernel's kill lands during the call; the call's end sees the victim listed but dying,
    so it is no sighting; the next call tells the kernel's kill."""
    _world, kernel, sm, s = _on_proc(proc)

    def step(*_a: Any, **_k: Any) -> Any:
        kernel.oom_kill(phase)
        return OK

    s.execute_command = step  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    assert s.prover.prover_end_state.oom_seen == 0  # the call's start: the end saw no running prover
    kernel.reaped()
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    body = _step(client).json()
    assert body.get("error") == "memory_pressure", body
    assert body.get("memory_cause") == "kernel_oom_kill" and NO_KILL not in str(body), body


@pytest.mark.parametrize("phase", ["pending", "exiting", "zombie"])
def test_the_sweep_that_sees_the_dying_victim_keeps_the_old_baseline(proc: Path,
                                                                     phase: str) -> None:
    """The same at the sweep: an idle session's only sightings are the sweep's."""
    _world, kernel, sm, s = _on_proc(proc)
    s.release_lease()
    sm.reaper.reap_orphan_backends = lambda: []  # type: ignore[method-assign]
    asyncio.run(sm.sweep.cleanup_once())
    assert s.prover.prover_end_state.oom_seen == 0
    kernel.oom_kill(phase)
    asyncio.run(sm.sweep.cleanup_once())  # still listed: neither a sighting nor a death
    assert uuid.UUID(W.SID) in sm._lru and s.prover.prover_end_state.oom_seen == 0  # pylint: disable=protected-access
    kernel.reaped()
    asyncio.run(sm.sweep.cleanup_once())
    gone = str(sm.missing(uuid.UUID(W.SID)))
    assert NO_KILL not in gone and "OOM-kill count in this container rose" in gone, gone


def test_an_operators_kill_is_still_no_memory_death(api: Any, proc: Path) -> None:
    """SIGKILL with no count rise (an operator): the dying window is no sighting either, and the
    death is told as a kill the kernel did not count."""
    _world, kernel, sm, _s = _on_proc(proc)
    client = api(sm)
    assert _step(client).json()["success"] is True
    kernel.dying("pending")
    assert _step(client).json()["success"] is True
    kernel.reaped()
    body = _step(client).json()
    assert body.get("error_kind") == "prover_died" and body.get("memory_cause") == "unknown", body
    assert NO_KILL in str(body), body


def test_a_sighting_after_another_processes_oom_kill_still_moves_the_baseline(
        api: Any, proc: Path) -> None:
    """The window still narrows: another process in the container is OOM-killed (the count
    rises) while the prover runs; a call then sees the prover running; a later kill with no rise
    is no memory death."""
    world, kernel, sm, s = _on_proc(proc)
    client = api(sm)
    world.oom += 1  # a solver (oom_score_adj 1000) was the kernel's victim
    assert _step(client).json()["success"] is True
    assert s.prover.prover_end_state.oom_seen == 1
    kernel.dying("pending")
    kernel.reaped()
    body = _step(client).json()
    assert body.get("error_kind") == "prover_died" and body.get("memory_cause") == "unknown", body


def test_the_count_is_read_before_the_proc_check(api: Any, proc: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel's kill lands just after the call's end has read /proc: the sighting's count is
    older than the rise, so the death is the kernel's kill. A sighting that read the count after
    /proc would take the risen count."""
    _world, kernel, sm, s = _on_proc(proc)
    real = session_memory.proc_running
    armed = {"on": False}

    def check_then_kill(pid: int, st: Any) -> bool:
        seen = real(pid, st)
        if armed["on"]:
            armed["on"] = False
            kernel.oom_kill("pending")
        return seen

    monkeypatch.setattr(session_memory, "proc_running", check_then_kill)

    def step(*_a: Any, **_k: Any) -> Any:
        armed["on"] = True  # the next /proc check is the call's end
        return OK

    s.execute_command = step  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    assert s.prover.prover_end_state.oom_seen == 0
    kernel.reaped()
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    body = _step(client).json()
    assert body.get("memory_cause") == "kernel_oom_kill", body


def test_the_known_limit_a_sighting_inside_the_kernels_kill(api: Any, proc: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """The known limit (``docs/MEMORY.md`` §8): the sighting reads the count after the kernel
    raised it and reads /proc before the kernel queued its SIGKILL (two adjacent statements of
    mm/oom_kill.c). That death is told as a kill the kernel did not count; this pins it."""
    world, kernel, sm, s = _on_proc(proc)
    real_count = prover_records.oom_count
    armed = {"on": False}

    def count_inside_the_gap(manager: Any) -> Any:
        if armed["on"]:
            armed["on"] = False
            world.oom += 1  # the count has risen; SIGKILL is not queued yet
        return real_count(manager)

    monkeypatch.setattr(prover_records, "oom_count", count_inside_the_gap)
    real_running = session_memory.proc_running

    def then_the_signal(pid: int, st: Any) -> bool:
        seen = real_running(pid, st)
        if seen and world.oom == 1 and not world.cur.dying:
            world.cur.dying = True
            kernel.dying("pending")  # the SIGKILL, just after the /proc read
        return seen

    monkeypatch.setattr(session_memory, "proc_running", then_the_signal)

    def step(*_a: Any, **_k: Any) -> Any:
        armed["on"] = True  # the call's end reads the count next
        return OK

    s.execute_command = step  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    kernel.reaped()
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    body = _step(client).json()
    assert body.get("memory_cause") == "unknown" and NO_KILL in str(body), body


# ---------------------------------------------------------------- the kernel's order, prover_world


def _world(monkeypatch: Any, pid_known: bool = True) -> Any:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world, pid_known=pid_known)
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    return world, sm, s


def test_a_kernel_kill_during_a_call_is_told_at_the_next_call(api: Any, monkeypatch: Any) -> None:
    """The kernel kills the prover during a call that then ends normally; the prover is still
    listed at the call's end, dying. The next call finds it reaped: the kernel's kill."""
    world, sm, s = _world(monkeypatch)

    def step(*_a: Any, **_k: Any) -> Any:
        world.cur.kernel_kill()
        return OK

    s.execute_command = step  # type: ignore[method-assign]
    client = api(sm)
    assert _step(client).json()["success"] is True
    world.cur.reaped(137)
    s.execute_command = lambda *a, **k: OK  # type: ignore[method-assign]
    body = _step(client).json()
    assert NO_KILL not in str(body), body
    assert body.get("memory_cause") == "kernel_oom_kill", body


def test_a_kernel_kill_of_an_idle_prover_is_told_by_the_sweep(monkeypatch: Any) -> None:
    """The same at the sweep: a sweep that finds the idle victim dying makes no sighting."""
    world, sm, s = _world(monkeypatch)
    s.release_lease()
    sm.reaper.reap_orphan_backends = lambda: []  # type: ignore[method-assign]
    asyncio.run(sm.sweep.cleanup_once())
    world.cur.kernel_kill()
    asyncio.run(sm.sweep.cleanup_once())
    assert uuid.UUID(W.SID) in sm._lru  # pylint: disable=protected-access
    world.cur.reaped(137)
    asyncio.run(sm.sweep.cleanup_once())
    gone = sm.missing(uuid.UUID(W.SID))
    assert NO_KILL not in str(gone), str(gone)


def test_a_first_call_with_the_pid_unknown_takes_no_sighting(api: Any, monkeypatch: Any) -> None:
    """A session whose pid was not known at its start was never seen alive; its prover was killed
    by the kernel before the first call, which finds the death through the session phase. The
    answer must not say the kernel recorded no OOM kill since it was last seen alive."""
    world, sm, s = _world(monkeypatch, pid_known=False)
    world.cur.die(137, oom=True)  # before the first call: the count rose
    s.execute_command = lambda *a, **k: GONE  # type: ignore[method-assign]
    body = _step(api(sm)).json()
    assert NO_KILL not in str(body), body


def test_a_reset_keeps_the_last_sightings_count(api: Any, monkeypatch: Any) -> None:
    """A reset starts a new prover, whose pid is asked at the next call's end; the kernel kills
    it before that call. Its baseline is the old prover's last sighting, so the kill is told as
    the kernel's."""
    world, sm, s = _world(monkeypatch)
    client = api(sm)
    assert _step(client).json()["success"] is True  # seen alive at the count 0
    world.reset()
    s.prover.forget()  # the reset's bookkeeping: a new prover, its pid not asked yet
    world.cur.die(137, oom=True)
    s.execute_command = lambda *a, **k: GONE  # type: ignore[method-assign]
    body = _step(client).json()
    assert body.get("error") == "memory_pressure", body
    assert body.get("memory_cause") == "kernel_oom_kill", body
