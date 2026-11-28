# Isabelle Pool Server MCP server

Exposes the running Isabelle Pool Server to LLM agents via the **Model Context Protocol**.
It is a thin layer over `client.async_client.PoolAsyncClient` (no core edits beyond the
client wrappers added in Phase 0); it does **not** modify or patch Isabelle.

## What it offers

- **Auto-managed, per-connection sessions** — the agent never handles `session_id`/leases;
  each MCP connection gets its own isolated Isabelle session. When the connection's MCP
  session ends (the client's DELETE under streamable HTTP, a closed stdio transport, a
  SIGTERM under stdio), that session is closed; a reconnect is a new MCP session and starts
  with `enter_theory`. So is each session a `verify_batch` item or an `enter_theory` call
  held whose own close was not seen: the session stays in the connection's record from its
  acquire until its close is seen, so a call that the end cut (mcp cancels the calls in flight
  when the stdio transport closes) leaves nothing leased (re-audit MCP4-2). One still busy (an operation still runs on it) is offered its close
  again until the server accepts, for at most 60 s while the MCP process lives; under stdio
  that is seconds (mcp's own client sends SIGTERM 2 s after it closes stdin and SIGKILL 2 s
  later; on SIGTERM the MCP waits at most 1.5 s more), so a session whose operation outlasts
  that stays leased until the server's lease reaper (`ISABELLE_MAX_LEASE_AGE`, 7200 s after
  its last use), and the MCP's log names it. With `ISABELLE_MCP_IDLE_RELEASE_S` set to a
  number of seconds (default `0`, off: owner, 2026-11-21, until a soft release with resume
  replaces it), a connection that makes no tool call for that long has its theory session
  closed the same way, by a timer of the MCP process; its next call says so (`mcp_note`, or in
  the error: "call enter_theory first") and starts fresh. Off, a client that goes away without
  ending its MCP session holds its session until the server's lease reaper
  (`ISABELLE_MAX_LEASE_AGE`, 7200 s after the last use). No record of the
  MCP keeps a connection's MCP session object alive (a handle refers to it weakly): should the
  object be collected without that end, its session is closed the same way, or, when no
  release can run, the MCP forgets it and logs it as residue for the server's reaper. An
  answer whose `state` is `discarded` (the prover died: a 200 with `error_kind: prover_died`,
  or an error) drops the theory at once, so the next call asks for `enter_theory` instead of
  answering `session_gone` (re-audit MCP4-1). Such an answer drops only the session it was
  about: a late answer of a call on an earlier theory never drops a theory entered after it
  (re-audit MCP5-1).
- **Parallelism, both levels**:
  - intra-proof — `verify_chunk` checks a whole chunk with `parallel_proofs=2` and returns
    per-command status (`ok/failed/running/unprocessed`) under a **single** wall budget,
    naming the `stuck_line` on timeout (no opaque timeouts);
  - inter-session — `verify_batch` fans out many independent chunks **concurrently** across
    the server's session pool in one call (bounded by `max_parallel`).

### Tools
`enter_theory`, `verify_chunk` (the one execution tool — one command or a whole proof),
`diagnostic` (read-only queries — `thm`/`term`/`find_theorems`/`print_*`, output that
`verify_chunk` discards; `find_theorems` and `find_consts` run as Isabelle's own query
operations, the others are inserted and removed again), `proof_state`, `source`, `sledgehammer`, `checkpoint`, `restore`,
`rollback`, `close_theory`, `verify_batch`.
`list_my_sessions` (the sessions this connection holds: idle time, expiry, memory),
`memory_status` (server memory state + who holds it + advice).
### Resources
`isabelle-pool-server://health`, `isabelle-pool-server://sessions`.

### Memory protocol
The server never evicts a leased session (it is the client's) and never words advice; it
reports **facts**: every 503 body has an `error` key (`memory_pressure` with the numbers and
the sessions involved, `pool_full`, `gateway_unavailable`), every response carries
`X-Memory-State` (ok / warning / critical) and `GET /api/v1/memory` lists every session's
expiry and attributed memory. This server keeps a **registry** of what it holds (session id
and lease stay private; the agent sees a display-only `ref`), turns a memory 503 into
`{"error": "memory_pressure", "your_sessions": [...], "others": {...}, "advice": [...]}`, and
attaches a `memory_reminder` to results while the server is at warning/critical. Each of these mechanisms, with its rule and its reason, is stated in [docs/MEMORY.md](../../docs/MEMORY.md) §14, the one source for memory designs. Advice, in
order: release what you hold but do not use (`close_theory()`), and — when the memory is held
by other clients, builds, or external pressure — stop and tell the user. The memory answers say
`retry: unknown` (owner decision M3): the server cannot tell whether a retry helps and names no
time, nor does the MCP; nothing repeats a call for you. A chunk whose prover ran out of memory
answers `memory_pressure` with `state: rolled_back`; the error is that call's own, no other
session's work stops. `state` is what the call left, `memory_state` the tier; the first advice line follows it: `discarded` (the prover died of memory by its records, Poly/ML's own out-of-store exit or a kill by signal 9 while the kernel's OOM-kill count rose: the session is gone, the MCP drops the theory, and the next call must be `enter_theory`; a 404 `session_gone` drops it too), `unknown`, and `unchanged` (nothing ran). Each memory answer (the 503 `memory_pressure`; 409 `bigstep_busy` for its memory check; 409 `heap_busy`) also says which memory ran out, `memory_scope`: `prover_cap` (this call's own prover reached its ML heap cap while the server had room: the same text fails again, so change it or split it; the advice then names no release), `container` (the server as a whole ran out: the call may work once memory frees; read `memory_status()` first), or `unknown`. It carries the prover's last probe (`heap_mb`, `rss_mb`, `probe_age_s`, each may be null) and `check`, which names `memory_status()`. That tool shows the server's `admission` (would it admit a new session for each field, or a build, on its reading now, and why not: `pool_full`, `host_floor` or `memory`), as facts. `admission` is about a new session or a build only: a call on a session you hold is never refused for memory, except a Sledgehammer call, which starts no solver while memory is critical (503 `memory_pressure`), and no fact says that the call's text fits in memory. Nothing names a time to wait. Knob: `ISABELLE_MCP_ADVICE_IDLE_S` (default 120 s) — idle threshold for "not using".
### Prompts
`prove_theorem`.

## Run

Prereq: a running Isabelle Pool Server (default `http://localhost:8000`).

```bash
pip install -e ".[mcp]" -e ./client           # MCP SDK (mcp<2) + the async client
export PYTHONPATH=$PWD                        # so `client` imports

# local (stdio) — for Claude Desktop/Code, Cursor:
python -m mcp_servers.stepwise.app

# remote (Streamable HTTP):
ISABELLE_MCP_TRANSPORT=streamable-http ISABELLE_MCP_PORT=8848 python -m mcp_servers.stepwise.app
```

### Register (stdio, e.g. Claude Code / Desktop `mcp` config)
```json
{
  "mcpServers": {
    "isabelle-pool-server": {
      "command": "python",
      "args": ["-m", "mcp_servers.stepwise.app"],
      "env": { "PYTHONPATH": "/path/to/Isabelle-Pool-Server", "ISABELLE_MCP_SERVER_URL": "http://localhost:8000" }
    }
  }
}
```

## Config (env)
`ISABELLE_MCP_SERVER_URL` (default `http://localhost:8000`), `ISABELLE_MCP_FIELD` (`HOL`),
`ISABELLE_MCP_MAX_PARALLEL` (`4`), `ISABELLE_MCP_CHUNK_TIMEOUT` (`180`),
`ISABELLE_MCP_HTTP_TIMEOUT` (`600`), `ISABELLE_MCP_IDLE_RELEASE_S` (`0`: the idle release is
off; a number of seconds turns it on), `ISABELLE_MCP_TRANSPORT` (`stdio`|`streamable-http`),
`ISABELLE_MCP_HOST`, `ISABELLE_MCP_PORT` (`8848`).

## Run an agent proof (Claude in the loop)

During development an agent benchmark harness drove Claude through these MCP tools to prove
theorems end-to-end and recorded **success rate, token usage, and latency** per theorem: it
spawned the MCP server over stdio, listed its tools, and ran an agentic loop against the
Anthropic API (Claude calls the tools; the harness executes them via MCP and feeds the results
back), with options for single inline statements, repeats, model choice and miniF2F problem
sets. That harness lives in the internal working notes and is not part of the repository; the
tracked equivalent for comparing MCP servers with a model in the loop is the cross-MCP
harness in the evaluation repository's `evaluation/MCP-comparison/`.

**Prerequisites for any such driver**
- A running Isabelle Pool Server (default `http://localhost:8000`) — the MCP layer wraps it.
- The model API key exported in the environment (the model must be in the loop).
- Host deps: the model SDK, `mcp`, plus the repo's client deps (`httpx`).
- `PYTHONPATH` set to the repo root so `mcp_servers` / `client` import (forward it to the spawned
  MCP server as the subprocess's `PYTHONPATH`).

