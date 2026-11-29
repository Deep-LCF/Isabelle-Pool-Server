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

## The tools

The list is generated from the server's own tool list; every parameter is on [Tools and settings](tools.md).

--8<-- "mcp/lsp-tools.md"

## When a connection ends

| Event | What the MCP does |
|---|---|
| the MCP session ends | releases every file session the connection held; a running fill job ends with its lease |
| stdin EOF or SIGTERM (stdio) | also closes its warm scratch sessions |
| a session still busy past that grace (SIGTERM, then at most 1.5 s) | stays leased until the server's lease reaper (`ISABELLE_MAX_LEASE_AGE`, 7200 s after its last use); the MCP's log names it |
| a client that stops without ending its MCP session, idle release off (`ISABELLE_MCP_LSP_IDLE_RELEASE_S`, the default `0`) | holds its leases until the same lease reaper |
| a reconnect | starts with new sessions; an earlier connection's files and fill job are out of reach: collect a job's `patched_text` before you disconnect |

## Run

```bash
PYTHONPATH=. python -m mcp_servers.lsp.app
```

The defaults that matter most: `..._LOAD_TIMEOUT` 120 s, `..._SCRATCH_POOL_SIZE` 4,
`..._FILL_PATIENCE_S` 240 s, port 8849 on `127.0.0.1` (set `..._HOST` for a remote client). Every setting is on [Tools and settings](tools.md#settings).
