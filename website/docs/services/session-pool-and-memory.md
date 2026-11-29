---
title: Session pool and memory
hide:
  - toc
---

# Session pool and memory

The pool keeps warm Isabelle sessions; a caller creates or acquires one, holds it under a lease,
and releases or closes it ([the endpoints](../endpoints/session-pool.md)). Memory decides whether a
new session or a build may start. Every memory design, with its rule and its reason, is on the
[Memory](../memory.md) page; this page shows how the pool's routes use them.

## What it composes

- **Create, acquire, release, close.** A session has at most one lease (`X-Lease-Id`); a second
  acquire is refused while it is held. A release keeps the session for reuse; a used session that
  goes to a new lease starts clean.
- **One operation per session at a time:** a request waits at most its own budget, then answers
  409 `session_busy` (nothing ran).
- **Admission** on a fresh reading alone, one create at a time, the pool by count.
- **One relief procedure:** idle unleased sessions are closed one at a time, the largest first, a
  fresh reading after each; leased sessions are never closed for memory.
- **The sweep:** the idle reaper, the lease reaper (`ISABELLE_MAX_LEASE_AGE` after the last use),
  the dead-prover discard and the relief at the critical tier.
- **The facts:** `GET /api/v1/memory` gives the reading, the tier, each session's memory and
  expiry, and whether a new session or a build would be admitted now (`admission`, with `reason`).

## Workflow

A new session: a fresh reading, then admission or the relief.

```mermaid
flowchart TD
  create["POST /api/v1/sessions, or POST …/acquire<br/>with no session to reuse"] --> pre{"refused?"}
  pre -->|"422 invalid_request<br/>422 heap_not_ready"| p1["state=unchanged<br/>retry=change_input"]
  pre -->|"503 gateway_unavailable<br/>(the gateway starts)"| p2["state=unchanged<br/>retry=after_seconds"]
  pre -->|no| read["a fresh reading:<br/>memory_state=ok · memory_state=warning<br/>memory_state=critical · memory_state=unknown"]
  read --> admit{"admitted?"}
  admit -->|no| relief["the relief: close idle unleased sessions,<br/>the largest first, a reading after each"]
  relief -->|"reason=pool_full:<br/>503 pool_full"| f1["state=unchanged<br/>retry=unknown"]
  relief -->|"reason=host_floor · reason=memory:<br/>503 memory_pressure"| f2["state=unchanged<br/>retry=unknown"]
  relief -->|"room now"| start
  admit -->|yes| start["start a prover: session_id, lease_id"]
  start -->|"it failed to start:<br/>500 session_start_failed"| s1["state=unchanged<br/>retry=safe"]
```

A session under its lease, and its end:

```mermaid
flowchart LR
  held["leased"] -->|"another lease, or none:<br/>403 lease_invalid"| l1["state=unchanged<br/>retry=never"]
  held -->|"a second operation meanwhile:<br/>409 session_busy"| l2["state=unchanged<br/>retry=after_seconds"]
  held -->|"POST …/release"| pool["idle in the pool,<br/>kept for reuse"]
  held -->|"DELETE …/sessions/{id}"| closed["closed"]
  pool -->|"the idle reaper,<br/>or the relief"| ended["ended"]
  held -->|"the lease reaper; a prover found dead;<br/>a gateway replaced"| ended
  ended -->|"the next call:<br/>404 session_gone"| g["state=discarded<br/>retry=new_session"]
```

The tier `memory_state` is also on every answer, in the `X-Memory-State` header.

## States

--8<-- "states/session-pool-and-memory.md"

!!! note "Not drawn"
    - `state=rolled_back`, `state=kept`, `state=reset`: the pool's routes run no text; the small-step pages draw these.
    - `state=unknown`, `retry=check_state`: only the server's own uncaught-error answer (500 `internal_error`), which any route can give.
    - `retry=larger_timeout`: the pool's routes take no timeout of the caller's.

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 14: the memory facts, with a row for each field asked for.

```http
GET /api/v1/memory?field=HOL-Number_Theory
```

```json
{"state": "ok",
 "memory": {"used_mb": 2100, "limit_mb": 14336, "pressure_pct": 14.6, "source": "cgroup_v2"},
 "admission": {"sessions": {"HOL": {"admit": true, "reason": null},
                            "HOL-Number_Theory": {"admit": true, "reason": null}},
               "build": {"admit": true, "reason": null}}}
```

The numbers are one reading's, and the answer's other fields (each session's memory and expiry,
`safety_net`, …) are left out. The tour checks the tier, the two fields of an admission row and
the row of the field it asked for.

## Read more

- [Memory](../memory.md): every design, its rule and its reason.
- [Session management and pooling](../overview/rules-in-force.md#41-session-management-and-pooling)
  and [leases](../overview/rules-in-force.md#42-leases-and-one-operation-per-session).
