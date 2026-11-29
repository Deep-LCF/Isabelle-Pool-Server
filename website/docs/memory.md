---
title: Memory
sources:
  - docs/MEMORY.md
  - .env.example
---

# Memory

Every memory design of IPS, with its rule and its reason; each row links to its section of the
one source. [Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md).

## The designs

| § | Design | Rule | Reason |
|---|---|---|---|
| [1](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#1-measurement) | Measurement | the cgroup's `memory.current` minus `inactive_file`, else the host's; a create or a build is admitted under `ISABELLE_MEMORY_PRESSURE_THRESHOLD` (85 % in the code; the shipped `.env.example` sets 80) with more than `ISABELLE_MEMORY_MIN_AVAILABLE_MB` free; with a cgroup, the host's available memory must also stay above that floor | the container's limit is what the kernel enforces; reclaimable cache would read as used |
| [2](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#2-per-prover-readings) | Per-prover readings | each prover's heap from Isabelle's statistics stream; its RSS by the pid asked once at its start | the stream needs no prover worker and no begun theory |
| [3](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#3-the-polyml-cap) | The Poly/ML cap | every prover and build runs with `--maxheap` (`ISABELLE_ML_MAXHEAP_MB`, 9216 MB), which `server/repl/Admin/ensure_settings.sh` writes once into the Isabelle user settings: a later change of the setting does not reach it ([to change it](install/operate.md#the-ml-heap-cap)) | the one platform-owned, per-prover limit |
| [4](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#4-admission) | Admission | a create or a build starts only on a fresh reading that admits it; no size estimated; creates one at a time; the pool by count (`ISABELLE_POOL_SIZE`) | the size estimates were 2.3–3.2 times the measured cost and refused early |
| [5](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#5-relief) | Relief | idle unleased sessions closed one at a time, the largest first, a fresh reading after each; never a leased one | what the field does under pressure (the kubelet, Ray): one procedure, one set of rules |
| [6](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#6-solvers) | Solvers | a fixed Sledgehammer slot count (`ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER`); no new solver while critical | solvers run outside every prover's cap and were the largest short-lived users |
| [7](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#7-a-memory-error) | A memory error | decided by the prover's own records only; the failing call undone; 503 `memory_pressure` to that call only | a message's text is what the client's own text can print |
| [8](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#8-a-provers-death-the-gateway-timeouts-kept-runs) | A prover's death | one record, one judge, three answer shapes; a kill by signal 9 is memory only when the OOM-kill count rose | Kubernetes, Docker and systemd set a memory cause only from a memory record |
| [8](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#8-a-provers-death-the-gateway-timeouts-kept-runs) | The gateway, timeouts, kept runs | a gateway out of memory is replaced (`ISABELLE_GATEWAY_FATAL_ON_OOM`), and every session on it ends, leased ones included; a timed-out answer adds the tier and the heap; a kept run ends after `ISABELLE_KEEP_MAX_S` | the caller must never guess why a call failed |
| [9](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#9-kernel-ranking) | Kernel ranking | `oom_score_adj` on the server's children, in the relief's order (Linux, optional) | when the kernel must kill, it kills what the server would close first |
| [10](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#10-no-gc-lever) | No GC lever | the server never asks a prover or the gateway JVM to collect garbage | no counterpart does; with the sharing pass, a full GC can stall a prover for about 37 s |
| [11](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#11-the-sweep-and-the-facts) | The sweep and the facts | a sweep every `ISABELLE_CLEANUP_INTERVAL` (60 s), faster at warning or critical; facts in `GET /api/v1/memory` and `X-Memory-State` | the server gives facts, never advice |
| [14](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/MEMORY.md#14-the-mcp-servers-memory-mechanisms) | The MCP servers | pass the facts through, word the advice, free their own idle sessions first | only the MCP knows its tools and what the agent does with each session |

## The tiers

| Tier | When | What it drives |
|---|---|---|
| `ok` | below `ISABELLE_MEMORY_WARNING_THRESHOLD` (70 %) | nothing |
| `warning` | at or above the warning threshold | a faster sweep; the MCP servers' reminders; the LSP server closes its warm scratch sessions idle for `ISABELLE_MCP_LSP_ADVICE_IDLE_S` (120 s) |
| `critical` | the admission rule refuses | no create, no build, no new solver; the relief runs |
| `unknown` | before the first reading | — |

## A new session

```mermaid
flowchart LR
  create["a create"] --> pool{"the pool, by count:<br/>room now, or after closing<br/>idle unleased sessions?"}
  pool -->|"no"| full["503 pool_full,<br/>nothing closed:<br/>retry: unknown"]
  pool -->|"yes"| read["a fresh reading"]
  read -->|admitted| start["idle sessions closed for the count,<br/>the largest first; the prover starts;<br/>one create at a time"]
  read -->|refused| relief["the relief: close one idle<br/>unleased session, the largest"]
  relief -->|"read again"| read
  relief -->|"none left to close"| refuse["503 memory_pressure:<br/>retry: unknown"]
```

## A call that ran out of memory, or a prover that died

```mermaid
flowchart LR
  call["a call ends badly"] --> alive{"is the prover<br/>alive?"}
  alive -->|"yes, and Poly/ML printed<br/>its out-of-store line"| undo["the call undone;<br/>503 memory_pressure<br/>to that call only"]
  alive -->|"no"| judge["the judge reads the prover's<br/>record once"]
  judge -->|"Poly/ML's memory exit, or a kill<br/>while the OOM-kill count rose"| mem["503 memory_pressure,<br/>the session discarded"]
  judge -->|"another end"| died["prover_died or 404 session_gone,<br/>the session discarded"]
```

With `ISABELLE_ENABLE_MEMORY_MANAGEMENT=false` the admission's memory rule (the pool size still
applies), the relief and the solvers' critical rule are off; the measurement, the facts and the
kernel ranking stay.
