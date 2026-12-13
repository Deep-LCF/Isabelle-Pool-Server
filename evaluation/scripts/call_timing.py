"""Split the time of each IPS tool call into its parts, from up to three logs.

Usage:
    python call_timing.py --mcp-log mcp-calls.jsonl --server-log requests.jsonl \
        [--transcript transcript.jsonl] [--client-id ID] [--calls] [--json OUT]

Inputs:
  --mcp-log     ISABELLE_MCP_CALL_LOG of the MCP server(s): one line per tool call, with the HTTP
                requests it made (mcp_servers/common/call_log.py). Several agents may share one file.
  --server-log  ISABELLE_SERVER_REQUEST_LOG of the Pool Server (server/app/core/request_timing.py);
                rotated files (requests.jsonl.1, ...) may be given too.
  --transcript  Claude Code transcript of ONE agent (optional; then give --client-id of its MCP).
                Its tool_use -> tool_result time is what the agent waited.

Parts of one call (ms):
  agent_wait    transcript: tool_use row -> tool_result row          (needs --transcript)
  harness       agent_wait - mcp_total: Claude Code + MCP stdio transport
  mcp_total     the MCP tool function, guard included
  mcp_local     mcp_total - sum of HTTP round trips: MCP-side work (file reads, polling sleeps)
  network       sum of (round trip - server total): HTTP + network between MCP and server
  server        sum of server totals of the call's requests, of which
    worker_wait   wall time some job waited for a free worker thread (server busy elsewhere)
    worker        wall time some backend job (Py4J -> Isabelle) ran (overlapping jobs once)
    slot_wait     waiting for a sledgehammer slot
    server_other  server - worker_wait - worker - slot_wait (async waits, FastAPI); can be
                  slightly negative when one job waits while another of the request runs

Server records are joined to MCP records by request id; transcript calls to MCP records by tool
name in time order. Prints a per-tool summary (count, sum and median of each part) and, with
--calls, one line per call.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

PARTS = ["agent_wait", "harness", "mcp_total", "mcp_local", "network", "server",
         "worker_wait", "worker", "slot_wait", "server_other"]
_MCP_PREFIX = "mcp__"


def read_jsonl(paths: Iterable[str]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
    return rows


def _ts(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def transcript_calls(path: str) -> List[Dict[str, Any]]:
    """IPS tool calls of a Claude Code transcript: tool (bare name), start and end (Unix s)."""
    uses: Dict[str, Dict[str, Any]] = {}
    calls: List[Dict[str, Any]] = []
    for row in read_jsonl([path]):
        msg = row.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name", "").startswith(_MCP_PREFIX):
                name = block["name"].split("__", 2)[-1]
                if name.startswith("isabelle_"):
                    uses[block["id"]] = {"tool": name, "start": _ts(row.get("timestamp")),
                                         "input": block.get("input", {})}
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in uses:
                call = uses.pop(block["tool_use_id"])
                call["end"] = _ts(row.get("timestamp"))
                calls.append(call)
    return sorted(calls, key=lambda c: c["start"] or 0)


def match_transcript(calls: List[Dict[str, Any]], mcp: List[Dict[str, Any]], slack_s: float = 2.0):
    """Give each MCP record the agent_wait of the transcript call it answers: same tool, the MCP
    call started inside the transcript call's window; the earliest unmatched record wins."""
    free = sorted(mcp, key=lambda r: r["ts"])
    unmatched = 0
    for call in calls:
        if call["start"] is None or call["end"] is None:
            continue
        for rec in free:
            if (not rec.get("_matched") and rec["tool"] == call["tool"]
                    and call["start"] - slack_s <= rec["ts"] <= call["end"] + slack_s):
                rec["_matched"] = True
                rec["agent_wait"] = (call["end"] - call["start"]) * 1000
                break
        else:
            unmatched += 1
    return unmatched


def parts_of(rec: Dict[str, Any], server_by_id: Dict[str, Dict[str, Any]]) -> Dict[str, float]:
    out: Dict[str, float] = {"mcp_total": rec["total_ms"]}
    rtt = server = net = 0.0
    sw = {"worker_wait": 0.0, "worker": 0.0, "slot_wait": 0.0}
    for req in rec.get("requests", []):
        rtt += req.get("rtt_ms", 0.0)
        srv = server_by_id.get(req.get("request_id", ""))
        s_ms = srv["total_ms"] if srv else req.get("server_ms")
        if s_ms is not None:
            server += s_ms
            net += req.get("rtt_ms", 0.0) - s_ms
        if srv:
            sw["worker_wait"] += srv.get("worker_wait_ms", 0.0)
            sw["worker"] += srv.get("worker_ms", 0.0)
            sw["slot_wait"] += srv.get("slot_wait_ms", 0.0)
    out["mcp_local"] = rec["total_ms"] - rtt
    out["network"] = net
    out["server"] = server
    out.update(sw)
    out["server_other"] = server - sum(sw.values())
    if "agent_wait" in rec:
        out["agent_wait"] = rec["agent_wait"]
        out["harness"] = rec["agent_wait"] - rec["total_ms"]
    return out


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    by_tool: Dict[str, List[Dict[str, float]]] = {}
    for row in rows:
        by_tool.setdefault(row["tool"], []).append(row["parts"])
        by_tool.setdefault("ALL", []).append(row["parts"])
    out: Dict[str, Dict[str, Any]] = {}
    for tool, parts in by_tool.items():
        entry: Dict[str, Any] = {"calls": len(parts)}
        for p in PARTS:
            vals = [x[p] for x in parts if p in x]
            if vals:
                entry[p] = {"sum_s": round(sum(vals) / 1000, 2),
                            "median_ms": round(statistics.median(vals), 1)}
        out[tool] = entry
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--mcp-log", nargs="+", required=True)
    ap.add_argument("--server-log", nargs="*", default=[])
    ap.add_argument("--transcript")
    ap.add_argument("--client-id")
    ap.add_argument("--calls", action="store_true", help="also print one line per call")
    ap.add_argument("--json", help="write calls and summary as JSON here")
    a = ap.parse_args(argv)

    mcp = read_jsonl(a.mcp_log)
    if a.client_id:
        mcp = [r for r in mcp if r.get("client_id") == a.client_id]
    server = read_jsonl(a.server_log)
    server_by_id = {r["request_id"]: r for r in server if r.get("request_id")}
    unmatched = None
    if a.transcript:
        unmatched = match_transcript(transcript_calls(a.transcript), mcp)

    rows = [{"ts": r["ts"], "client_id": r.get("client_id"), "call_id": r.get("call_id"),
             "tool": r["tool"], "outcome": r.get("outcome"), "args": r.get("args", {}),
             "parts": parts_of(r, server_by_id)} for r in sorted(mcp, key=lambda r: r["ts"])]
    n_req = sum(len(r.get("requests", [])) for r in mcp)
    n_joined = sum(1 for r in mcp for q in r.get("requests", []) if q.get("request_id") in server_by_id)
    print(f"tool calls: {len(rows)}   HTTP requests: {n_req}   joined to server log: {n_joined}"
          + (f"   transcript calls without MCP record: {unmatched}" if unmatched is not None else ""))
    summary = summarize(rows)
    cols = [p for p in PARTS if any(p in v for v in summary.values())]
    print(f"{'tool':32} {'calls':>5} " + " ".join(f"{c:>12}" for c in cols)
          + "   (sum s / median ms)")
    for tool in sorted(summary, key=lambda t: (t == "ALL", t)):
        e = summary[tool]
        cells = [f"{e[c]['sum_s']:>6.1f}/{e[c]['median_ms']:<5.0f}" if c in e else f"{'':>12}"
                 for c in cols]
        print(f"{tool:32} {e['calls']:>5} " + " ".join(cells))
    if a.calls:
        for r in rows:
            p = r["parts"]
            print(f"{r['ts']:.3f} {r['client_id']} {r['call_id']} {r['tool']:28} {r['outcome']:10} "
                  + " ".join(f"{k}={p[k]:.0f}" for k in cols if k in p))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"calls": rows, "summary": summary}, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
