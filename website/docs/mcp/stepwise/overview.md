---
title: Stepwise server
sources:
  - mcp_servers/stepwise/README.md
  - mcp_servers/README.md
---

# Stepwise server

The chunk-centric MCP server: the agent writes Isar text and checks it chunk by chunk.
[Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/mcp_servers/stepwise/README.md).
Its tools with their parameters and endpoints: [Tools and settings](tools.md).

## What it offers

| Feature | In short |
|---|---|
| Sessions per connection | the agent never handles `session_id`/leases; a connection's session is closed when its MCP session ends |
| One execution tool | `verify_chunk`: one command or a whole proof, per-command status (`ok/failed/running/unprocessed`), the `stuck_line` on timeout, failed text rolled back |
| Parallelism inside a proof | `verify_chunk` checks a chunk with the server's `parallel_proofs` setting (2 by default) |
| Parallelism across sessions | `verify_batch` checks many independent chunks at once (`max_parallel`) |
| Memory | `list_my_sessions` and `memory_status`; advice in the tools' own names |

## When a connection ends

| Event | What the MCP does |
|---|---|
| the MCP session ends | closes the connection's theory session and its batch items' sessions |
| a session still busy past the stdio grace | stays leased until the server's lease reaper (`ISABELLE_MAX_LEASE_AGE`, 7200 s after its last use); the MCP's log names it |
| a client that goes away without ending its MCP session, idle release off (`ISABELLE_MCP_IDLE_RELEASE_S`, the default `0`) | holds its session until the same lease reaper |

## The tools

The list is generated from the server's own tool list; every parameter is on [Tools and settings](tools.md).

--8<-- "mcp/stepwise-tools.md"

## A typical flow

```mermaid
flowchart LR
  enter["enter_theory"] --> chunk["verify_chunk"]
  chunk -->|"proof_open=True"| state["proof_state"]
  state --> hammer["sledgehammer"]
  hammer --> chunk
  chunk -->|"proved"| close["close_theory"]
```

## Run and register

```bash
python -m mcp_servers.stepwise.app
```

| Setting | Default |
|---|---|
| `ISABELLE_MCP_SERVER_URL` | `http://localhost:8000` |
| `ISABELLE_MCP_FIELD` | `HOL` |
| `ISABELLE_MCP_MAX_PARALLEL` | `4` |
| `ISABELLE_MCP_CHUNK_TIMEOUT` | `180` |
| `ISABELLE_MCP_HTTP_TIMEOUT` | `600` |
| `ISABELLE_MCP_IDLE_RELEASE_S` | `0` (off) |
| `ISABELLE_MCP_TRANSPORT` | `stdio` (or `streamable-http`) |
| `ISABELLE_MCP_HOST` | `127.0.0.1` (`0.0.0.0` for a remote client) |
| `ISABELLE_MCP_PORT` | `8848` |

Every setting with its description is generated from the server's settings model on
[Tools and settings](tools.md#settings).
