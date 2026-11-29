---
title: Isabelle Pool Server
---

# Isabelle Pool Server

The [Isabelle](https://isabelle.in.tum.de/) theorem prover as a managed, concurrent service: a pool
of warm proof sessions behind a REST API, and two MCP servers for LLM agents.

| Use | What IPS gives it | Start with |
|---|---|---|
| Training and evaluating LLM provers | small steps with checkpoints and rollback, one proof chunk per call, whole theories through Isabelle's build | [Small-step endpoints](endpoints/small-step.md), [Big-step](services/big-step.md) |
| Verifying single theories or batches | result caching, prebuilt heap images, parallel sessions (the batch loop is the client's) | [Heap images](services/heap-images.md), [The fill job](services/fill-job.md) |
| Many concurrent agents | each agent its own session on a shared pool; isolated, not coordinated; no authentication, so a trusted network only | [MCP servers](mcp/index.md) |

## Where to start

| If you want to | Read |
|---|---|
| see how the parts fit | [System overview](overview/index.md) |
| install a server | [Install](install/index.md), then [Operate and monitor](install/operate.md) |
| call the API | [Endpoints](endpoints/index.md) and the [interactive reference](endpoints/reference.html) |
| understand a multi-step service | [Compound services](services/index.md) |
| connect an agent | [MCP servers](mcp/index.md) and the [showcase](mcp/showcase.md) |
| know how memory is managed | [Memory](memory.md) |
| know what a verdict means, and what is open | [Open issues and statements](statements.md) |
| change the code | [Development](development.md) |

Every failure answer says why, what the call left (`state`) and whether a retry helps (`retry`):
[the failure answer](endpoints/index.md#the-failure-answer).

## Latest news

--8<-- "news.md"

[All news](blog/index.md) · [Version history](changelog.md)
