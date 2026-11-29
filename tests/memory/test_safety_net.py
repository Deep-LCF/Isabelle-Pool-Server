"""Round 2 fixes, the safety net's host-side parts (brief F3, F6; decision 8, EVAL_D8b §3).

F6: ``GET /api/v1/memory`` lists the safety net's recent actions as facts (``safety_net``).
F3: on Linux the server raises ``oom_score_adj`` of its own processes by the ladder's class;
best effort, a logged no-op elsewhere.
No Isabelle, no /proc of the host: a fake manager, the start times and scores as single /proc
files, and the process tree as a fake table (``tests/fakes/processes.py``).
"""

from __future__ import annotations

import functools

import asyncio
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from server.app.core.config import Memory
from server.app.api.v1.deps import get_session_manager
from server.app.main import app
from server.app.core import procfs
from server.app.memory import memory_monitor as mm
from server.app.memory import oom_ranking, safety_net
from server.app.smallstep import session_ops
from server.app.sessions.session_manager import SessionManager
from tests.fill import test_fill_isolation as tir
from tests.fakes.prover import prover_of
from tests.fakes.processes import Proc, install


class _Manager:
    memory_policy = property(lambda self: self)  # the pool and its memory policy, in one fake

    def memory_facts(self, *a, **kw):
        return {"state": "ok", "memory": {"used_mb": 1.0, "limit_mb": 2.0}}

    def list_sessions(self, *a, **kw):
        return []


@pytest.fixture(autouse=True)
def _fresh_net():
    safety_net.reset()
    yield
    safety_net.reset()


@pytest.fixture()
def client():
    app.dependency_overrides[get_session_manager] = lambda: _Manager()
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


# ------------------------------------------------------------------ F6


def test_f6_memory_endpoint_shows_a_recorded_gc(client):
    entry = safety_net.record(
        "gc",
        session_id="s-1",
        freed_mb=812.5,
        heap_before_mb=1210.0,
        heap_after_mb=397.5,
        took_s=1.2,
    )
    body = client.get("/api/v1/memory").json()
    net = body["safety_net"]
    (row,) = [a for a in net["actions"] if a["kind"] == "gc"]
    assert row == entry
    assert row["session_id"] == "s-1" and row["freed_mb"] == 812.5 and row["took_s"] == 1.2
    assert isinstance(row["at"], float) and row["at"] > 0
    assert net["cap"] == safety_net.cap()


def test_f6_memory_endpoint_shows_an_empty_list_before_any_action(client):
    net = client.get("/api/v1/memory").json()["safety_net"]
    assert net["actions"] == []


def test_f6_actions_are_newest_first_and_each_kind_is_capped(monkeypatch):
    monkeypatch.setattr(Memory, "FACTS_LIST_CAP", 3)
    safety_net.record("gc", session_id="old")
    for i in range(10):  # a frequent kind never pushes out a rare one
        safety_net.record("oom_score_adj", pid=100 + i, cls="session_leased_idle", value=500)
    safety_net.record(
        "out_of_store", session_id="s-2", line="Run out of store - interrupting threads"
    )
    rows = safety_net.actions()
    assert [r["kind"] for r in rows] == [
        "out_of_store",
        "oom_score_adj",
        "oom_score_adj",
        "oom_score_adj",
        "gc",
    ]
    assert [r["pid"] for r in rows if r["kind"] == "oom_score_adj"] == [109, 108, 107]
    assert rows[-1]["session_id"] == "old"


def test_f6_record_is_thread_safe():
    def burst(n):
        for i in range(200):
            safety_net.record("oom_score_adj", pid=n * 1000 + i, cls="solver", value=1000)

    threads = [threading.Thread(target=burst, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = safety_net.actions()
    assert len(rows) == safety_net.cap()  # one kind: capped, nothing lost to a race
    assert len({r["pid"] for r in rows}) == len(rows)


def test_f6_a_failing_section_reads_null_and_never_raises(client):
    def broken():
        raise RuntimeError("boom")

    safety_net.register("test_broken_section", broken)
    try:
        net = client.get("/api/v1/memory").json()["safety_net"]
        assert net["test_broken_section"] is None
    finally:
        safety_net._sections.pop("test_broken_section", None)  # pylint: disable=protected-access


def test_f6_an_entry_keeps_its_kind_and_time_over_a_fact_of_the_same_name():
    entry = safety_net.record("gc", kind="spoofed", at=-1.0, session_id="s")
    assert entry["kind"] == "gc" and entry["at"] > 0


# ------------------------------------------------------------------ F3 (L10, oom_score_adj)

ME = os.getpid()  # the server: an ancestor of every process it may rank
GW = 70001  # the gateway JVM
PROVER_A, PROVER_B, SOLVER_PID, BUILD_PID, STRANGER = 70012, 70022, 70032, 70040, 70050
PROCS: Dict[int, Tuple[int, str]] = {  # pid -> (ppid, comm)
    ME: (1, "python"),
    GW: (ME, "java"),
    70010: (GW, "bash_process"),
    70011: (70010, "bash"),
    PROVER_A: (70011, "poly"),
    70020: (GW, "bash_process"),
    70021: (70020, "bash"),
    PROVER_B: (70021, "poly"),
    70030: (GW, "bash_process"),
    70031: (70030, "bash"),
    SOLVER_PID: (70031, "vampire"),
    BUILD_PID: (ME, "isabelle"),
    STRANGER: (1, "poly"),  # not the server's: never written
}


def _stat(pid: int, ppid: int, comm: str, start: int) -> str:
    # after ')': state ppid pgrp session tty tpgid flags, 4 faults, 4 times, prio nice threads
    # itreal starttime: starttime is field [19]
    return f"{pid} ({comm}) S {ppid} {pid} {pid} 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {start} 0 0\n"


@pytest.fixture()
def proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    root = tmp_path / "proc"
    for pid, (ppid, comm) in PROCS.items():
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "stat").write_text(_stat(pid, ppid, comm, 1000 + pid))
        (d / "oom_score_adj").write_text("0\n")
    (root / "self").mkdir()
    (root / "self" / "oom_score_adj").write_text("0\n")  # this OS has the file
    monkeypatch.setattr(procfs, "PROC_ROOT", str(root))
    install(
        monkeypatch, {pid: Proc(ppid, comm, rss=100 * 1024) for pid, (ppid, comm) in PROCS.items()}
    )
    oom_ranking.reset()
    yield root
    oom_ranking.reset()


class _Log:
    def __init__(self) -> None:
        self.lines: List[str] = []

    def warning(self, msg: str, *args: Any) -> None:
        self.lines.append(msg % args)

    def exception(self, msg: str, *args: Any) -> None:
        self.lines.append("EXC " + msg % args)


@pytest.fixture()
def log(monkeypatch: pytest.MonkeyPatch) -> _Log:
    fake = _Log()
    monkeypatch.setattr(oom_ranking, "logger", fake)
    return fake


def _adj(root: Path, pid: int) -> int:
    return int((root / str(pid) / "oom_score_adj").read_text().strip())


def _oom_records() -> List[Tuple[Any, Any]]:
    return [
        (a["cls"], a["value"])
        for a in reversed(safety_net.actions())
        if a["kind"] == "oom_score_adj"
    ]  # no pid since the second fix round (NET3-11)


class _Sess:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)

    def __init__(self, pid: int, leased: bool = False, in_use: bool = False) -> None:
        self.ml_pid, self.leased, self.in_use = pid, leased, in_use


def test_f3_each_class_gets_its_value(proc: Path) -> None:
    assert oom_ranking.rank_session(_Sess(PROVER_A)) and _adj(proc, PROVER_A) == 800
    assert oom_ranking.rank_session(_Sess(PROVER_A, leased=True)) and _adj(proc, PROVER_A) == 500
    assert oom_ranking.rank_session(_Sess(PROVER_A, leased=True, in_use=True))
    assert _adj(proc, PROVER_A) == 300
    assert (
        oom_ranking.mark_build(type("P", (), {"pid": BUILD_PID})()) and _adj(proc, BUILD_PID) == 900
    )
    oom_ranking.rank_gateway_tree(mm.gateway_descendants(GW, [PROVER_A]))
    assert _adj(proc, SOLVER_PID) == 1000
    assert _adj(proc, PROVER_B) == 800  # a prover no session knows yet: no lease known
    assert all(_adj(proc, p) == 0 for p in (70010, 70011, 70021, 70031))  # the plumbing stays
    assert _adj(proc, PROVER_A) == 300  # a known prover is the session's, not the walk's


def test_f3_values_follow_the_session_state_and_each_change_is_recorded_once(proc: Path) -> None:
    s = _Sess(PROVER_A)
    for leased, in_use in [
        (False, False),
        (True, False),
        (True, True),
        (True, True),
        (True, False),
        (False, False),
        (False, False),
    ]:
        s.leased, s.in_use = leased, in_use
        oom_ranking.rank_session(s)
    assert _adj(proc, PROVER_A) == 800
    assert [v for _c, v in _oom_records()] == [800, 500, 300, 500, 800]  # once per change
    assert _oom_records()[2] == ("session_leased_running", 300)


def test_f3_the_gateway_the_server_and_strangers_are_never_written(proc: Path) -> None:
    mgr = SessionManager()  # a pool with no session
    mgr.gateway = type("G", (), {"process": type("P", (), {"pid": GW})()})()
    oom_ranking.rank_pool(mgr)
    assert _adj(proc, GW) == 0 and not oom_ranking.apply(GW, oom_ranking.SOLVER)
    assert not oom_ranking.apply(ME, oom_ranking.SOLVER) and _adj(proc, ME) == 0
    assert not oom_ranking.apply(STRANGER, oom_ranking.SOLVER) and _adj(proc, STRANGER) == 0
    assert not oom_ranking.apply(99999, oom_ranking.SOLVER)  # no such process
    assert _adj(proc, SOLVER_PID) == 1000 and _adj(proc, PROVER_B) == 800  # the sweep ranked them


def test_f3_a_reused_pid_is_a_new_process(proc: Path) -> None:
    assert oom_ranking.rank_session(_Sess(PROVER_A, leased=True))
    (proc / str(PROVER_A) / "stat").write_text(_stat(PROVER_A, 70011, "poly", 5))  # another start
    (proc / str(PROVER_A) / "oom_score_adj").write_text("0\n")
    assert oom_ranking.rank_session(_Sess(PROVER_A, leased=True)) and _adj(proc, PROVER_A) == 500


def test_f3_the_snapshot_and_the_memory_endpoint_show_the_class_table(proc: Path, client) -> None:
    oom_ranking.rank_session(_Sess(PROVER_A, leased=True))
    table = client.get("/api/v1/memory").json()["safety_net"]["oom_score_adj"]
    assert table["values"] == {
        "solver": 1000,
        "build": 900,
        "session_unleased": 800,
        "session_leased_idle": 500,
        "session_leased_running": 300,
    }
    assert table["supported"] is True and table["mode"] == "dynamic"
    assert table["processes"]["session_leased_idle"] == 1


def _kernel(minimum: int, tries: Any = None) -> Any:
    """The kernel's rule for an unprivileged writer: a value below ``oom_score_adj_min`` is
    refused with EACCES, anything else is written (fs/proc/base.c, __set_oom_adj). Each try is
    appended to ``tries``."""
    real = procfs.write_oom_score_adj

    def write(pid: int, value: int) -> Any:
        if tries is not None:
            tries.append((pid, value))
        return "denied" if value < minimum else real(pid, value)

    return write


def test_f3_a_refused_lowering_switches_to_raise_only(
    proc: Path, log: _Log, monkeypatch: pytest.MonkeyPatch
) -> None:
    tries: List[Tuple[int, int]] = []
    monkeypatch.setattr(procfs, "write_oom_score_adj", _kernel(600, tries))  # OOMScoreAdjust=600
    s = _Sess(PROVER_A)
    assert oom_ranking.rank_session(s) and _adj(proc, PROVER_A) == 800
    s.leased = True
    assert not oom_ranking.rank_session(s)  # 500 is below the minimum: refused
    assert _adj(proc, PROVER_A) == 800 and oom_ranking.table()["mode"] == "raise_only"
    s.in_use = True
    assert not oom_ranking.rank_session(s) and _adj(proc, PROVER_A) == 800
    assert tries == [(PROVER_A, 800), (PROVER_A, 500)]  # a lowering is never tried again
    assert oom_ranking.mark_build(BUILD_PID) and _adj(proc, BUILD_PID) == 900  # raising works
    assert oom_ranking.apply(SOLVER_PID, oom_ranking.SOLVER) and _adj(proc, SOLVER_PID) == 1000
    assert len([line for line in log.lines if "only raised" in line]) == 1
    (refused,) = [a for a in safety_net.actions() if a["kind"] == "oom_score_adj_refused"]
    assert (refused["value"], refused["current"], refused["mode"]) == (500, 800, "raise_only")


def test_f3_a_new_process_above_its_class_keeps_its_value(
    proc: Path, log: _Log, monkeypatch: pytest.MonkeyPatch
) -> None:
    (proc / str(PROVER_A) / "oom_score_adj").write_text("900\n")  # inherited, minimum 900
    monkeypatch.setattr(procfs, "write_oom_score_adj", _kernel(900))
    assert not oom_ranking.rank_session(_Sess(PROVER_A))
    assert _adj(proc, PROVER_A) == 900 and oom_ranking.table()["mode"] == "raise_only"
    assert oom_ranking.apply(PROVER_A, oom_ranking.SOLVER) and _adj(proc, PROVER_A) == 1000


def test_f3_a_failed_write_logs_once_and_never_raises(
    proc: Path, log: _Log, monkeypatch: pytest.MonkeyPatch
) -> None:
    # denied, and not a lowering: the kernel's EACCES as ``open`` raises it (a file mode would
    # not stop root, which the container's test run is)
    target = str(proc / str(PROVER_A) / "oom_score_adj")
    real_open = open

    def denied_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if str(path) == target and "w" in mode:
            raise PermissionError(13, "Permission denied", target)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(procfs, "open", denied_open, raising=False)
    for _ in range(3):
        assert not oom_ranking.rank_session(_Sess(PROVER_A))
    monkeypatch.delattr(procfs, "open")
    assert _adj(proc, PROVER_A) == 0 and oom_ranking.table()["mode"] == "dynamic"
    assert len([line for line in log.lines if "permission denied" in line]) == 1
    monkeypatch.setattr(procfs, "write_oom_score_adj", lambda *_a: "oserror:5")
    for _ in range(3):
        assert not oom_ranking.apply(PROVER_B, oom_ranking.SESSION_UNLEASED)
    assert len([line for line in log.lines if "oserror:5" in line]) == 1

    def boom(_pid: int) -> int:
        raise RuntimeError("broken /proc")

    monkeypatch.setattr(procfs, "read_starttime", boom)
    for _ in range(3):
        assert not oom_ranking.apply(SOLVER_PID, oom_ranking.SOLVER)
        oom_ranking.rank_pool(SessionManager())  # a pool with nothing: never raises
    assert len([line for line in log.lines if line.startswith("EXC")]) == 1
    assert not [a for a in safety_net.actions() if a["kind"] == "oom_score_adj"]


@pytest.mark.parametrize("what", ["no proc", "no oom_score_adj"])
def test_f3_another_os_is_a_logged_no_op(
    tmp_path: Path, log: _Log, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    root = tmp_path / "proc"
    if what == "no oom_score_adj":  # a /proc without the file (an old or foreign kernel)
        (root / str(PROVER_A)).mkdir(parents=True)
        (root / str(PROVER_A) / "stat").write_text(_stat(PROVER_A, ME, "poly", 7))
    monkeypatch.setattr(procfs, "PROC_ROOT", str(root))
    oom_ranking.reset()
    for _ in range(3):
        assert not oom_ranking.rank_session(_Sess(PROVER_A, leased=True))
        assert not oom_ranking.mark_build(PROVER_A)
        oom_ranking.rank_pool(SessionManager())
    assert not (root / str(PROVER_A) / "oom_score_adj").exists()
    assert len([line for line in log.lines if "not available" in line]) == 1
    assert oom_ranking.table()["supported"] is False and not safety_net.actions()
    oom_ranking.reset()


def _manager_with_prover() -> Tuple[SessionManager, Any]:
    sm = SessionManager()
    sm.memory_management_enabled = False
    sess = tir._session(sm)  # pylint: disable=protected-access
    sess.prover.record_pid(str(PROVER_A))  # the prover first seen: unleased
    return sm, sess


def test_f3_hooks_rank_a_session_at_each_state_change(proc: Path) -> None:
    async def go() -> List[int]:
        sm, sess = _manager_with_prover()
        seen = [_adj(proc, PROVER_A)]  # first seen, no lease: 800
        _s, _reused, lease = await sm.acquire_session(theories=["Main"], field="HOL")
        seen.append(_adj(proc, PROVER_A))  # leased, idle: 500
        during = await session_ops.run_op(sess, lambda: _adj(proc, PROVER_A), wait_s=1.0)
        seen += [during, _adj(proc, PROVER_A)]  # an operation runs: 300; it ended: 500
        sm.release_session(sess.session_id, lease)
        seen.append(_adj(proc, PROVER_A))  # released: 800
        return seen

    assert asyncio.run(go()) == [800, 500, 300, 500, 800]


def test_f3_the_sweep_ranks_the_pool(proc: Path) -> None:
    async def go() -> None:
        sm, sess = _manager_with_prover()
        sm.gateway = type("G", (), {"process": type("P", (), {"pid": GW})()})()
        sm.gateway_life.alive = lambda: True  # type: ignore[method-assign]
        sm.reaper.reap_orphan_backends = lambda: None  # type: ignore[method-assign]
        (proc / str(PROVER_A) / "oom_score_adj").write_text("0\n")  # as if never ranked
        oom_ranking.reset()
        sess.acquire_lease("lease-x")
        await sm.sweep.cleanup_once()

    asyncio.run(go())
    assert _adj(proc, PROVER_A) == 500 and _adj(proc, PROVER_B) == 800
    assert _adj(proc, SOLVER_PID) == 1000 and _adj(proc, GW) == 0


def test_f3_builds_are_marked_when_they_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from server.app.bigstep.build_verify import BuildVerifier  # pylint: disable=import-outside-toplevel
    from server.app.heaps.heap_pool import HeapPool  # pylint: disable=import-outside-toplevel

    marked: List[int] = []
    monkeypatch.setattr(oom_ranking, "mark_build", lambda p: marked.append(p.pid))

    class _Proc:
        returncode, pid = 0, 4321

        async def communicate(self) -> Any:
            return b"Build OK\n", b""

    async def fake(*_a: Any, **_k: Any) -> _Proc:
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    asyncio.run(
        v.verify(
            theory_name="T",
            theory_text="theory T imports Main begin\nend\n",
            dependencies=["Main"],
            field="HOL",
            timeout=60,
        )
    )
    assert marked == [4321]
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "Bar.thy").write_text("theory Bar imports Main begin\nlemma b: True by simp\nend\n")
    pool = HeapPool(state_dir=str(tmp_path / "state"), allowed_roots=[str(tmp_path)])
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1", built_by="alpha"))
    assert marked == [4321, 4321]


def test_f3_solvers_are_ranked_by_the_sledgehammer_sampler(proc: Path) -> None:
    mgr = SessionManager()
    mgr.gateway = type("G", (), {"process": type("P", (), {"pid": GW})()})()
    mgr._lru = {"a": _Sess(PROVER_A, leased=True, in_use=True)}  # pylint: disable=protected-access
    mgr._lock = threading.Lock()  # pylint: disable=protected-access
    assert mgr.atp.sample_sledgehammer_rss() == 100 * 1024  # the solver's RSS, as before
    assert _adj(proc, SOLVER_PID) == 1000 and _adj(proc, 70031) == 0


def test_the_sampler_leaves_the_pools_known_provers_to_their_sessions_rank(proc: Path) -> None:
    """The ATP sample walks the gateway's tree without the provers the pool knows
    (``SessionManager.prover_pids``): a leased session's prover keeps its session's value, and only
    a prover no session knows gets the no-lease value with the solvers'."""
    mgr = SessionManager()
    mgr.gateway = type("G", (), {"process": type("P", (), {"pid": GW})()})()
    held = _Sess(PROVER_A, leased=True)
    mgr._lru = {"a": held}  # pylint: disable=protected-access
    mgr._lock = threading.Lock()  # pylint: disable=protected-access
    oom_ranking.rank_session(held)  # leased and idle: 500
    leased_value = _adj(proc, PROVER_A)
    assert mgr.prover_pids() == [PROVER_A]
    assert mgr.atp.sample_sledgehammer_rss() == 100 * 1024
    assert _adj(proc, PROVER_A) == leased_value == 500  # left out of the walk: not 800
    assert _adj(proc, PROVER_B) == 800 and _adj(proc, SOLVER_PID) == 1000
