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
| Parallelism inside a proof | `verify_chunk` checks a chunk with `parallel_proofs=2` |
| Parallelism across sessions | `verify_batch` checks many independent chunks at once (`max_parallel`) |
| Memory | `list_my_sessions` and `memory_status`; advice in the tools' own names |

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
| `ISABELLE_MCP_PORT` | `8848` |

Every setting with its description is generated from the server's settings model on
[Tools and settings](tools.md#settings).
