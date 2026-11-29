---
title: Compound services
---

# Compound services

A compound service is a server feature that composes several other steps: a load, a check, a
search, a rollback, a build. Each page below says what the service composes, draws its workflow,
lists the words its answers carry (the state table, generated from the code) and gives one worked
example.

| Service | What it composes | Its endpoints |
|---|---|---|
| [The fill job](fill-job.md) | a document load, try0, nitpick, Sledgehammer, an Isar retry, an intro split with a second pass, parallel helper sessions, the slots, the final load and Isabelle's per-lemma record | `POST`, `GET`, `DELETE …/fill_sorries` |
| [Document sync](document-sync.md) | the text diff or the reset path, the report, kept runs, the strict check and its reset | `PUT …/document` |
| [`verify_chunk`](verify-chunk.md) | one insert, the per-command report, the rollback of a failed chunk | `POST …/verify_chunk` |
| [Checkpoints, rollback and restore](checkpoints.md) | the document's edit chain, checkpoint ids unique for the gateway's life | `POST …/checkpoints`, `…/restore`, `…/rollback` |
| [Big-step verification](big-step.md) | the name checks, the build slots, memory admission, Isabelle's `process_theories`, the strict check theory, the kill at the deadline | `POST /api/v1/sessions/bigstep` |
| [Sledgehammer](sledgehammer.md) | an overlay query, the server-wide slots, the solvers' memory, the check of each proof found | `POST …/sledgehammer`, `…/sledgehammer_at` |
| [Heap images](heap-images.md) | Isabelle's `Build.build`, the manifest, task groups, the staleness check at each session start | `/api/v1/heaps…`, `/api/v1/heap_groups…` |
| [Session pool and memory](session-pool-and-memory.md) | create, acquire, release, close, leases, admission, relief, the sweep | `/api/v1/sessions…`, `GET /api/v1/memory` |
| [`/diagnostic`](diagnostic.md) | a read-only command under an allowlist, Isabelle's query operations | `POST …/diagnostic` |
| [MCP-side services](mcp-side.md) | scratch sessions, fan-out over the pool, chunk verification | the MCP tools `verify_batch`, `isabelle_multi_attempt`, `isabelle_run_code`, `isabelle_sync` |

## How to read a diagram

A diagram names an answer's word as `field=word`, for example `state=rolled_back` or
`retry=larger_timeout`: the field as the page's state table names it, then the value. A test
(`tests/repo/test_website.py`) checks every such word against the code, and checks that every word
of the page's table is in a diagram or in the page's "Not drawn" list, with the reason.

Every session route also has the answers of the caller contract that no service adds: a missing or
wrong lease (403 `lease_invalid`), an unknown or ended session (404 `session_not_found`,
`session_gone`), a busy session (409 `session_busy`) and a request the schema refuses (422
`invalid_request`). The [endpoint pages](../endpoints/index.md) list each route's own failure
answers.
