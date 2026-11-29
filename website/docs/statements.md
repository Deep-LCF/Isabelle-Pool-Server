---
title: Open issues and statements
sources:
  - docs/ISSUES.md
  - docs/DESIGN_CHOICES.md
  - deploy/README.md
  - docs/INSTALL_MANUAL.md
  - server/app/core/config.py
---

# Open issues and statements

What a verdict from IPS means, what IPS does not protect against, and the work designed but not
built. The open bugs and findings are in the repository's
[`docs/ISSUES.md`](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/ISSUES.md).

| Statement | What it means for a caller | Status |
|---|---|---|
| IPS runs Isabelle as distributed and never patches it; it uses Isabelle's own mechanisms and rebuilds none | a verdict of IPS is Isabelle's verdict, as sound as the Isabelle release it runs, unless the text's own ML changed it (the permissive mode, below) | in force |
| An Isabelle bug is recorded and waits for the release that fixes it; no unofficial patch is applied | a known Isabelle bug stays in IPS until Isabelle fixes it | one open (`UPSTREAM-1`): a soundness issue in the Isabelle2026 kernel, raised on the isabelle-users list on 2026-10-27 and acknowledged by the maintainers; no release fixes it, and no IPS check can see such a derivation |
| Permissive mode (the default): a verdict is Isabelle's own; ML runs as in Isabelle | a theory can change what the prover reports, and any caller runs code as the server's account; give it trusted callers only | in force |
| Strict mode: ML, file IO, `axiomatization`, the cheat words and unnamed goals are refused | in a step, `sorry` stays a flagged placeholder and a fact resting on any other oracle fails the step; big-step also refuses `sorry` and facts resting on an oracle. Best effort, with two known holes: a step read after a document that ends inside an open literal (`SRV-36`), a theory imported by path (`SRV-37`); not a guard against an adversarial agent | in force, holes open; the step-by-step strict mode is frozen (no further hardening) |
| Every step, chunk and document answer reports `used_sorry`, `oracles` and `failed_proofs`; big-step runs no such walk | read the flags, not only `success`; a big-step answer reports them as unknown (null) | in force |
| The fill job counts a proof only when Isabelle's record of its own theorem shows no skipped proof | a `proved` row's own theorem holds no `skip_proof`; a `sorry` that an assumption carries shows only at the lemma, so read the lemma verdicts (`lemmas`) too; the check's limits are Isabelle's own blind spots, listed in `client/fill_limits.py` | in force |
| Where Isabelle records no fact, IPS says so rather than guess | a Sledgehammer suggestion whose check could not run is said apart from one that rests on `sorry`, with `retry: unknown`, never `safe` | in force |
| The server has no authentication | trusted callers on a trusted network only. The default bind `127.0.0.1` still admits every local account and, by DNS rebinding, the pages of a local browser: on a shared host serve the API on `ISABELLE_SERVER_UDS` with a group of its own (install B9), and firewall the port | in force |
| A verdict checker | not built: no check says whether a permissive verdict rests on ML in the text | designed, not built; frozen |
| Isolation of submitted code | not built: in the permissive mode a text's ML runs with the server's rights, and it can persist into later sessions through the writable binds (`SRV-43`) | designed, not built; frozen |

The security notes of a deployment are on [Operate and monitor](install/operate.md#security).
