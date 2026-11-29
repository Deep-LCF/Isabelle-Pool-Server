---
title: LSP server
sources:
  - mcp_servers/lsp/README.md
---

# LSP server

The file-sync MCP server, in the spirit of lean-lsp-mcp: tools take a `file_path`, never a session
id. [Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/mcp_servers/lsp/README.md).
Its tools with their parameters and endpoints: [Tools and settings](tools.md).

## The sync model

```mermaid
flowchart LR
  call["a file-scoped tool call"] --> read["read the file from disk"]
  read -->|"changed since the last sync"| load["load it:<br/>load_document(report=true)"]
  read -->|"unchanged"| query["the query"]
  load --> query
  query -->|"the server lost the session (404)"| gone["session_gone; the next call<br/>opens the file on a fresh session"]
```

The MCP never writes the file and never repeats a call by itself. Positions are 1-based line and
column, UTF-16 columns.

## The tools, by group

| Group | Tools |
|---|---|
| Lifecycle | `isabelle_open`, `isabelle_close`, `isabelle_sync` |
| Memory | `isabelle_list_sessions`, `isabelle_memory_status`, `isabelle_release_idle` |
| Read-only (each syncs first) | `isabelle_diagnostic_messages`, `isabelle_goal`, `isabelle_command_at_line`, `isabelle_proof_state`, `isabelle_source`, `isabelle_query`, `isabelle_hover_info`, `isabelle_definition`, `isabelle_sledgehammer` |
| The fill job | `isabelle_fill_sorries`, `isabelle_fill_status`, `isabelle_fill_cancel` |
| Snapshots | `isabelle_checkpoint`, `isabelle_restore`, `isabelle_rollback`, `isabelle_history`, `isabelle_last_report` |
| Scratch runs | `isabelle_multi_attempt`, `isabelle_run_code` |
| Heaps | `isabelle_build_heap`, `isabelle_heap_status` |

## When a connection ends

| Event | What the MCP does |
|---|---|
| the MCP session ends | releases every file session the connection held; a running fill job ends with its lease |
| stdin EOF or SIGTERM (stdio) | also closes its warm scratch sessions |
| a reconnect | starts with new sessions; an earlier connection's files and fill job are out of reach |

## Run

```bash
PYTHONPATH=. python -m mcp_servers.lsp.app
```

The defaults that matter most: `..._LOAD_TIMEOUT` 120 s, `..._SCRATCH_POOL_SIZE` 4,
`..._FILL_PATIENCE_S` 240 s, port 8849. Every setting is on [Tools and settings](tools.md#settings).
