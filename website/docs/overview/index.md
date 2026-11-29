---
title: System overview
sources:
  - docs/DESIGN_CHOICES.md
  - docs/ARCHITECTURE.md
---

# System overview

Three tiers and two agent bridges; every prover runs under one shared gateway JVM, and builds run
as processes of their own.

```mermaid
flowchart TB
  subgraph callers["Callers"]
    agent["LLM agent"]
    script["Training or evaluation script"]
  end
  subgraph mcp["MCP servers (mcp_servers/)"]
    stepwise["stepwise: chunk-centric"]
    lsp["lsp: file sync"]
  end
  client["Async Python client (client/)"]
  subgraph server["FastAPI server (server/app/)"]
    api["HTTP layer: routes, the caller contract"]
    pool["Session pool: leases, one operation per session"]
    memory["Memory: admission, relief, the facts"]
    fill["Fill job, Sledgehammer slots"]
    builds["Big-step and heap builds"]
  end
  subgraph jvm["Gateway JVM (server/repl/, Scala)"]
    gateway["Py4J gateway: one backend per session"]
    pide["Isabelle/PIDE headless sessions"]
  end
  subgraph provers["Provers"]
    poly["Poly/ML: Isabelle/ML, one process per session"]
    tools["isabelle ips_process_theories, ips_build_heap"]
  end
  agent --> stepwise & lsp
  stepwise & lsp --> client
  script --> client
  client -->|HTTP| api
  api --> pool & builds
  pool --> memory
  pool --> fill
  pool -->|Py4J| gateway
  gateway --> pide --> poly
  builds --> tools
```

| Part | Its rule |
|---|---|
| HTTP layer | every non-2xx answer has one body: `error`, `detail`, `state`, `retry`; a failed step, chunk, document or big-step is a 200 with `state`, `retry` and `note` ([the caller contract](rules-in-force.md)) |
| Session pool | one lease holder per session; one operation per session at a time |
| Memory | measured, never estimated; one relief procedure closes idle unleased sessions ([Memory](../memory.md)) |
| Gateway | one JVM for every session; state queries are PIDE overlay queries, which edit no document |
| Provers | Isabelle's, as distributed: IPS uses Isabelle's own mechanisms and rebuilds none |

## Two modes

| Mode | `ISABELLE_ALLOW_ML_COMMANDS` | What a verdict means |
|---|---|---|
| permissive (the default) | true | Isabelle's own verdict; ML runs as in Isabelle, so a theory can change its own verdict, and a caller runs code as the server's account |
| strict | false | ML, file IO, `axiomatization`, the cheat words and unnamed goals are refused; in a step `sorry` stays a flagged placeholder and a fact resting on another oracle fails the step; big-step also refuses `sorry`. Best effort, with two known holes: a step read after a document that ends inside an open literal (`SRV-36`), a theory imported by path (`SRV-37`); not a guard against an adversarial agent |

`GET /` and every step, chunk and big-step answer say the mode (`ml_mode`).

| Read on | For |
|---|---|
| [Architecture](architecture.md) | the code's layers, key files and run-time mechanisms |
| [The rules in force](rules-in-force.md) | sessions, leases, the caller contract, small-step and big-step, Sledgehammer, the fill job |
| [Compound services](../services/index.md) | each multi-step service, its workflow and its words |
