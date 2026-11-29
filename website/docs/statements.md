---
title: Open issues and statements
sources:
  - docs/ISSUES.md
  - docs/DESIGN_CHOICES.md
  - deploy/README.md
---

# Open issues and statements

What a verdict from IPS means, what IPS does not protect against, and the work designed but not
built. The open bugs and findings are in the repository's
[`docs/ISSUES.md`](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/ISSUES.md).

| Statement | What it means for a caller | Status |
|---|---|---|
| IPS runs Isabelle as distributed and never patches it; it uses Isabelle's own mechanisms and rebuilds none | a verdict of IPS is Isabelle's verdict, as sound as the Isabelle release it runs | in force |
| An Isabelle bug is recorded and waits for the release that fixes it; no unofficial patch is applied | a known Isabelle bug stays in IPS until Isabelle fixes it | one open (`UPSTREAM-1`): a soundness issue in the Isabelle2026 kernel, raised on the isabelle-users list on 2026-10-27 and acknowledged by the maintainers; no release fixes it |
| Permissive mode (the default): a verdict is Isabelle's own; ML runs as in Isabelle | a theory can change what the prover reports, and any caller runs code as the server's account; give it trusted callers only | in force |
| Strict mode: ML, file IO, the words that switch proof checking off or add oracles, unnamed goals and facts resting on an oracle are refused | best effort, with two known holes: a step read after a document that ends inside an open literal (`SRV-36`), a theory imported by path (`SRV-37`); not a guard against an adversarial agent | in force, holes open; the step-by-step strict mode is frozen (no further hardening) |
| Every step, chunk and document answer reports `used_sorry`, `oracles` and `failed_proofs`; big-step runs no such walk | read the flags, not only `success`; a big-step answer reports them as unknown (null) | in force |
| The fill job counts a proof only when Isabelle's record of its own theorem shows no skipped proof | a `proved` row rests on no `sorry`; the check's limits are Isabelle's own blind spots, listed in `client/fill_limits.py` | in force |
| Where Isabelle records no fact, IPS says so rather than guess | a check that could not run answers `retry: unknown`, never `safe` | in force |
| The server has no authentication | run it on a trusted network only; it listens on `127.0.0.1` by default | in force |
| A verdict checker gives one authoritative verdict: a fresh, isolated build of the final text against a reference statement, with evidence from Isabelle's records and a named policy | until it is built, interactive answers are advisory, and a score that needs more than Isabelle's verdict needs more than IPS gives today | designed, frozen |
| Isolation limits what submitted code can see and do: no network, no writes outside a scratch area, no reads of the server's files, resource limits | until then, keep a permissive server for trusted callers on a trusted network | frozen until an administrator approves the host change it needs |

## The verdict checker, in one figure

```mermaid
flowchart LR
  text["the final text"] --> scan["read without running it:<br/>commands, imports"]
  scan --> build["a fresh, isolated build"]
  build --> evidence["evidence from Isabelle's records:<br/>accepted, statement, oracles, axioms"]
  evidence --> policy["a named policy"]
  policy --> verdict["the verdict, with each rule's<br/>result and the versions"]
```

The security notes of a deployment are on [Operate and monitor](install/operate.md#security).
