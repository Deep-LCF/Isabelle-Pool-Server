"""The memory monitor's reading (``memory/memory_monitor.py``): the cgroup v2 and v1 sources, the
host's meminfo when there is no cgroup, the reclaimable cache left out, the tiers and the cached
snapshot."""

from __future__ import annotations

from pathlib import Path

import pytest

from server.app.core import process_tree, procfs
from server.app.memory import memory_monitor as mm

from tests.fakes.processes import Proc, install


# Tests for the Phase 2/3 audit fixes (server code audit, internal working notes).
#
# Covers the pieces testable without a running Isabelle backend:
# - A3: base SessionError handler preserves the error detail (HTTP 500 + message)
# - A6: MemoryMonitor subtracts reclaimable inactive_file page cache
# - A7: a concurrently-closed backend surfaces as SessionNotFound (404), not a 500
# - A8: empty verify_chunk chunks are rejected at the schema (422)
# - B2: MCP pool keys connection state by the session object, weakly

# ---------------------------------------------------------------- A6: memory gate


def test_memory_monitor_subtracts_inactive_file(tmp_path, monkeypatch):
    current = tmp_path / "memory.current"
    stat = tmp_path / "memory.stat"
    limit = tmp_path / "memory.max"
    current.write_text(str(8 * 1024**3))          # 8 GiB charged
    stat.write_text("anon 1024\ninactive_file 2147483648\nactive_file 99\n")  # 2 GiB cache
    limit.write_text(str(16 * 1024**3))

    monkeypatch.setattr(mm, "_CG_V2_CURRENT", str(current))
    monkeypatch.setattr(mm, "_CG_V2_STAT", str(stat))
    monkeypatch.setattr(mm, "_CG_V2_MAX", str(limit))
    monkeypatch.setattr(mm, "_CG_V1_USAGE", str(tmp_path / "absent"))
    monkeypatch.setattr(mm, "_CG_V1_STAT", str(tmp_path / "absent"))

    snap = mm.MemoryMonitor().read()
    assert snap.used_bytes == 6 * 1024**3  # 8 GiB - 2 GiB reclaimable cache
    assert snap.limit_bytes == 16 * 1024**3


def test_memory_monitor_missing_stat_degrades_gracefully(tmp_path, monkeypatch):
    current = tmp_path / "memory.current"
    current.write_text("1000")
    monkeypatch.setattr(mm, "_CG_V2_CURRENT", str(current))
    monkeypatch.setattr(mm, "_CG_V2_STAT", str(tmp_path / "absent"))
    monkeypatch.setattr(mm, "_CG_V1_STAT", str(tmp_path / "absent"))
    monkeypatch.setattr(mm, "_CG_V1_USAGE", str(tmp_path / "absent"))
    assert mm.MemoryMonitor()._read_used() == 1000


# MemoryMonitor `used` sources (batch 1 of the memory-awareness plan, item 1.1).
#
# Before this fix, a host without cgroup memory files (native Linux installs,
# cgroup v2 service slices, macOS) made ``_read_used()`` return 0, so the
# admission gate silently never fired while the docs promised one. The monitor
# now falls back to ``/proc/meminfo`` (MemTotal - MemAvailable) and reports where
# the figure came from in ``MemorySnapshot.source``.

GIB = 1024**3


def _absent_all(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in (
        "_CG_V2_CURRENT",
        "_CG_V2_MAX",
        "_CG_V2_STAT",
        "_CG_V1_USAGE",
        "_CG_V1_LIMIT",
        "_CG_V1_STAT",
    ):
        monkeypatch.setattr(mm, name, str(tmp_path / f"absent-{name}"))
    monkeypatch.setattr(procfs, "MEMINFO", str(tmp_path / "absent-meminfo"))


def _meminfo(tmp_path: Path, total_kb: int, available_kb: int) -> Path:
    path = tmp_path / "meminfo"
    path.write_text(
        f"MemTotal:       {total_kb} kB\n"
        f"MemFree:        {available_kb // 2} kB\n"
        f"MemAvailable:   {available_kb} kB\n"
        "Buffers:        1 kB\n"
    )
    return path


def test_cgroup_v2_source(tmp_path, monkeypatch):
    _absent_all(monkeypatch, tmp_path)
    (tmp_path / "current").write_text(str(4 * GIB))
    (tmp_path / "max").write_text(str(16 * GIB))
    monkeypatch.setattr(mm, "_CG_V2_CURRENT", str(tmp_path / "current"))
    monkeypatch.setattr(mm, "_CG_V2_MAX", str(tmp_path / "max"))
    snap = mm.MemoryMonitor().read()
    assert snap.used_bytes == 4 * GIB
    assert snap.limit_bytes == 16 * GIB
    assert snap.source == mm.SOURCE_CGROUP_V2


def test_cgroup_v1_source(tmp_path, monkeypatch):
    _absent_all(monkeypatch, tmp_path)
    (tmp_path / "usage").write_text(str(3 * GIB))
    (tmp_path / "limit").write_text(str(12 * GIB))
    monkeypatch.setattr(mm, "_CG_V1_USAGE", str(tmp_path / "usage"))
    monkeypatch.setattr(mm, "_CG_V1_LIMIT", str(tmp_path / "limit"))
    snap = mm.MemoryMonitor().read()
    assert snap.used_bytes == 3 * GIB
    assert snap.limit_bytes == 12 * GIB
    assert snap.source == mm.SOURCE_CGROUP_V1


def test_host_meminfo_fallback_when_no_cgroup(tmp_path, monkeypatch):
    """No cgroup files: used = MemTotal - MemAvailable, limit = MemTotal."""
    _absent_all(monkeypatch, tmp_path)
    total_kb, avail_kb = 32 * 1024 * 1024, 20 * 1024 * 1024  # 32 GiB / 20 GiB
    monkeypatch.setattr(
        procfs, "MEMINFO", str(_meminfo(tmp_path, total_kb, avail_kb))
    )
    snap = mm.MemoryMonitor().read()
    assert snap.used_bytes == (total_kb - avail_kb) * 1024
    assert snap.limit_bytes == total_kb * 1024
    assert snap.source == mm.SOURCE_HOST
    assert 0 < snap.pressure_pct < 100


def test_host_fallback_can_trip_the_gate(tmp_path, monkeypatch):
    """The whole point: a nearly-full native host must NOT admit."""
    _absent_all(monkeypatch, tmp_path)
    total_kb = 16 * 1024 * 1024
    monkeypatch.setattr(
        procfs, "MEMINFO", str(_meminfo(tmp_path, total_kb, 100 * 1024))
    )  # 100 MiB available
    monitor = mm.MemoryMonitor()
    assert monitor.can_admit() is False
    assert monitor.last_source == mm.SOURCE_HOST


def test_nothing_readable_degrades_to_fallback(tmp_path, monkeypatch):
    _absent_all(monkeypatch, tmp_path)
    monitor = mm.MemoryMonitor()
    snap = monitor.read()
    assert snap.used_bytes == 0
    assert snap.limit_bytes == monitor.fallback_limit_bytes
    assert snap.source == mm.SOURCE_FALLBACK
    assert monitor.can_admit(snap) is True  # inert gate (startup warns about it)


def test_meminfo_missing_available_field_is_not_host_source(tmp_path, monkeypatch):
    _absent_all(monkeypatch, tmp_path)
    path = tmp_path / "meminfo"
    path.write_text(
        "MemTotal:  1000 kB\nMemFree:   10 kB\n"
    )  # old kernels: no MemAvailable
    monkeypatch.setattr(procfs, "MEMINFO", str(path))
    snap = mm.MemoryMonitor().read()
    assert snap.source == mm.SOURCE_FALLBACK
    assert snap.used_bytes == 0
    assert snap.limit_bytes == 1000 * 1024  # MemTotal is still a usable limit


def test_status_dict_reports_source(tmp_path, monkeypatch):
    _absent_all(monkeypatch, tmp_path)
    status = mm.MemoryMonitor().status_dict()
    assert status["memory_source"] == mm.SOURCE_FALLBACK
    assert set(status) >= {
        "memory_used_mb",
        "memory_limit_mb",
        "memory_available_mb",
        "memory_pressure_pct",
    }


# ------------------------------------------------- tiers + process attribution


def test_rss_of_one_process(monkeypatch):
    install(monkeypatch, {41: Proc(1, "poly", rss=2048 * 1024)})
    assert process_tree.rss(41) == 2048 * 1024
    assert process_tree.rss(42) is None  # not in the table


def test_rss_tree_sums_descendants_and_flags_dead_roots(monkeypatch):
    install(monkeypatch, {
        1: Proc(0, "init", rss=100 * 1024),
        10: Proc(1, "poly", rss=1000 * 1024),  # session A
        11: Proc(10, "bash", rss=300 * 1024),  # sledgehammer wrapper under A
        12: Proc(11, "eprover (x)", rss=500 * 1024),  # ATP under the wrapper
        20: Proc(1, "poly", rss=2000 * 1024),  # session B, no children
        30: Proc(1, "java", rss=700 * 1024),  # unrelated
        40: Proc(1, "poly", status="zombie"),  # an ended prover not yet collected
    })
    out = mm.rss_tree([10, 20, 40, 99])
    assert out[10] == (1000 + 300 + 500) * 1024
    assert out[20] == 2000 * 1024
    assert out[40] == 0  # still listed: not the prover-died signal
    assert out[99] is None  # gone: the prover-died signal
    assert mm.rss_tree([]) == {}


def _snap(used_mb, limit_mb):
    return mm.MemorySnapshot(
        used_bytes=int(used_mb * 1024**2), limit_bytes=int(limit_mb * 1024**2)
    )


def test_state_tiers():
    monitor = mm.MemoryMonitor()
    monitor.pressure_threshold = 85.0
    monitor.warning_threshold = 70.0
    monitor.min_available_bytes = 512 * 1024**2
    assert monitor.state_for(_snap(1000, 10000)) == mm.STATE_OK
    assert monitor.state_for(_snap(7500, 10000)) == mm.STATE_WARNING
    assert monitor.state_for(_snap(9000, 10000)) == mm.STATE_CRITICAL  # over 85 %
    assert (
        monitor.state_for(_snap(9600, 10000)) == mm.STATE_CRITICAL
    )  # < 512 MB available


def test_read_caches_snapshot_and_state(tmp_path, monkeypatch):
    _absent_all(monkeypatch, tmp_path)
    (tmp_path / "current").write_text(str(9 * GIB))
    (tmp_path / "max").write_text(str(10 * GIB))
    monkeypatch.setattr(mm, "_CG_V2_CURRENT", str(tmp_path / "current"))
    monkeypatch.setattr(mm, "_CG_V2_MAX", str(tmp_path / "max"))
    monitor = mm.MemoryMonitor()
    assert monitor.last_state == mm.STATE_UNKNOWN
    snap = monitor.read()
    assert monitor.last_snapshot is snap
    assert monitor.last_state == mm.STATE_CRITICAL
    assert monitor.status_dict(snap)["memory_state"] == mm.STATE_CRITICAL
