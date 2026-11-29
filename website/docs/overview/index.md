---
title: System overview
---

# System overview

IPS has three tiers and two agent bridges. A caller (a training loop, an evaluation script, an
agent through an MCP server) talks HTTP to the FastAPI server. The server keeps a pool of
sessions; each session holds one Isabelle prover. All provers run under one shared gateway JVM,
which the server reaches through Py4J. Big-step and heap builds run Isabelle's own build tools as
separate processes, outside the pool.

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
    fill["Fill job, sledgehammer slots"]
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

- **The HTTP layer** answers every failure with one body: `error`, `detail`, `state` and `retry`
  ([the caller contract](rules-in-force.md#43-the-caller-contract-owner-2026-11-17)).
- **The session pool** gives each session to one lease holder at a time, and runs one operation per
  session at a time ([leases](rules-in-force.md#42-leases-and-one-operation-per-session)).
- **Memory** is measured, never estimated: a create or a build is admitted on a fresh reading, and
  one relief procedure closes idle unleased sessions ([Memory](../memory.md)).
- **The gateway** is one JVM for all sessions. State queries run as PIDE overlay queries, which edit
  no document.
- **The provers** are Isabelle's, as distributed. IPS uses Isabelle's own mechanisms (its session
  start, query operations, header reader and build) and does not rebuild them.

## Two modes

| Mode | Setting | What a verdict means |
|---|---|---|
| permissive (the default) | `ISABELLE_ALLOW_ML_COMMANDS=true` | Isabelle's own verdict. ML is allowed, as in Isabelle, so a theory can change its own verdict, and any caller runs code as the server's account. |
| strict | `ISABELLE_ALLOW_ML_COMMANDS=false` | Best effort, with known holes: ML, file IO, cheat words and oracles are refused. It is not a guard against an adversarial agent. |

`GET /` and every step, chunk and big-step answer report the mode (`ml_mode`). The
[statements page](../statements.md) says more.

## Read on

- [Architecture](architecture.md): the code's layers, files and how they run together
  (`docs/ARCHITECTURE.md`).
- [The rules in force](rules-in-force.md): sessions, leases, the caller contract, small-step and
  big-step, Sledgehammer and the fill job (`docs/DESIGN_CHOICES.md` §4).
- [Compound services](../services/index.md): the services that compose several steps, each with its
  workflow and the words its answers carry.
