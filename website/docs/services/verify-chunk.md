---
title: verify_chunk
hide:
  - toc
---

# verify_chunk

`POST /api/v1/sessions/{id}/verify_chunk` checks one or more Isar commands (a whole proof) in one
call, under one wall budget, and keeps them only when every command succeeds
([the endpoint](../endpoints/small-step.md#post-sessions-session_id-verify_chunk)). It is the one
execution tool of the stepwise MCP server.

## What it composes

- **One insert:** the whole chunk as one PIDE edit at the end of the document.
- **The report:** each command's status, line, range and messages; on a timeout, `stuck_line`
  names the command still running.
- **The rollback:** a chunk that fails, times out or whose post-report probe fails is rolled back
  in the same call, so the document is as before it.
- **The flags:** `proof_open`, `pending_qed`, `used_sorry`, `oracles`, `failed_proofs`.

## Workflow

Before it runs, the session's lease and lock are checked:

```mermaid
flowchart LR
  post["POST …/verify_chunk"] --> pre{"refused?"}
  pre -->|"403 lease_invalid"| r1["state=unchanged<br/>retry=never"]
  pre -->|"409 session_busy<br/>409 fill_in_flight"| r2["state=unchanged<br/>retry=after_seconds"]
  pre -->|"504: its wait expired<br/>before it started"| r3["state=unchanged<br/>retry=safe"]
  pre -->|"404 session_gone"| r4["state=discarded<br/>retry=new_session"]
```

The run: one insert, the report, and the rollback of a chunk that does not succeed. In the report
each command has its status: `status=ok`, `status=failed`, `status=running` (the budget expired
while it ran) or `status=unprocessed` (the prover did not reach it).

```mermaid
flowchart LR
  ins["one insert:<br/>the whole chunk"] --> rep{"the report"}
  rep -->|"every command status=ok"| ok["success: the chunk stays;<br/>no state, no retry"]
  rep -->|"a command status=failed"| rb1["rolled back<br/>state=rolled_back<br/>retry=change_input"]
  rep -->|"the budget expired:<br/>status=running, stuck_line;<br/>after it status=unprocessed"| rb2["rolled back<br/>state=rolled_back<br/>retry=larger_timeout"]
  rep -->|"a probe after the report failed:<br/>error_kind=probe_failed"| rb3["rolled back<br/>state=rolled_back<br/>retry=safe"]
  rep -->|"no command ran:<br/>no theory begun"| nt["state=unchanged<br/>retry=change_input"]
  rep -->|"the prover died, or the rollback failed:<br/>error_kind=prover_died<br/>error_kind=session_poisoned"| d["state=discarded<br/>retry=new_session"]
  rep -->|"Poly/ML ran out of store:<br/>503 memory_pressure"| m["state=rolled_back<br/>retry=unknown"]
  rep -->|"504: the wait expired<br/>while it ran"| u["state=unknown<br/>retry=check_state"]
```

## States

--8<-- "states/verify-chunk.md"

!!! note "Not drawn"
    - `state=kept`, `state=reset`: a chunk is kept only when it succeeds (then the answer has no `state`), and it never resets the document.
    - `error_kind=memory`: a chunk's memory error is the 503 `memory_pressure` answer, not a 200 with `error_kind`.

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 6: a chunk that proves its lemma, then one that fails and is rolled back.

```http
POST /api/v1/sessions/{session_id}/verify_chunk
X-Lease-Id: {lease_id}

{"chunk": "lemma d: \"False\" by simp", "timeout": 60}
```

```json
{"success": false, "proof_open": false, "state": "rolled_back", "retry": "change_input",
 "error": "line 1: …: the chunk was rolled back; the document is unchanged",
 "commands": [{"line": 1, "status": "failed", "messages": [{"sev": "error", "text": "…"}]}]}
```

## Read more

- [Small-step and big-step verification](../overview/rules-in-force.md#44-small-step-and-big-step-verification).
- The [stepwise MCP server](../mcp/stepwise.md), whose `verify_chunk` tool wraps this route.
