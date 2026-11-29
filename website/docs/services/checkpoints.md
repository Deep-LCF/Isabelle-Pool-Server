---
title: Checkpoints, rollback and restore
hide:
  - toc
---

# Checkpoints, rollback and restore

Three routes move a session's document back: `POST …/checkpoints` saves a checkpoint,
`POST …/checkpoints/{checkpoint_id}/restore` returns to one, and `POST …/rollback` removes the last
step ([the endpoints](../endpoints/small-step.md#control)).

## What it composes

- **The document's edit chain** in the gateway: a checkpoint names a point of it, a restore and a
  rollback return to an earlier point.
- **Ids unique for the gateway's life:** a checkpoint id is never reused. A document load drops the
  session's checkpoints; a restore of a dropped one answers 404 `checkpoint_unknown` and says so.
- **The limit of a rollback:** it removes steps sent after a document load, never the load itself
  (409 `nothing_to_roll_back`).
- **The death check** around each call: a prover found dead ends the session.

## Workflow

Before it runs, the session's lease and lock are checked (a save is no edit, so a fill job does
not refuse it):

```mermaid
flowchart LR
  req["POST …/checkpoints<br/>…/restore · …/rollback"] --> pre{"refused?"}
  pre -->|"403 lease_invalid"| r1["state=unchanged<br/>retry=never"]
  pre -->|"409 session_busy;<br/>409 fill_in_flight<br/>(restore, rollback)"| r2["state=unchanged<br/>retry=after_seconds"]
  pre -->|"422 invalid_request"| r3["state=unchanged<br/>retry=change_input"]
  pre -->|"504: its wait expired<br/>before it started"| r4["state=unchanged<br/>retry=safe"]
  pre -->|"404 session_gone"| r5["state=discarded<br/>retry=new_session"]
```

Each route:

```mermaid
flowchart LR
  save["save"] -->|"saved"| id["a new checkpoint_id,<br/>never reused"]
  save -->|"not saved: 502<br/>checkpoint_not_saved"| ns["state=unchanged<br/>retry=safe"]
  restore["restore"] -->|"an id this<br/>session still has"| restored["success: the document<br/>as at the checkpoint"]
  restore -->|"a document load dropped it:<br/>404 checkpoint_unknown"| cu["state=unchanged<br/>retry=never"]
  restore -->|"the restore failed:<br/>502 backend_error"| be["state=unknown<br/>retry=check_state"]
  rollback["rollback"] -->|"a step after<br/>the last load"| rolled["success: the last<br/>step removed"]
  rollback -->|"only the load is left:<br/>409 nothing_to_roll_back"| nr["state=unchanged<br/>retry=never"]
  dead["any of the three:<br/>the prover found dead"] -->|"404 session_gone,<br/>or 503 memory_pressure"| died["state=discarded<br/>retry=unknown"]
```

## States

--8<-- "states/checkpoints.md"

!!! note "Not drawn"
    - `state=rolled_back`, `state=kept`, `state=reset`: a rollback that works answers 200 with no `state`; no failure of these routes rolls back, keeps or resets a text.
    - `retry=larger_timeout`: these routes take no timeout of the caller's; a wait that expires answers 504 with `retry=safe` (it never ran) or `retry=check_state` (it ran: the state is unknown).

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 12: a checkpoint saved and restored, then a document load that drops it.

```http
POST /api/v1/sessions/{session_id}/checkpoints
X-Lease-Id: {lease_id}
```

```json
{"checkpoint_id": 1, "timestamp": 1764400000.0}
```

(The id and the time are the gateway's; the tour reads the id from the answer.)

After a step, `POST …/checkpoints/1/restore` answers `{"success": true, "checkpoint_id": 1, …}`.
After a new `PUT …/document`, the same restore answers 404:

```json
{"error": "checkpoint_unknown", "detail": "…", "state": "unchanged", "retry": "never",
 "checkpoint_id": 1}
```

## Read more

- [The caller contract](../overview/rules-in-force.md#43-the-caller-contract-owner-2026-11-17): a
  rollback never removes a document load, checkpoint ids are never reused.
