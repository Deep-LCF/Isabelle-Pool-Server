---
title: Architecture
sources:
  - docs/ARCHITECTURE.md
  - docs/DESIGN_CHOICES.md
---

# Architecture

The code's layers, its key files and how they run together.
[Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/ARCHITECTURE.md).

## The layers

| Layer | Where | What it does |
|---|---|---|
| Scala/ML backend | `server/repl/` | wraps Isabelle as an interactive REPL through Isabelle/Scala and Isabelle/ML; state queries run as PIDE overlay `Query_Operation`s, with no document edits |
| FastAPI server | `server/` | the HTTP service: session pooling, leases, memory admission, small-step and big-step verification, Sledgehammer, checkpoints, the heap pool, metrics |
| Async Python client | `client/` | the SDK for callers (`PoolAsyncClient`); httpx only, and it never imports server code |
| MCP servers | `mcp_servers/` | the agent bridges on the client: `stepwise/` (chunk-centric) and `lsp/` (file sync) |

## How a call runs

```mermaid
flowchart LR
  call["an HTTP call"] --> mw["middleware:<br/>request id, logging"]
  mw --> lease["lease check and<br/>the session's lock"]
  lease --> worker["the session's worker thread<br/>(ThreadedBackend)"]
  worker -->|Py4J| jvm["the shared gateway JVM"]
  jvm --> pide["the session's PIDE document<br/>and Poly/ML prover"]
  pide --> answer["the answer, or a failure<br/>with state and retry"]
```

## Technology

| Part | Choice |
|---|---|
| Theorem prover | Isabelle 2026 (`ISABELLE_VERSION`, default `Isabelle2026`); heaps are version-locked |
| Python | 3.12 in Docker; 3.11+ for local development |
| Scala | Scala 3, compiled by Isabelle itself (`isabelle scala_build`) |
| Interop | Py4J, to one shared gateway JVM |
| Web | FastAPI and Uvicorn; `httpx` in the client |
| Metrics | `prometheus-client` and `prometheus-fastapi-instrumentator`; Prometheus, Grafana and cAdvisor in compose |
| MCP | `mcp>=1.14.1,<2` |
| Checks | `ruff`, `pylint`, `mypy`; `pytest` |

## Key files

| File | What it holds |
|---|---|
| `server/app/main.py` | the FastAPI app, its lifespan, middleware and exception handlers |
| `server/app/api/v1/routes/*.py` | the endpoints, one module per concern |
| `api/v1/tags.py` | the operations' tags and the five categories |
| `server/app/sessions/session_manager.py` | the session pool and the leases |
| `server/app/smallstep/session.py` | per-session state, small-step execution, checkpoints, rollback |
| `server/app/bigstep/build_verify.py` | big-step verification through Isabelle's `process_theories` |
| `server/app/gateway/repl_backend_gateway.py` | starts the gateway JVM and the Py4J bridge |
| `server/app/core/config.py` | the settings models, read once at the start |
| `server/repl/src/ml/` | the ML side, one file per function, listed by `server/repl/thys/init.thy` |
| `server/repl/etc/build.props` | the component's build: `isabelle scala_build` writes `server/repl/lib/repl.jar` |

## At run time

| Mechanism | In short |
|---|---|
| Lifespan | builds the `SessionManager`, warms `ISABELLE_INITIAL_SESSIONS` sessions, starts the cleanup task |
| Session pool | warm sessions in an `OrderedDict`; each wraps a `ThreadedBackend`, one worker thread for its Py4J calls |
| Gateway | one shared JVM started by `isabelle scala`; its output in `logs/gateway-jvm.log` |
| Gateway recovery | a dead or wedged JVM is rebuilt on the next request; `GET /readyz` answers 503 meanwhile |
| Leases | one lease per session (`X-Lease-Id`); an abandoned one is closed after `ISABELLE_MAX_LEASE_AGE` |
| Memory gate | every design is in [Memory](../memory.md) |
| Wall budgets | a request `timeout` is a JVM wall budget: an expired command is rolled back (a timed-out incremental `PUT …/document` is kept in the permissive mode, until `ISABELLE_KEEP_MAX_S`); Python waits that budget plus `ISABELLE_TIMEOUT_BACKEND_GRACE` |
| Sledgehammer | a PIDE overlay on the current goal, bounded by `ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER` |
| Big-step | `BuildVerifier` and Isabelle's `process_theories`; results cached |
| Heap pool | per-project heaps through `isabelle ips_build_heap`, stale when Isabelle's `build -n` says so |

## What imports what

```mermaid
flowchart LR
  mcp["mcp_servers"] -->|imports| client["client"]
  server["server"]
  client -.->|HTTP only| server
```

`client` imports nothing from this repository, `mcp_servers` imports `client` only, and `server`
imports neither; inside `server/app` a module imports only from its own layer and the layers
below it (Import Linter). The full file map:
[File structure on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/ARCHITECTURE.md#file-structure).
