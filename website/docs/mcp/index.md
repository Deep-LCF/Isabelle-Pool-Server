---
title: MCP servers
sources:
  - mcp_servers/README.md
---

# MCP servers

Two thin agent-facing layers over the HTTP API, for two agent shapes.
[Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/mcp_servers/README.md).

```mermaid
flowchart LR
  agent["LLM agent"] <-->|"stdio or<br/>streamable HTTP"| mcp["MCP server"]
  mcp <-->|"HTTP (the client)"| ips["Isabelle Pool Server"]
  ips <--> isa["Isabelle"]
```

| Server | Launch | Shape | Settings prefix, HTTP port |
|---|---|---|---|
| [Stepwise](stepwise/overview.md) | `python -m mcp_servers.stepwise.app` | chunk-centric: the agent submits Isar text; `verify_chunk` is the one execution tool, and failed text rolls back | `ISABELLE_MCP_`, 8848 |
| [LSP](lsp/overview.md) | `python -m mcp_servers.lsp.app` | file sync: tools take a `file_path`, the file is read from disk before every query; scratch runs, positional Sledgehammer, the fill job | `ISABELLE_MCP_LSP_`, 8849 |

Each MCP connection gets isolated sessions; the agent never sees a `session_id` or a lease. The LSP
server's warm scratch sessions are the exception: every connection shares them.

## Connect an agent

| Option | For | How |
|---|---|---|
| A. stdio | local agents (Claude Code, Claude Desktop, Cursor) | the client starts the server, one process per connection, with `PYTHONPATH` at the repository root and the server's URL: `ISABELLE_MCP_SERVER_URL` (stepwise) or `ISABELLE_MCP_LSP_SERVER_URL` (LSP) |
| B. streamable HTTP | a remote server, several agents | `ISABELLE_MCP_TRANSPORT=streamable-http`, and `ISABELLE_MCP_HOST=0.0.0.0` for a remote client (the bind is `127.0.0.1` by default; LSP: `ISABELLE_MCP_LSP_` names); clients point at `http://<server>:8848/mcp`; no authentication, so firewall or tunnel the port |

```bash
claude mcp add isabelle-pool-server \
  --env PYTHONPATH=/absolute/path/to/Isabelle-Pool-Server \
  --env ISABELLE_MCP_SERVER_URL=http://localhost:8000 \
  -- python -m mcp_servers.stepwise.app
```

## The memory protocol

| Rule | In short |
|---|---|
| Facts and advice | the server reports facts; the MCP words the advice in its own tools' names |
| A refusal | `{"error": "memory_pressure", "your_sessions": [...], "others": {...}, "advice": [...]}`; `retry: unknown` with no time |
| No repeat | neither MCP server repeats a call by itself |
| Reminders | at `warning` / `critical` every result carries a `memory_reminder` |

Every memory mechanism of the MCP servers is on [Memory](../memory.md#the-designs), §14.
