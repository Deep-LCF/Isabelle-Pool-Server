---
title: /diagnostic
hide:
  - toc
---

# /diagnostic

`POST /api/v1/sessions/{id}/diagnostic` runs one read-only command in the session and returns its
output: `thm`, `term`, `prop`, `typ`, `find_theorems`, any `print_*`
([the endpoint](../endpoints/small-step.md#post-sessions-session_id-diagnostic)). It never changes
the proof.

## What it composes

- **An allowlist** of diagnostic commands (`server/app/strict/diagnostic_guard.py`): the commands
  named there and any `print_*` or `find_*` inspector; and a denylist of code-execution and IO
  commands and ML-evaluating antiquotations. Anything else is refused before it reaches the prover
  (422).
- **Isabelle's query operations** for `find_theorems` and `find_consts`: an overlay on the current
  state, no edit, so they also run while a fill job works on the session.
- **A transient command** for the others: inserted, read and removed again, which a fill job's
  document does not allow (409 `fill_in_flight`).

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
  run -->|"the prover found dead:<br/>404 session_gone or<br/>503 memory_pressure"| e3["state=discarded<br/>retry=unknown"]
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

- The stepwise tool `diagnostic` and the LSP tool `isabelle_query`, which wrap this route
  ([stepwise](../mcp/stepwise-tools.md), [lsp](../mcp/lsp-tools.md)).
