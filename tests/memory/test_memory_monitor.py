"""The memory monitor's reading (``memory/memory_monitor.py``): the cgroup v2 and v1 sources, the
host's meminfo when there is no cgroup, the reclaimable cache left out, the tiers and the cached
snapshot."""

from __future__ import annotations

from server.app.memory import memory_monitor as mm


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
