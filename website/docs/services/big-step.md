---
title: Big-step verification
hide:
  - toc
---

# Big-step verification

`POST /api/v1/sessions/bigstep` checks a whole theory with Isabelle's own build, in a process of its
own: no session, no lease ([the endpoint](../endpoints/big-step.md#post-sessions-bigstep)).

## What it composes

| Part | What it does |
|---|---|
| The name checks | validates `field` and `theory_name`; refuses a name Isabelle declares global (`Main`, `Pure`, …) |
| The waits | a build slot and the same text's earlier build; `timeout` covers them |
| Memory admission | a fresh reading, again once the slot is held |
| The build | Isabelle's `process_theories` as its private `Draft` session; no ROOT, no build database kept |
| The strict check | strict mode: refuses `sorry`, the cheat words, unnamed goals, facts resting on an oracle (quickcheck's generator equations excepted) |
| The kill | at the deadline, with its Poly/ML process; a kill by signal 9 is no verdict |
| A cache | by the text, the name, the field, the dependencies and the mode |

## Workflow

```mermaid
flowchart LR
  post["POST …/bigstep"] --> names{"the name<br/>checks"}
  names -->|"422 invalid_request<br/>422 theory_name_refused"| n1["state=unchanged<br/>retry=change_input"]
  names -->|"Isabelle's global-theory<br/>table not read: 200,<br/>nothing checked"| n2["state=unchanged<br/>retry=safe"]
  names -->|ok| wait{"a build slot,<br/>the same text's build,<br/>memory admission"}
  wait -->|"409 bigstep_busy:<br/>the timeout ran out first"| w1["state=unchanged<br/>retry=after_seconds"]
  wait -->|"409 bigstep_busy for the<br/>memory check;<br/>503 memory_pressure"| w2["state=unchanged<br/>retry=unknown"]
  wait -->|admitted| build{"Isabelle's<br/>process_theories<br/>(+ the strict check)"}
  build -->|"built: theory_verified"| ok["success:<br/>no state, no retry"]
  build -->|"a proof or the strict check failed;<br/>or the prover reached its heap cap"| b1["200<br/>state=unchanged<br/>retry=change_input"]
  build -->|"timed out after short waits:<br/>it had its full time"| b2["200<br/>state=unchanged<br/>retry=larger_timeout"]
  build -->|"timed out after long waits:<br/>503 bigstep_time_cut"| b3["state=unchanged<br/>retry=unknown"]
  build -->|"killed by signal 9: 503 memory_pressure<br/>(the OOM-kill count rose)<br/>or 503 build_killed"| b4["state=unchanged<br/>retry=unknown"]
```

## States

--8<-- "states/big-step.md"

!!! note "Not drawn"
    - `state=rolled_back`, `state=kept`, `state=reset`, `state=discarded`: a build changes no session, so a failure leaves the state unchanged.
    - `state=unknown`, `retry=check_state`: only the server's own uncaught-error answer (500 `internal_error`), which any route can give.
    - `retry=new_session`, `retry=never`: big-step uses no session and refuses nothing for good; a refused name is `change_input`.

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 11: a `theory_name` that names one of Isabelle's own theories is refused before any build.

```http
POST /api/v1/sessions/bigstep

{"theory_name": "Main", "theory": "theory Main imports Main begin end"}
```

```json
{"error": "theory_name_refused",
 "detail": "theory_name 'Main' is the name of one of Isabelle's global theories: …",
 "state": "unchanged", "retry": "change_input"}
```

## Read more

| About | Where |
|---|---|
| The rule in force | [4.4 Small-step and big-step](../overview/rules-in-force.md) |
| A build's memory error | [Memory](../memory.md#the-designs), §7 |
