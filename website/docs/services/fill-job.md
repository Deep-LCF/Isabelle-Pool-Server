---
title: The fill job
hide:
  - toc
---

# The fill job

A server-side job on every `sorry` of a text: it attacks each in stages, patches the proofs it
finds into `patched_text`, and loads that once at the end to confirm them
([the endpoints](../endpoints/small-step.md#post-sessions-session_id-fill_sorries); the LSP tools
`isabelle_fill_sorries`, `isabelle_fill_status`, `isabelle_fill_cancel`).

## What it composes

| Part | What it does | Request field |
|---|---|---|
| Document load | loads the text; one target per `sorry`; a call that changes the document answers 409 `fill_in_flight` meanwhile | `text` |
| try0 | Isabelle's own methods on the goal | `try0_s` |
| nitpick | a counterexample search when try0 fails | `nitpick_s` |
| Sledgehammer | per subgoal, under the server-wide slots | `timeout_s` |
| Isar retry | once, when a proof did not reconstruct | `isar` |
| Intro split | one leaf per subgoal, with a second pass on the leaves | `split` |
| Helper sessions | siblings with the same imports share the targets | `parallel` |
| The sorry check | a proof is `proved` only when its own closed theorem holds no `skip_proof` | — |
| The budget | the job's wall time, parking included; cut work says so (`cut_by`) | `max_total_s` |
| The final load | loads `patched_text` once; confirms the rows; Isabelle's record gives each lemma its verdict | — |

## Workflow

The job's life (`status`) and who stopped it (`stopped_by`):

```mermaid
flowchart TD
  post["POST …/fill_sorries: the<br/>text loads, every sorry is<br/>a target"] -->|202| queued["status=queued"]
  post -->|"200: no sorry in the text"| none["status=done"]
  queued --> running["status=running: pass 1,<br/>each target through its<br/>stages"]
  running --> split{"split skeletons with<br/>leaves?"}
  split -->|yes| pass2["pass 2: the leaves"]
  split -->|no| final["the final load of<br/>patched_text"]
  pass2 --> final
  final --> done["status=done"]
  running -->|"stopped_by=cancel: DELETE<br/>…/fill_sorries"| cancelled["status=cancelled"]
  running -->|"stopped_by=release<br/>stopped_by=close<br/>stopped_by=reap"| cancelled
  running -->|"stopped_by=memory_error<br/>stopped_by=session_lost"| error["status=error"]
  running -->|"the job's own exception"| error
```

One target, stage by stage (`stage` is the stage that settled the row, `outcome` its result):

```mermaid
flowchart TD
  target["a sorry"] --> try0["try0"]
  try0 -->|"a method closes it"| p0["outcome=proved<br/>stage=try0"]
  try0 -->|"no method"| nitpick["nitpick"]
  nitpick -->|"a genuine counterexample"| f["outcome=false<br/>stage=nitpick"]
  nitpick -->|"none found"| hammer["Sledgehammer, per subgoal"]
  hammer -->|"a proof whose theorem<br/>holds no skip_proof"| p1["outcome=proved<br/>stage=sledgehammer"]
  hammer -->|"the proof found rests on a<br/>sorry"| r["outcome=rests_on_sorry"]
  hammer -->|"a proof that did not<br/>reconstruct"| isar["one Isar retry"]
  isar -->|"proved"| p2["outcome=proved<br/>stage=isar"]
  hammer -->|"some subgoals proved"| partial["outcome=partial"]
  hammer -->|"no proof<br/>out of time<br/>an error<br/>no open goal"| fail["outcome=none<br/>outcome=timeout<br/>outcome=error<br/>outcome=not_run"]
  fail --> intro{"an intro split with two<br/>leaves or more?"}
  intro -->|"some leaves proved in pass<br/>2"| sp["outcome=split<br/>stage=split"]
  intro -->|"no leaf proved: reverted"| fail
  wait["not reached yet, while the<br/>job runs"] --> pending["outcome=pending"]
  cut["not tried: the budget, a<br/>stop, the job's error"] --> skipped["outcome=skipped<br/>cut_by=max_total_s<br/>cut_by=job_error<br/>cut_by=load_failed, or the<br/>stop's word"]
```

The final load, and the lemmas' verdicts:

```mermaid
flowchart TD
  end_["the job's end"] --> kept{"a proof kept in<br/>patched_text?"}
  kept -->|no| nn["final_check.status=not_needed"]
  kept -->|yes| may{"may a load start?"}
  may -->|"no:<br/>final_check.cause=max_total_s<br/>final_check.cause=memory_error<br/>final_check.cause=release<br/>final_check.cause=close<br/>final_check.cause=reap<br/>final_check.cause=session_lost"| nr["final_check.status=not_run"]
  may -->|yes| run["final_check.status=running:<br/>load patched_text"]
  run -->|"every kept proof loads"| ok["final_check.status=confirmed"]
  run -->|"Isabelle rejects a row:<br/>dropped, loaded again"| again{"the second load"}
  again -->|"confirms"| dd["final_check.status=dropped"]
  again -->|"still rejects:<br/>final_check.cause=second_check"| nc["final_check.status=not_confirmed"]
  run -->|"the load fails or times<br/>out:<br/>final_check.cause=load_failed"| nc
  run -->|"the job's own exception:<br/>final_check.cause=job_error"| nc
  ok --> lemmas["lemmas: Isabelle's record<br/>of each stored fact"]
  dd --> lemmas
  lemmas --> v1["verdict=proved"]
  lemmas --> v2["verdict=rests_on_sorry"]
  lemmas --> v3["verdict=cannot_be_read:<br/>cause=failed_proof<br/>cause=unnamed<br/>cause=read_failed"]
  late["a proof landed after the<br/>load fixed its text"] -->|"lemmas: null"| lp["final_check.cause=late_proof"]
```

## States

--8<-- "states/fill-job.md"

!!! note "Not drawn"
    - `cut_by=memory_error`, `cut_by=cancel`, `cut_by=release`, `cut_by=close`, `cut_by=reap`, `cut_by=session_lost`: a row cut by a stop carries the stop's own word, drawn above as `stopped_by`.

A caller reads these words, never the `error` or `reason` texts. A job being stopped says
`stopping: true` with an ETA of 0: poll it, do not submit it again.

## Example

From the [feature tour](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/features.ipynb),
section 10: one `sorry` that try0 closes, with the later stages off.

```http
POST /api/v1/sessions/{session_id}/fill_sorries
X-Lease-Id: {lease_id}

{"text": "theory TourF imports Main begin\nlemma f1: \"rev (rev xs) = xs\"\n  sorry\nend\n",
 "timeout_s": 10, "max_total_s": 60, "isar": false, "split": false}
```

The answer is 202 with the job's body (`status: queued` or `running`). Polled with
`GET …/fill_sorries` until it ends, it reads (the fields the tour checks and prints; the rest left
out):

```json
{
  "status": "done",
  "filled": 1,
  "results": [{"stage": "try0", "outcome": "proved"}],
  "patched_text": "theory TourF imports Main begin\nlemma f1: \"rev (rev xs) = xs\"\n  …\nend\n"
}
```

## Read more

| About | Where |
|---|---|
| The rule in force | [4.6 The fill job and the sorry check](../overview/rules-in-force.md) |
| The LSP server, whose advice reads these fields | [LSP server](../mcp/lsp/overview.md) |
