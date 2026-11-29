---
title: MCP-side services
hide:
  - toc
---

# MCP-side services

Four MCP tools compose several server calls into one service for an agent. They live in the MCP
servers, not in the HTTP server: the server has no batch queue, and the MCP servers keep no
prover logic. Each passes the server's words through (`state`, `retry`, `error`, the report's
command status).

| Tool | Server | What it does |
|---|---|---|
| `verify_batch(items, max_parallel)` | stepwise | many independent chunks at once, each on a session of its own: acquire, enter the theory, `verify_chunk`, close |
| `isabelle_multi_attempt(file_path, line, candidates)` | lsp | the file's text before `line`, then each candidate, each on a warm scratch session at once; the file's own session is never touched |
| `isabelle_run_code(chunk, imports)` | lsp | one snippet on a warm scratch session |
| `isabelle_sync(file_path)` | lsp | the file read from disk, and loaded into its session when it changed (`PUT …/document`, `report: true`) |

## What they compose

- **Sessions the agent never sees:** each MCP connection's sessions and leases are the MCP's. A
  scratch session is warm and shared by the connections of one LSP MCP process, keyed by its task
  group, heap, imports and field.
- **Fan-out over the pool,** bounded: `ISABELLE_MCP_MAX_PARALLEL` (stepwise) and
  `ISABELLE_MCP_LSP_MAX_PARALLEL` (lsp), never above the server's own admission.
- **Chunk and document checks:** `verify_chunk` for a batch item, `PUT …/document` for a scratch
  load or a file sync.
- **No repeat:** neither MCP server repeats a call by itself; an answer whose `state` is
  `discarded` drops that session at once, and the next call starts a fresh one.

## Workflow

Each tool runs its items at once, up to the MCP's parallel bound, each on a session of its own:

```mermaid
flowchart LR
  call["verify_batch<br/>isabelle_multi_attempt<br/>isabelle_run_code<br/>isabelle_sync"] --> sess{"a session<br/>for the item"}
  sess -->|"503 memory_pressure<br/>or pool_full on the create"| m["the item's answer:<br/>state=unchanged<br/>retry=unknown"]
  sess -->|"a scratch session the server lost:<br/>session_gone, dropped"| lost["state=discarded<br/>retry=new_session"]
  sess -->|"a busy file session:<br/>409 session_busy"| busy["state=unchanged<br/>retry=after_seconds"]
  sess -->|ok| run{"verify_chunk (a batch item),<br/>or PUT …/document<br/>(a scratch load, a file sync)"}
```

What an item's check leaves, as the server answers it (the MCP passes the words through):

```mermaid
flowchart LR
  chunk["verify_chunk: per command<br/>status=ok · status=failed<br/>status=running · status=unprocessed"] -->|"failed or timed out:<br/>rolled back"| rb["state=rolled_back<br/>retry=change_input or<br/>retry=larger_timeout"]
  chunk -->|"a probe after<br/>the report failed"| rbs["state=rolled_back<br/>retry=safe"]
  doc["PUT …/document"] -->|"a failed command stays<br/>as Isabelle read it"| kept["state=kept"]
  doc -->|"a header change, a strict refusal,<br/>a timed-out reset load"| reset["state=reset"]
  doc -->|"504: the wait expired<br/>while it ran"| unk["state=unknown<br/>retry=check_state"]
  chunk & doc -->|"success"| ok["the item's answer,<br/>with the server's fields"]
```

A batch item's session is closed after its check; a scratch session goes back to the warm pool.

## States

--8<-- "states/mcp-side.md"

!!! note "Not drawn"
    - `retry=never`: the MCP holds the leases itself, so its calls never meet 403 `lease_invalid`; a bad file path or argument is the tool's own error.

## Example

The stepwise MCP server's README gives the flow a sequential agent uses; `verify_batch` checks
several such chunks in one call. A call with two items:

```json
{"items": [
  {"name": "A", "imports": ["Main"], "chunk": "lemma a: \"rev (rev xs) = xs\" by simp"},
  {"name": "B", "imports": ["Main"], "chunk": "lemma b: \"False\" by simp"}
], "max_parallel": 2}
```

The answer has one summary per item, in order: `name`, `success`, `timed_out`, `stuck_line`,
`error`, `proof_open`, `used_sorry`, the numbers of failed and running commands, and every other
field the server sent (`state`, `retry`, …). Item B reads `success: false`, `state: rolled_back`,
`retry: change_input`.

## Read more

- [The MCP servers](../mcp/index.md), and each server's [stepwise](../mcp/stepwise-tools.md) and
  [lsp](../mcp/lsp-tools.md) tools with the endpoints each calls.
- [The MCP servers' memory mechanisms](../memory.md#14-the-mcp-servers-memory-mechanisms).
