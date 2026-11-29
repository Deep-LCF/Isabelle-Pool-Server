---
title: Diagnostic
hide:
  - toc
---

# Diagnostic

`POST …/diagnostic` runs one read-only command and returns its output: `thm`, `term`, `prop`,
`typ`, `find_theorems`, any `print_*` ([the endpoint](../endpoints/small-step.md#post-sessions-session_id-diagnostic)).
It never changes the proof.

## What it composes

| Part | What it does |
|---|---|
| The allowlist | the diagnostic commands and any `print_*` or `find_*`; ML, IO and ML antiquotations refused (422) |
| Query operations | `find_theorems`, `find_consts`: an overlay, no edit, so they also run during a fill job |
| A transient command | the others: inserted, read, removed; refused during a fill job (409 `fill_in_flight`) |

## Workflow

```mermaid
flowchart LR
  post["POST …/diagnostic"] --> guard{"allowlist,<br/>denylist"}
  guard -->|"422 invalid_request"| g1["state=unchanged<br/>retry=change_input"]
  guard -->|ok| pre{"refused?"}
  pre -->|"403 lease_invalid"| r1["state=unchanged<br/>retry=never"]
  pre -->|"409 session_busy; 409 fill_in_flight<br/>for a transient command"| r2["state=unchanged<br/>retry=after_seconds"]
  pre -->|"504: its wait expired<br/>before it started"| r3["state=unchanged<br/>retry=safe"]
  pre -->|"404 session_gone"| r4["state=discarded<br/>retry=new_session"]
  pre -->|no| run{"find_theorems, find_consts:<br/>a query operation;<br/>others: a transient command"}
  run -->|"output"| ok["success:<br/>no state, no retry"]
  run -->|"Isabelle's error"| e1["state=unchanged<br/>retry=change_input"]
  run -->|"its timeout expired"| e2["state=unchanged<br/>retry=larger_timeout"]
  run -->|"the prover found dead:<br/>404 session_gone"| e3["state=discarded<br/>retry=new_session"]
  run -->|"the prover died of memory:<br/>503 memory_pressure"| e5["state=discarded<br/>retry=unknown"]
  run -->|"504: the wait expired<br/>while it ran"| e4["state=unknown<br/>retry=check_state"]
```

## States

--8<-- "states/diagnostic.md"

!!! note "Not drawn"
    - `state=rolled_back`, `state=kept`, `state=reset`: a diagnostic leaves the document as it was; a transient command is removed again.

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 2: a diagnostic that fails changed nothing, and says what would help.

```http
POST /api/v1/sessions/{session_id}/diagnostic
X-Lease-Id: {lease_id}

{"command": "thm no_such_fact"}
```

```json
{"success": false, "output": "…", "error": "…", "state": "unchanged", "retry": "change_input"}
```

## Read more

| About | Where |
|---|---|
| The stepwise tool `diagnostic` | [stepwise tools](../mcp/stepwise/tools.md#tool-diagnostic) |
| The LSP tool `isabelle_query` | [lsp tools](../mcp/lsp/tools.md#tool-isabelle-query) |
