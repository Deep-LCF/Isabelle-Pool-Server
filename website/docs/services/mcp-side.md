---
title: MCP-side services
hide:
  - toc
---

# MCP-side services

Four MCP tools compose several server calls into one service for an agent; they pass the server's
words through.

## What it composes

| Tool | Server | What it does |
|---|---|---|
| `verify_batch` | stepwise | many independent chunks at once, each on a session of its own |
| `isabelle_multi_attempt` | lsp | the file's text before a line, then each candidate, each on a warm scratch session |
| `isabelle_run_code` | lsp | one snippet on a warm scratch session |
| `isabelle_sync` | lsp | the file read from disk and loaded when it changed |
| The bounds | both | `ISABELLE_MCP_MAX_PARALLEL`, `ISABELLE_MCP_LSP_MAX_PARALLEL`; the scratch tools also `ISABELLE_MCP_LSP_SCRATCH_POOL_SIZE` (warm sessions per context, 4) and `ISABELLE_MCP_LSP_SCRATCH_WAIT_TIMEOUT` (the longest wait for a scratch slot; past it a clear error); no call repeated |

## Workflow

Each tool runs its items at once, up to the MCP's parallel bound (the scratch tools also up to the scratch pool), each on a session of its own:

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
  doc -->|"a load that inserted nothing,<br/>a strict refusal, a timed-out reset load"| reset["state=reset"]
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

| About | Where |
|---|---|
| The MCP servers | [MCP servers](../mcp/index.md) |
| Each tool's endpoints | [stepwise](../mcp/stepwise/tools.md), [lsp](../mcp/lsp/tools.md) |
| Their memory mechanisms | [Memory](../memory.md#the-designs), §14 |
