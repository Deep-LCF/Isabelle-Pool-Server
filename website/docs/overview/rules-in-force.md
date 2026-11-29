---
title: The rules in force
sources:
  - docs/DESIGN_CHOICES.md
---

# The rules in force

The rules that hold today, one row per section of the design record's part 4.
[Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#4-the-rules-in-force-moved-here-from-claudemd-2026-11-29).

| § | Rule | In short | Full text |
|---|---|---|---|
| 4.1 | Session management and pooling | a pool of warm sessions; idle ones are closed by the relief, the largest RSS first; past `POOL_SIZE` a create closes idle unleased sessions, the largest first, and answers 503 `pool_full` only when too few are idle | [4.1](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#41-session-management-and-pooling) |
| 4.2 | Leases and one operation per session | one lease per session; a used session starts clean for a new lease; one operation at a time (409 `session_busy`); while a fill job runs, a call that changes the document answers 409 `fill_in_flight` | [4.2](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#42-leases-and-one-operation-per-session) |
| 4.3 | The caller contract | every non-2xx body is `{error, detail, state, retry}`; a failed step, chunk, document or big-step is a 200 with `state`, `retry` and `note`; `retry: unknown` leaves the choice to the caller, and nothing repeats a refused call by itself | [4.3](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#43-the-caller-contract-owner-2026-11-17) |
| 4.4 | Small-step and big-step verification | a small step that times out is rolled back, except a timed-out incremental `PUT …/document` in the permissive mode, kept until `ISABELLE_KEEP_MAX_S`; the strict mode is best effort, with two known holes: a step read after a document that ends inside an open literal (`SRV-36`), a theory imported by path (`SRV-37`); big-step runs Isabelle's `process_theories`, and a build killed by signal 9 is no verdict | [4.4](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#44-small-step-and-big-step-verification) |
| 4.5 | Sledgehammer | an overlay query, so no text is edited; only a proof whose own theorem holds no `skip_proof` is offered, the others are listed in `rests_on_sorry` | [4.5](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#45-sledgehammer) |
| 4.6 | The fill job and the sorry check | stages per `sorry`; per row, Isabelle's oracles of the found proof's own theorem; per lemma, Isabelle's record after the final load of `patched_text` | [4.6](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#46-the-fill-job-and-the-sorry-check-design-a) |
| 4.7 | Caching | session caching for the same imports, off by default | [4.7](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DESIGN_CHOICES.md#47-caching-optional) |

## The caller contract in one figure

```mermaid
flowchart LR
  call["a call that fails<br/>or does nothing"] --> code{"its status"}
  code -->|"non-2xx"| body["a body of four fields:<br/>error · detail<br/>state · retry"]
  code -->|"200: a failed step, chunk,<br/>document or big-step"| result["the result carries<br/>state · retry · note"]
  body --> state["state: what the call left"]
  result --> state
  body --> retry["retry: whether a retry helps"]
  result --> retry
  retry --> caller["the caller decides;<br/>no part of IPS repeats the call"]
```

The words each field takes are on [the endpoints page](../endpoints/index.md#the-failure-answer);
each compound service's page shows which of them its answers use.
