---
title: Document sync
hide:
  - toc
---

# Document sync

`PUT /api/v1/sessions/{id}/document` loads a whole theory into the session: the file-sync
primitive of the LSP MCP server and of editors that mirror a file
([the endpoint](../endpoints/small-step.md#put-sessions-session_id-document)). With
`report: true` it answers with a per-command report, as `verify_chunk` does.

## What it composes

- **The text diff or the reset path.** A fresh session's first load starts no second prover. A
  later load of the same theory with `report: true` sends only the edits after the texts' common
  prefix. A header change (a first change before the end of `begin`) or `report: false` resets the
  document first: a new prover, then the text.
- **The report** of every command, as Isabelle read it.
- **Kept runs.** A timed-out incremental load keeps its command running in the background
  (`background_since`), bounded by `ISABELLE_KEEP_MAX_S`: past it the sweep resets the document.
  Permissive mode only.
- **The strict check** after the load (strict mode): a refusal, an oracle, a check that could not
  run or a load that timed out resets the document, never keeps it unchecked.
- **The sorry and oracle flags** of the text (`used_sorry`, `oracles`, `failed_proofs`).

## Workflow

Before it runs, the session's lease and lock are checked:

```mermaid
flowchart LR
  put["PUT …/document"] --> pre{"refused?"}
  pre -->|"403 lease_invalid"| r1["state=unchanged<br/>retry=never"]
  pre -->|"409 session_busy<br/>409 fill_in_flight"| r2["state=unchanged<br/>retry=after_seconds"]
  pre -->|"504: its wait expired<br/>before it started"| r3["state=unchanged<br/>retry=safe"]
  pre -->|"404 session_gone"| r4["state=discarded<br/>retry=new_session"]
```

Which path the load takes:

```mermaid
flowchart LR
  put["PUT …/document"] --> how{"which path?"}
  how -->|"a fresh session's<br/>first load"| load["load the text<br/>on its prover"]
  how -->|"report: true, the same<br/>theory, the header unchanged"| diff["send the edits after<br/>the common prefix"]
  how -->|"a header change,<br/>or report: false"| reset["reset: a new prover,<br/>then the text"]
```

What the load leaves:

```mermaid
flowchart LR
  res{"the load's<br/>result"} -->|"every command accepted"| ok["success:<br/>no state, no retry"]
  res -->|"permissive: a command failed;<br/>the text stays as Isabelle read it"| k1["state=kept<br/>retry=change_input"]
  res -->|"the report's probe failed:<br/>error_kind=probe_failed"| k1
  res -->|"timed out, incremental:<br/>it still runs (background_since)"| k2["state=kept<br/>retry=larger_timeout"]
  res -->|"timed out on the reset path,<br/>or in the strict mode"| s1["state=reset<br/>retry=larger_timeout"]
  res -->|"strict: refused;<br/>or it inserted nothing"| s2["state=reset<br/>retry=change_input"]
  res -->|"the prover died:<br/>error_kind=prover_died<br/>error_kind=session_poisoned"| d["state=discarded<br/>retry=new_session"]
  res -->|"Poly/ML ran out of store:<br/>503 memory_pressure"| m["state=reset<br/>retry=unknown"]
  res -->|"504: the wait expired<br/>while it ran"| u["state=unknown<br/>retry=check_state"]
  k2 -->|"past ISABELLE_KEEP_MAX_S"| sweep["the sweep resets the document;<br/>the next answer says why"]
```

## States

--8<-- "states/document-sync.md"

!!! note "Not drawn"
    - `state=rolled_back`: a document load is never rolled back; a failed load is kept or reset.
    - `error_kind=memory`: a load's memory error is the 503 `memory_pressure` answer, not a 200 with `error_kind`.

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 7: a load, a step after it, and two rollbacks. The first removes the step; the second would
remove the load, which is never rolled back.

```http
PUT /api/v1/sessions/{session_id}/document
X-Lease-Id: {lease_id}

{"text": "theory TourD imports Main begin\nlemma a: \"True\" by simp\n", "timeout": 60}
```

```json
{"success": true, "theory": "TourD", "state": null, "retry": null}
```

Then `POST …/commands` with `lemma b: "True" by simp`, `POST …/rollback` (200), and a second
`POST …/rollback`:

```json
{"error": "nothing_to_roll_back", "detail": "…document load…; nothing was rolled back",
 "state": "unchanged", "retry": "never"}
```

## Read more

- [Small-step and big-step verification](../overview/rules-in-force.md#44-small-step-and-big-step-verification),
  the rules in force.
- The [LSP MCP server](../mcp/lsp.md), which syncs a file this way before every query.
