---
title: Sledgehammer
hide:
  - toc
---

# Sledgehammer

`POST …/sledgehammer` runs Isabelle's Sledgehammer on the current goal, `POST …/sledgehammer_at` on
the goal at a line ([the endpoints](../endpoints/small-step.md#automation)). No text is edited.

## What it composes

| Part | What it does |
|---|---|
| An overlay query | a PIDE query operation on the last command, or on the command at the line |
| The slots | a fixed number of runs at once (`ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER`), shared with the fill job; no new solver at critical |
| The solvers' memory | attributed to the session whose run started them (`sledgehammer_mb`) |
| The proof check | a proof is offered only when its own theorem holds no `skip_proof`; the others go to `rests_on_sorry` |

## Workflow

```mermaid
flowchart LR
  post["POST …/sledgehammer"] --> pre{"refused<br/>before it runs?"}
  pre -->|"403 lease_invalid"| r1["state=unchanged<br/>retry=never"]
  pre -->|"409 session_busy<br/>409 sledgehammer_slots_busy"| r2["state=unchanged<br/>retry=after_seconds"]
  pre -->|"503 memory_pressure<br/>(the tier is critical)"| r3["state=unchanged<br/>retry=unknown"]
  pre -->|"504: its wait expired<br/>before it started"| r4["state=unchanged<br/>retry=safe"]
  pre -->|"404 session_gone"| r5["state=discarded<br/>retry=new_session"]
  pre -->|no| goal{"an open<br/>goal?"}
  goal -->|no| nr["outcome=not_run<br/>state=unchanged<br/>retry=never"]
  goal -->|yes| run["Sledgehammer:<br/>an overlay query;<br/>each proof found<br/>is checked"]
  run -->|"a proof whose theorem<br/>holds no skip_proof"| p["outcome=proved<br/>suggestions, method"]
  run -->|"no proof"| n["outcome=none"]
  run -->|"the provers' own<br/>time ran out"| t1["outcome=timeout<br/>state=unchanged<br/>retry=larger_timeout"]
  run -->|"the server's budget<br/>stopped it"| t2["outcome=timeout<br/>state=unchanged<br/>retry=change_input"]
  run -->|"every proof found<br/>rests on a sorry"| r["outcome=rests_on_sorry<br/>state=unchanged<br/>retry=change_input"]
  run -->|"a found proof's check<br/>could not run"| c["state=unchanged<br/>retry=unknown"]
  run -->|"the prover died"| e["outcome=error<br/>state=discarded<br/>retry=new_session"]
  run -->|"504: the wait expired<br/>while it ran"| u["state=unknown<br/>retry=check_state"]
```

## States

--8<-- "states/sledgehammer.md"

!!! note "Not drawn"
    - `state=rolled_back`, `state=kept`, `state=reset`: Sledgehammer edits no document.

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 9: with no open goal, Sledgehammer does not run, and says so.

```http
POST /api/v1/sessions/{session_id}/sledgehammer
X-Lease-Id: {lease_id}

{"timeout_s": 10}
```

```json
{"success": false, "suggestions": [], "outcome": "not_run", "state": "unchanged",
 "retry": "never", "error": "…", "rests_on_sorry": []}
```

## Read more

| About | Where |
|---|---|
| The rule in force | [4.5 Sledgehammer](../overview/rules-in-force.md) |
| The solvers' memory | [Memory](../memory.md#the-designs), §6 |
