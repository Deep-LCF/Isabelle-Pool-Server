---
title: Open issues and statements
---

# Open issues and statements

What a verdict from IPS means, what IPS does not protect against, and the work that is designed
but not built. The open bugs and findings are tracked in the repository's
[`docs/ISSUES.md`](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/ISSUES.md).

## IPS runs Isabelle as distributed

IPS uses the Isabelle release as Isabelle distributes it, and never patches it. Where Isabelle
provides a mechanism (its session start, its query operations, its theory-header reader, its build
tools, its record of the oracles a theorem rests on), IPS uses that mechanism and does not rebuild
it.

This has a consequence. When Isabelle has a bug, IPS has it too. IPS records the bug in its tracker
and waits for the Isabelle release that fixes it; it applies no unofficial patch, even one that
exists. One such bug is open now: a soundness issue in the Isabelle2026 kernel, reported on the
Isabelle users' mailing list and acknowledged there, with no release that fixes it yet. A verdict
of IPS is Isabelle's verdict, so it is as sound as the Isabelle release it runs.

## What a verdict means in each mode

IPS has two modes; `GET /` and every step, chunk and big-step answer say which one runs
(`ml_mode`).

**Permissive** (the default, `ISABELLE_ALLOW_ML_COMMANDS=true`). A verdict is Isabelle's own
verdict. ML is allowed, as in Isabelle. So a theory can contain code that changes what the prover
reports, and any caller can run code with the rights of the account the server runs as. Treat a
permissive server as a place where callers run code: give it only callers you trust, on a trusted
network.

**Strict** (`ISABELLE_ALLOW_ML_COMMANDS=false`). IPS refuses ML, file input and output, the words
that switch proof checking off or add oracles, unnamed goals, and facts that rest on an oracle; in
big-step, a check theory written by the server refuses them too. The strict mode is best effort:
it has known holes, recorded in the tracker, through which text can still run code in the prover.
It is not a guard against an adversarial agent. The step-by-step strict mode is frozen: it gets no
further hardening.

**In both modes:**

- Every answer of a step, a chunk or a document says whether the text used `sorry`
  (`used_sorry`), which oracles its facts rest on (`oracles`) and which facts rest on a proof that
  failed (`failed_proofs`). Big-step runs no such walk, so it reports these as unknown.
- The [fill job](services/fill-job.md) counts a proof as found only when Isabelle's own record of
  its theorem shows no skipped proof; its known limits are Isabelle's own blind spots, listed in
  [`client/fill_limits.py`](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/client/fill_limits.py).
- The server has no authentication. Run it on a trusted network only.

## The verdict checker: designed, frozen

A design for one authoritative verdict exists: a *checker* that checks a final text in a fresh,
isolated build, against a reference statement, and gives a verdict made of evidence and a named
policy.

- **Evidence** comes from Isabelle's own records: that every command was accepted, which commands
  and imports the text holds (read without running it), which theorem was proved with which
  statement, and which oracles and axioms it rests on.
- **A policy** is a named set of rules over that evidence, from the strictest (no skipped proof,
  no oracle, no code) to a custom one.
- **The verdict** is the policy applied to the evidence, with each rule's result and the versions
  of Isabelle and the checker.

The checker would also compare the proved statement with the problem's, so a weaker or renamed
statement could not pass. It is frozen: it is not built now, and the design stays the plan of
record. Until it is built, the interactive answers above are advisory, and a score that needs more
than Isabelle's verdict needs more than IPS gives today.

## Isolation: frozen until an administrator approves

In the permissive mode the submitted text runs code with the server's rights. Only isolation can
limit what that code can see and do: no network, no writes outside a scratch area, no reads of the
server's code, settings or other users' files, limits on memory, processes and time, and a process
view of its own. The options that would give this need a one-time action by the host's
administrator, such as rootless containers or a dedicated account. The isolation work is frozen
until an administrator approves such an action and the host is free for the change. Until then:

- run a permissive server only for callers you trust;
- keep its API on the local host or a trusted network (the default listens on `127.0.0.1`);
- read [Operate and monitor](install/operate.md#security) for the security notes of a deployment.

## Other known limits

- A multi-step answer reports what Isabelle reports. Where Isabelle does not record a fact, IPS
  says so rather than guess: a check that could not run answers `retry: unknown`, never `safe`.
- The memory rules have their own known limits, listed in [Memory](memory.md).
