---
title: Heap images
hide:
  - toc
---

# Heap images

A heap image is a saved Isabelle session state: sessions start on it instead of loading its
theories again. IPS builds verified per-project heaps on request and checks at every session start
that a project heap is still current ([the endpoints](../endpoints/heap-images.md)).

## What it composes

- **Isabelle's `Build.build`** of one session with its heap stored, through the component's tool
  `isabelle ips_build_heap`.
- **The manifest:** the theory files with their hashes, the ROOT text, a fingerprint and the
  build log's tail (`GET /api/v1/heaps/{task_group}/{project}`).
- **Task groups:** each heap belongs to one group; a heap of another group is refused
  (403 `heap_cross_group`). The destructive routes need the admin token.
- **The staleness check** at every session start on a project heap: Isabelle's own `build -n`
  (no build) says whether the heap is current; a stale one is refused (422 `heap_not_ready`).
- **Memory admission** before a build, on a fresh reading.

## Workflow

A build:

```mermaid
flowchart LR
  build["POST /api/v1/heaps/build"] --> pre{"refused?"}
  pre -->|"422 invalid_request<br/>(a project outside<br/>the allowed roots)"| p1["nothing built<br/>retry=change_input"]
  pre -->|"409 heap_build_in_progress"| p2["nothing built<br/>retry=after_seconds"]
  pre -->|"409 heap_busy<br/>503 memory_pressure"| p3["nothing built<br/>retry=unknown"]
  pre -->|"403 heap_cross_group"| p4["nothing built<br/>retry=never"]
  pre -->|no| b["status=building:<br/>Isabelle's Build.build,<br/>the heap stored"]
  b -->|"built"| ready["status=ready"]
  b -->|"422 heap_build_failed<br/>422 heap_rejected"| failed["status=failed<br/>retry=change_input"]
```

A session that starts on it, and the reads:

```mermaid
flowchart LR
  start["a session starts on<br/>a project heap"] --> check{"Isabelle's<br/>build -n"}
  check -->|current| use["the session starts"]
  check -->|"not current:<br/>422 heap_not_ready"| stale["status=stale<br/>retry=change_input"]
  check -->|"no answer:<br/>502 heap_check_failed"| cf["retry=unknown"]
  get["GET or DELETE …/heaps/<br/>{task_group}/{project}"] -->|"404 heap_not_found"| nf["retry=change_input (GET)<br/>retry=never (DELETE)"]
  get -->|"500 heap_error"| he["retry=check_state"]
```

## States

--8<-- "states/heap-images.md"

!!! note "Not drawn"
    - `retry=safe`, `retry=larger_timeout`, `retry=new_session`: no heap route answers them; a heap build takes no timeout of the caller's and holds no session.

## Example

The heap pool's own tests (`tests/heaps/test_heap_pool.py`) follow one heap through its states: a
build ends `ready`; a changed theory file makes the session start's check read it `stale`; a
failed build ends `failed`. Through the API (`client/heaps.py`):

```http
POST /api/v1/heaps/build

{"task_group": "alpha", "project": "/app/examples/heap_demo_project"}
```

The answer is the heap's record (`HeapEntryResponse`), for example:

```json
{"task_group": "alpha", "project": "/app/examples/heap_demo_project",
 "session_name": "…", "status": "ready", "fingerprint": "…", "built_at": 1764400000.0,
 "build_log_tail": "…"}
```

## Read more

- [Install](../install/index.md), A4 and B7: prebuild heaps.
- The LSP MCP tools `isabelle_build_heap` and `isabelle_heap_status`
  ([its tools](../mcp/lsp-tools.md)).
