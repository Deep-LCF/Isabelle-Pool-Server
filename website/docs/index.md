---
title: Isabelle Pool Server
---

# Isabelle Pool Server

The Isabelle Pool Server (IPS) runs the [Isabelle](https://isabelle.in.tum.de/) theorem prover as a
managed, concurrent service: a pool of warm proof sessions behind a REST API, with leases, memory
admission and Prometheus metrics, and two MCP servers for LLM agents. It is the Isabelle counterpart
of [Kimina Lean Server](https://github.com/project-numina/kimina-lean-server). It runs Isabelle2026
as Isabelle distributes it.

## Three uses on one core

<div class="grid cards" markdown>

-   **A training and evaluation environment** for LLM provers

    ---

    Small steps with checkpoints and rollback, one proof chunk in one call (`verify_chunk`), and
    whole theories through Isabelle's own build (big-step).
    [Small-step endpoints](endpoints/small-step.md) · [Big-step](services/big-step.md)

-   **A verification service** for single theories or batch work

    ---

    Result caching, prebuilt heap images and parallel sessions. The batch loop lives in the client
    or the MCP layer: the server has no job queue.
    [Heap images](services/heap-images.md) · [The fill job](services/fill-job.md)

-   **A platform for many concurrent agents**

    ---

    The MCP servers give each agent its own session on a shared pool. Agents are isolated from each
    other, not coordinated. The server has no authentication: run it on a trusted network only.
    [MCP servers](mcp/index.md)

</div>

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

Every answer that fails or does nothing tells the caller why, what it left (`state`) and whether a
retry helps (`retry`): see [the failure answer](endpoints/index.md#the-failure-answer).

## Latest news

--8<-- "news.md"

[All news](blog/index.md) · [Version history](changelog.md)
