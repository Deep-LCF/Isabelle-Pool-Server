"""evaluation/scripts/call_timing.py: transcript matching and the split of a call into parts."""
from __future__ import annotations

import json

from evaluation.scripts.call_timing import main, match_transcript, parts_of, transcript_calls


def _row(ts: str, content: list) -> dict:
    return {"timestamp": ts, "message": {"content": content}}


def _write(path, rows) -> str:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def test_transcript_calls_and_matching(tmp_path):
    t = _write(tmp_path / "t.jsonl", [
        _row("2026-12-12T10:00:00.000Z", [{"type": "tool_use", "id": "u1",
             "name": "mcp__isabelle-pool-server__isabelle_goal", "input": {"line": 3}}]),
        _row("2026-12-12T10:00:00.500Z", [{"type": "tool_result", "tool_use_id": "u1"}]),
        _row("2026-12-12T10:00:01.000Z", [{"type": "tool_use", "id": "u2", "name": "Bash"}]),
        _row("2026-12-12T10:00:02.000Z", [{"type": "tool_result", "tool_use_id": "u2"}]),
        _row("2026-12-12T10:00:03.000Z", [{"type": "tool_use", "id": "u3",
             "name": "mcp__isabelle-pool-server__isabelle_goal", "input": {"line": 5}}]),
        _row("2026-12-12T10:00:03.200Z", [{"type": "tool_result", "tool_use_id": "u3"}]),
    ])
    calls = transcript_calls(t)
    assert [c["tool"] for c in calls] == ["isabelle_goal", "isabelle_goal"]  # Bash left out
    base = calls[0]["start"]
    mcp = [{"tool": "isabelle_goal", "ts": base + 3.01, "total_ms": 150.0},
           {"tool": "isabelle_goal", "ts": base + 0.01, "total_ms": 400.0}]
    assert match_transcript(calls, mcp) == 0
    first = next(r for r in mcp if r["total_ms"] == 400.0)
    second = next(r for r in mcp if r["total_ms"] == 150.0)
    assert round(first["agent_wait"]) == 500 and round(second["agent_wait"]) == 200
    assert round(parts_of(first, {})["harness"]) == 100


def test_parts_from_mcp_and_server_records():
    rec = {"total_ms": 100.0, "requests": [
        {"request_id": "a", "rtt_ms": 60.0, "server_ms": 50.0},
        {"request_id": "b", "rtt_ms": 30.0, "server_ms": 25.0},
    ]}
    server = {"a": {"total_ms": 50.0, "worker_wait_ms": 5.0, "worker_ms": 40.0},
              "b": {"total_ms": 25.0, "worker_ms": 10.0, "slot_wait_ms": 12.0}}
    p = parts_of(rec, server)
    assert p["mcp_local"] == 10.0 and p["network"] == 15.0 and p["server"] == 75.0
    assert p["worker_wait"] == 5.0 and p["worker"] == 50.0 and p["slot_wait"] == 12.0
    assert p["server_other"] == 8.0
    assert "harness" not in p  # no transcript


def test_main_runs_on_logs(tmp_path, capsys):
    mcp = _write(tmp_path / "m.jsonl", [{"ts": 1.0, "client_id": "a", "call_id": "c1",
                                         "tool": "isabelle_open", "total_ms": 20.0,
                                         "requests": [{"request_id": "r1", "rtt_ms": 15.0}]}])
    srv = _write(tmp_path / "s.jsonl", [{"request_id": "r1", "total_ms": 12.0, "worker_ms": 10.0}])
    assert main(["--mcp-log", mcp, "--server-log", srv, "--json", str(tmp_path / "o.json")]) == 0
    out = capsys.readouterr().out
    assert "joined to server log: 1" in out and "isabelle_open" in out
    assert json.loads((tmp_path / "o.json").read_text())["summary"]["ALL"]["calls"] == 1
