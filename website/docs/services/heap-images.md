---
title: Heap images
hide:
  - toc
---

# Heap images

A heap image is a saved Isabelle session state that sessions start on. IPS builds verified
per-project heaps and checks at every session start that one is still current
([the endpoints](../endpoints/heap-images.md)).

## What it composes

| Part | What it does |
|---|---|
| The build | Isabelle's `Build.build` of one session, its heap stored (`isabelle ips_build_heap`) |
| The manifest | theory files with their hashes, the ROOT text, a fingerprint, the log's tail |
| Task groups | each heap belongs to one group; a session start on another group's is refused (403 `heap_cross_group`) |
| The staleness check | Isabelle's own `build -n` at every session start; a stale heap is refused (422 `heap_not_ready`) |
| Memory admission | a fresh reading before a build |

## Workflow

A build:

```mermaid
flowchart LR
  build["POST /api/v1/heaps/build"] --> pre{"refused?"}
  pre -->|"422 invalid_request<br/>(a project outside<br/>the allowed roots)"| p1["nothing built<br/>retry=change_input"]
  pre -->|"409 heap_build_in_progress"| p2["nothing built<br/>retry=after_seconds"]
  pre -->|"409 heap_busy<br/>503 memory_pressure"| p3["nothing built<br/>retry=unknown"]
  pre -->|no| b["status=building:<br/>Isabelle's Build.build,<br/>the heap stored"]
  b -->|"built"| ready["status=ready"]
  b -->|"422 heap_build_failed<br/>422 heap_rejected"| failed["status=failed<br/>retry=change_input"]
```

A session that starts on it, and the reads:

```mermaid
flowchart LR
  start["a session starts on<br/>a project heap"] --> find{"the heap,<br/>in the session's group?"}
  find -->|"another group's:<br/>403 heap_cross_group"| xg["no session<br/>retry=never"]
  find -->|"status=building:<br/>422 heap_not_ready"| wait["no session<br/>retry=after_seconds"]
  find -->|"ready"| check{"Isabelle's<br/>build -n"}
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

| About | Where |
|---|---|
| Prebuild heaps | [Install](../install/index.md), A4 and B7 |
| The LSP tools `isabelle_build_heap`, `isabelle_heap_status` | [lsp tools](../mcp/lsp/tools.md) |
