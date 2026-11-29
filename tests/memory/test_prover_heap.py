"""The memory round (design (B), sub-decision ④, owner 2026-11-25: "a"): every session's heap
from its start, as Isabelle reports it. The ZhichengHui fork's ``Heap_Watch`` (fork ``92c15b0``)
keeps the latest post of Isabelle's ``Session.runtime_statistics`` per session (heap and GC
figures, every 0.5 s, no prover worker, while commands run); the prover's pid is asked once at its
start (an IPS protocol command, answered as Isabelle's ``print_operations`` is), so its RSS is read
from ``/proc`` from the start too. The overlay probe (``mem_stats``) and its interval are gone.
``docs/MEMORY.md``, "Per-prover heaps"."""

from __future__ import annotations

import asyncio
import concurrent.futures
import importlib
import time
import uuid
from pathlib import Path
from typing import Any, List

import pytest

from server.app.gateway import repl_backend_gateway
from server.app.memory import memory_plan
from server.app.smallstep.session import SessionStatus

from tests.ml_harness.ml_template import ml_files


ROOT = Path(__file__).resolve().parents[2]


MB = 1024 * 1024


HEAP = "age_ms=200\nsize_heap=524288000\nsize_heap_free_last_GC=1048576\nfull_GCs=3\npartial_GCs=40"


class _Raw:
    def __init__(self, pid: str = "4242", heap: str = HEAP) -> None:
        self.pid, self.heap, self.calls = pid, heap, []  # type: ignore[var-annotated]

    def ml_pid(self) -> str:
        self.calls.append("ml_pid")
        return self.pid

    def ml_heap(self) -> str:
        self.calls.append("ml_heap")
        return self.heap

    def exit(self) -> None:
        return None


class _Backend:
    def __init__(self, raw: Any) -> None:
        self.raw = raw

    def submit(self, fn: Any) -> Any:
        fut: Any = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001
            fut.set_exception(e)
        return fut

    def close(self) -> None:
        return None


def _session(raw: Any) -> Any:
    from server.app.sessions.session_class import MemoryAwareSession  # noqa: PLC0415

    return MemoryAwareSession(
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(raw),
        task_group="default",
    )


def test_a_session_has_its_heap_from_the_stream_with_no_theory_begun():
    s = _session(_Raw())
    now = time.time()
    assert s.prover.read_memory(now) is True
    assert s.prover.heap_bytes == 524288000 and s.prover.heap_mb == 500.0
    assert s.prover.ml_heap["full_GCs"] == 3 and "age_ms" not in s.prover.ml_heap
    assert abs(s.prover.heap_sampled_at - (now - 0.2)) < 1e-6  # the post's own time
    assert s.prover.ml_pid == 4242


def test_the_pid_is_read_once_and_again_only_for_a_new_prover():
    raw = _Raw()
    s = _session(raw)
    s.prover.read_memory()
    s.prover.read_memory()
    assert raw.calls.count("ml_pid") == 1 and raw.calls.count("ml_heap") == 2
    s.prover.forget()  # a reset started a new prover
    assert s.prover.ml_pid is None and s.prover.heap_bytes is None
    raw.pid = "5151"
    s.prover.read_memory()
    assert s.prover.ml_pid == 5151 and raw.calls.count("ml_pid") == 2


def test_no_heap_posted_yet_is_no_sample():
    s = _session(_Raw(heap=""))
    assert (
        s.prover.read_memory() is False
        and s.prover.heap_bytes is None
        and s.prover.mem_sampled_at == 0.0
    )


def test_the_overlay_probe_is_gone():
    stub = repl_backend_gateway.ReplBackend
    assert not hasattr(stub, "mem_stats")
    assert hasattr(stub, "ml_heap") and hasattr(stub, "ml_pid")
    from server.app.core.config import Memory  # noqa: PLC0415

    assert not hasattr(Memory, "PROBE_MIN_INTERVAL_S")
    from server.app.memory import session_memory  # noqa: PLC0415

    for name in ("maybe_probe_mem", "record_mem_stats"):
        assert not hasattr(session_memory.ProverMemory, name), name
    assert not hasattr(session_memory, "probe_memory")
    ml = "\n".join(f.read_text() for f in ml_files())  # every ML file a session loads
    assert 'isabelle_pool_server_mem"' not in ml and "mem_stats" not in ml
    probes = (ROOT / "server/repl/src/main/scala/repl/queries/backend_probes.scala").read_text()
    assert "mem_stats" not in probes
    from server.app.api.v1.routes import memory as memory_route  # noqa: PLC0415

    assert "mem_probe_error" not in memory_route._SESSION_FIELDS


def test_the_pid_protocol_command_is_the_one_heap_watch_sends():
    ml = (ROOT / "server/repl/src/ml/IPS_Prover_Pid.ML").read_text()
    scala = (ROOT / "server/repl/src/main/scala/repl/memory/heap_watch.scala").read_text()
    for word in ("isabelle_pool_server.ml_pid", "isabelle_pool_server_ml_pid"):
        assert word in ml and word in scala, word
    assert "runtime_statistics" in scala and "init_protocol_handler" in scala
    assert (
        "src/main/scala/repl/memory/heap_watch.scala"
        in (ROOT / "server/repl/etc/build.props").read_text()
    )
    manager = (ROOT / "server/repl/src/main/scala/repl/prover/session_manager.scala").read_text()
    assert "Heap_Watch.attach(session)" in manager and "Heap_Watch.ask_pid(" in manager


def test_a_create_reads_the_pid_and_the_heap_at_once():
    from tests.memory.test_memory_plan import _manager  # noqa: PLC0415

    sm = _manager({"mb": 1000.0})
    raw = _Raw()
    sm.gateway.get_repl_backend_tagged = lambda tag, *a: raw  # type: ignore[method-assign]

    async def go() -> Any:
        return await sm._create_session(["Main"], "HOL", lease_id="L1")  # pylint: disable=protected-access

    s = asyncio.run(go())
    assert s.prover.ml_pid == 4242 and s.prover.heap_mb == 500.0
    rows = [
        r
        for r in sm.memory_policy.memory_facts(sm.memory.read())["leased"]
        if r["session_id"] == str(s.session_id)
    ]
    assert rows and rows[0]["heap_mb"] == 500.0


def test_the_sweep_reads_every_idle_sessions_heap():
    from server.app.sessions.session_manager import SessionManager  # noqa: PLC0415

    sm = SessionManager()
    a, b = _session(_Raw(heap="age_ms=0\nsize_heap=104857600")), _session(_Raw(pid=""))
    for s in (a, b):
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    sm.memory_policy.sample_sessions_rss()
    assert a.prover.heap_mb == 100.0 and b.prover.heap_mb == 500.0


def test_the_relief_sizes_a_session_by_rss_else_its_heap():
    s = _session(_Raw(pid=""))
    s.prover.read_memory()
    assert s.prover.rss_bytes is None and memory_plan.size_bytes(s) == 524288000
    s.prover.set_rss(700 * MB)
    assert memory_plan.size_bytes(s) == 700 * MB


def test_a_create_reads_its_provers_rss_at_once(tmp_path, monkeypatch):
    from server.app.core import procfs  # noqa: PLC0415
    from tests.fakes.processes import Proc, install  # noqa: PLC0415
    from tests.memory.test_session_memory import _full_stat  # noqa: PLC0415
    from tests.memory.test_memory_plan import _manager  # noqa: PLC0415

    root = tmp_path / "proc" / "4242"
    root.mkdir(parents=True)
    (root / "stat").write_text(_full_stat(4242, 1))
    monkeypatch.setattr(procfs, "PROC_ROOT", str(tmp_path / "proc"))
    install(monkeypatch, {4242: Proc(1, "poly", rss=716800 * 1024)})
    sm = _manager({"mb": 1000.0})
    sm.gateway.get_repl_backend_tagged = lambda tag, *a: _Raw()  # type: ignore[method-assign]

    async def go() -> Any:
        return await sm._create_session(["Main"], "HOL", lease_id="L1")  # pylint: disable=protected-access

    s = asyncio.run(go())
    assert s.prover.rss_mb == 700.0


def test_a_create_ranks_its_prover_once_its_lease_is_attached(monkeypatch):
    """The pid is known at the create, before the lease is attached: the last ranking of the
    create sees the session leased (500), not unleased (800)."""
    from server.app.memory import oom_ranking  # noqa: PLC0415
    from tests.memory.test_memory_plan import _manager  # noqa: PLC0415

    seen: List[Any] = []
    monkeypatch.setattr(
        oom_ranking, "rank_session", lambda s: seen.append(oom_ranking.session_class(s)) or True
    )
    sm = _manager({"mb": 1000.0})
    sm.gateway.get_repl_backend_tagged = lambda tag, *a: _Raw()  # type: ignore[method-assign]

    async def go() -> Any:
        return await sm._create_session(["Main"], "HOL", lease_id="L1")  # pylint: disable=protected-access

    asyncio.run(go())
    assert seen and seen[-1] == "session_leased_idle", seen


# Kept memory rules whose only tests went with removed mechanisms.
#
# - Shutdown cancels the background sweep: a server stop does not wait for the sweep's loop.
# - A closed session's prover is not read: a memory answer for a discarded session does not wait on
#   a closed backend (``session_memory.read_memory``).
# - A session leased between the relief's choice and its close is kept: ``memory_plan.close_one``
#   checks the lease and the operation again under the pool's lock, where ``acquire`` leases, so a
#   leased session is never closed for memory.


def test_a_closed_sessions_prover_is_not_read() -> None:
    raw = _Raw()
    s = _session(raw)
    s.status = SessionStatus.CLOSED
    assert s.prover.read_memory() is False
    assert raw.calls == []
