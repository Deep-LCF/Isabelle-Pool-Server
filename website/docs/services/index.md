---
title: Compound services
---

# Compound services

A compound service composes several steps: a load, a check, a search, a rollback, a build. Each
page gives what it composes, its workflow, the words its answers carry and one worked example.

| Service | What it composes | Its endpoints |
|---|---|---|
| [The fill job](fill-job.md) | a load, try0, nitpick, Sledgehammer, an Isar retry, an intro split, helper sessions, the final load, Isabelle's per-lemma record | `POST`, `GET`, `DELETE …/fill_sorries` |
| [Document sync](document-sync.md) | the text diff or the reset path, the report, kept runs, the strict check | `PUT …/document` |
| [Chunk verification](verify-chunk.md) | one insert, the per-command report, the rollback of a failed chunk | `POST …/verify_chunk` |
| [Checkpoints, rollback and restore](checkpoints.md) | the document's edit chain, ids never reused | `POST …/checkpoints`, `…/restore`, `…/rollback` |
| [Big-step verification](big-step.md) | the name checks, the build slots, memory admission, Isabelle's `process_theories`, the strict check theory, the kill at the deadline | `POST /api/v1/sessions/bigstep` |
| [Sledgehammer](sledgehammer.md) | an overlay query, the slots, the solvers' memory, the check of each proof | `POST …/sledgehammer`, `…/sledgehammer_at` |
| [Heap images](heap-images.md) | Isabelle's `Build.build`, the manifest, task groups, the staleness check | `/api/v1/heaps…`, `/api/v1/heap_groups…` |
| [Session pool and memory](session-pool-and-memory.md) | leases, admission, the relief, the sweep | `/api/v1/sessions…`, `GET /api/v1/memory` |
| [Diagnostic](diagnostic.md) | a read-only command under an allowlist, Isabelle's query operations | `POST …/diagnostic` |
| [MCP-side services](mcp-side.md) | scratch sessions, fan-out over the pool, chunk checks | the tools `verify_batch`, `isabelle_multi_attempt`, `isabelle_run_code`, `isabelle_sync` |

## How to read a diagram

| In a diagram | Means |
|---|---|
| `field=word`, e.g. `state=rolled_back` | the answer's field and its value, as the page's state table names them |
| a word in the table but not in a diagram | listed under "Not drawn", with the reason |
| `tests/repo/test_website.py` | checks both against the code |

## Answers every session route can give

| Answer | `state` | `retry` |
|---|---|---|
| 403 `lease_invalid` | `unchanged` | `never` |
| 404 `session_not_found` | `unchanged` | `never` |
| 404 `session_gone` | `discarded` | `new_session` |
| 409 `session_busy` | `unchanged` | `after_seconds` |
| 422 `invalid_request` | `unchanged` | `change_input` |

Each route's own failure answers are on its [endpoint page](../endpoints/index.md).
