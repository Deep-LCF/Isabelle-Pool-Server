# Isabelle Pool Server — Issues, Fixes & Work Log

**Started:** 2026-06-04 · **Last structural update:** 2026-11-20 (the tables repaired, the tracker brought up to date, each bug's review)
**Name:** the project carried an earlier name until 2026-10-05; entries below keep the identifiers in use at the time (metric names `isabellegym_*`, image `isabellegym-isabelle-gym`, class `the earlier project nameAsyncClient` → now `isabelle_pool_server_*`, `isabelle-pool-server`, `PoolAsyncClient`).
**Scope:** server layer (`server/app/`), REPL backend (`server/repl/`), MCP servers (`mcp_servers/`), deployment (`deploy/`).

How this file works: every confirmed defect gets a numbered **Bug N** section (symptom, root cause,
fix, how it was verified) and, once a reviewer has read its commits, which review did; a bug
whose newest commits no reviewer has read yet stays **open** (owner, 2026-11-20). Audit findings
live in the [Open Findings Tracker](#open-findings-tracker); the dated
[Agent Work Log](#agent-work-log-dated) at the end records what was done when, with the
internal working notes (one folder per task, gitignored, local) that hold the artifacts. Design rationale is
in `DESIGN_CHOICES.md`, not here.

<a id="agent-work-log-dated"></a>**Open items only (since 2026-11-29).** This file keeps what is
open: the bug write-ups not yet resolved and the open rows of the Open Findings Tracker.
The resolved bugs, the closed rows, the Summary of Changes and the dated Agent Work Log are in
[ISSUES_ARCHIVE.md](ISSUES_ARCHIVE.md), moved there byte for byte. A row is open unless the
first word of its Status cell is `fixed`, `verified` or `superseded`; a part fixed
("token half fixed", "partly fixed") is open. New findings and new bug write-ups go here. A
row moves to the archive, unchanged, in the commit that closes it, and a bug write-up when the
bug is resolved; the work log's new rows go to the archive. The finding-ID guard
(`tests/repo/test_no_finding_ids_in_code.py`) reads both files.

---

## Table of Contents

- [Bug 29: Any Local Account Could Call the Py4J Gateway — RESOLVED (token half)](#bug-29-any-local-account-could-call-the-py4j-gateway--resolved-token-half)
- [Bug 57: Isolation Between Clients, and Results That Were Wrong — OPEN](#bug-57-isolation-between-clients-and-results-that-were-wrong--open)
- [[To-do]Issue 1: How Isabelle do parallel](#to-doissue-1-how-isabelle-do-parallel)
- [Open Findings Tracker](#open-findings-tracker)

---

## Open Bugs

### Bug 29: Any Local Account Could Call the Py4J Gateway — RESOLVED (token half)

**Severity:** Medium on a multi-user native host; Low in the container
**Status:** ✅ Token half resolved 2026-11-15 (tracker REPL-28, decision D16), commit
`ef3c633`. The surface half (Scala `protected` members compile to public JVM methods) is
deferred.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** any account on the host could reach the gateway on `127.0.0.1` and, through
Py4J's reflection, run code as the server's account (on the shared Ubuntu server, `guest`).

**Cause:** the gateway started with no authentication (`repl_backend_gateway.scala:55-61`,
`repl_backend_gateway.py:140-166`).

**Fix:** a fresh `secrets.token_urlsafe(32)` per start, passed in the child's environment only
(`IPS_GATEWAY_TOKEN`; never in argv, logs or the server's own environment), and required by
`GatewayServerBuilder.authToken`; the JVM refuses to start without it.

**Verified:** live, no token gives `Py4JError`, a wrong token `Py4JAuthenticationError`, and the
token appears in no process's argv. What it does not cover: anyone running as the server's own
account can read the token from the gateway's environment, so on the shared server, whose users
share `guest`, it keeps out other accounts only. A host gains it only after it pulls and
restarts.

**Correction (2026-11-16, REPL-34).** The premise "readable only through `/proc` by the same
account" fails: the prover inherits the gateway's environment and expands `$VAR` in paths,
so `text ‹@{file "$IPS_GATEWAY_TOKEN/x"}›` returned the variable's value in a "No such file"
error, through the API and with no ML (shown live with the gateway's marker variable, which
sits beside the token). Big-step and heap-pool builds inherit the server's whole
environment the same way, with no lease (`ISABELLE_ADMIN_TOKEN` and any key of the account).
Fix: round 3 plan U2, which keeps every secret out of every `isabelle` child's environment.

---

### Bug 57: Isolation Between Clients, and Results That Were Wrong — OPEN

**Severity:** High (one client read another's theory text and the proofs found for it; one
agent of an LSP MCP process ended another's file session) and Medium (fill, big-step and
comparison results that said the wrong thing)
**Status:** ⏳ Open: fixed 2026-11-20, awaiting review. The reviewer verified the 58
documentation findings at `d20cde8` and found 12 more (`VERIFY_SUMMARY.md`); the owner sent the
isolation findings and the other severe ones to the builder ("J11 is quite serious, it breaks
isolation"; A3: option (a)). Part A (isolation, A1–A5) and Part B (results, B1–B9) are fixed,
one commit each (`c897cd2` to `32a8564`); the rest (Part C) is recorded in the round's internal
notes for after the merge. The reviewer's re-audit (`REAUDIT.md`) found B2, B6 and B7 incomplete
(B2 with a regression) and ten Medium findings; round 2 (`58ac30d` to `ececa42`) fixes the owner's
set. No reviewer has read round 2, so the bug stays open.

**What was wrong:**
- **Isolation (High):** after client A released a session, client B acquired it and read A's
  fill job, `patched_text` included (J11); the 404 `session_gone` of a discarded session gave
  its fill job to any caller with any lease (J11b); a default acquire (`reuse_dirty: true`) gave
  B A's document, history, last report and checkpoints (J-N1); the fill registry kept the jobs
  of evicted sessions (J-N2); one LSP MCP process serving several agents over HTTP shared
  sessions between them by file path (M3).
- **Results (Medium):** a line query on an indented line named the command before (M14); the
  comparison harness scored an arbiter failure as unsolved (M-N3); a big-step answer depended
  on what the server had cached under another theory name (P6) and claimed a sorry/oracle walk
  that never ran (P2); the fill status lost a cancelled step's proof, split budget-skipped
  targets, showed a wrong `patched_text` in pass 2 and hid the leaf verdicts (J1–J4); a call
  could change the document between fill steps (J10); `max_total_s` was not kept (J12); the
  LSP MCP read a fill job's document instead of the file after the job (M8); big-step's
  `timeout` had no bounds, did not bound its waits, and admission ran before the slot wait
  (P3–P5).

**What changed:** see the tracker rows SRV-44 to SRV-49, FILL-8 to FILL-11, MCP-10, MCP-11,
EVAL-4 and REPL-40. Each commit carries a light test that failed before it
(`tests/test_isolation_round.py`, `tests/test_isolation_round_mcp.py`,
`tests/test_isolation_round_bigstep.py`, `tests/live/test_line_queries_live.py`).

**Verified:** host suite, mypy and the size gate after every commit; B1's live test before
(old jar) and after the Scala build; the permissive and the strict light passes at the end
(the round's notes). Not run: anything heavy.

**Round 2 (2026-11-20, after the re-audit):** the reviewer's re-audit
(`claude-work/2026-11-20-review-isolation-round/REAUDIT.md`) found B2, B6 and B7 incomplete and
ten Medium findings; the owner chose the set (Q1) and the big-step timeout rule (Q2 = (c)). Fixed,
one commit each, each with a test that failed first (or, for tests-only items, that the
reviewer's mutants fail):
- **The session lock (isolation):** an operation checks its lease again once it holds the
  session's lock, so the previous holder's late request runs nothing on the next holder's
  session (ISO-2); `fill_in_flight` is checked under the same lock (ISO-1); the B6 guard is tested
  on all seven routes, the fill load's window and the fill POST's single reset (ISO-3).
- **Scoring:** the comparison arbiter decides solved, unsolved or no verdict from the answer's
  `retry`, so a strict refusal of a cheat is unsolved again and the server's own "no verdict"
  answers are no verdict (FILL-5, a regression of B2; FILL-6); a big-step build that ran out of
  memory answers `retry: after_seconds` (P7); a build that timed out after waits longer than a
  1 s setup allowance answers 503 `bigstep_time_cut`, not a verdict (owner Q2 = (c)); old rows keep
  their score (FILL-8, in part).
- **The fill job's time limit and status:** no helper session after `max_total_s` (FILL-3); work
  the budget cuts says so (FILL-2); the probe and the reload check the deadline under the lock
  (FILL-4); a cancel or an error closes each split row, late leaf proofs included (FILL-1); `pass`
  reads 2 from the split-pass reload; B7's checks are pinned one by one (FILL-9).
- **The LSP MCP:** a file tool never shows the split pass's text as the file (MCP-4); a
  connection's sessions are released when its MCP session ends, in stepwise too (MCP-1);
  `mcp>=1.14.1` (MCP-2); the A5 test gaps (MCP-3).
- **Big-step admission:** both memory checks keep the request's deadline and run on their own
  threads (BIG-2); the first check is tested (B9's gap).

Tracker rows SRV-50 to SRV-53, FILL-12 to FILL-16, MCP-12 to MCP-14, EVAL-5. Recorded for after
the merge: ISO-4, ISO-5, FILL-7 (the rest), MCP-5 to MCP-7, BIG-1, BIG-3 to BIG-6, P-N2, and the
previous round's Part C less P7. Evidence: `claude-work/2026-11-20-impl-isolation-round2/`.

**The owner's decisions on round 2 (2026-11-20):** round 2 left nine items for the owner; the
owner decided them (PENDING, "The owner's decisions on round 2's nine items"). Built, one commit
each, each with a test that failed first:
- **A memory error** (decision 1, P-N2 widened): a step, chunk, theory entry, document load or fill
  load whose prover ran out of memory is undone (a step rolled back, a load reset) and answers 503
  `memory_pressure`, as does a big-step build that ran out of memory (replacing B2's 200); any
  memory error suspends every session (fill jobs stop, kept runs reset), and a suspended session
  refuses calls that add text while memory is critical; no timer, the caller's next call ends it.
- **No automatic retry** (decision 3: "it is up to the caller whether to retry"): the contract's
  `retry` word `unknown`; the memory answers advise no wait; a session create decides on one
  memory reading; the evaluation harnesses send a refused call once and record the answer.
- **Big-step and heap** (decisions 2 (b), 4 (b)): a timeout is cut short only past max(1 s, 5% of
  the timeout); the heap route's first memory check runs on the admission threads, bounded.
- **The arbiter** (decision 9 (b)): a failed answer with no `retry` stops the run.
- **The MCP servers** (decisions 7 (b), 8 (b), 3): records hold the caller's MCP session object
  weakly; a connection with no call for `ISABELLE_MCP_[LSP_]IDLE_RELEASE_S` (1800 s then; off by default since the round 2 fixes, MCP-20) is released
  and its next call is told; neither server repeats a caller's call, and `retry: unknown` names no
  time.

Tracker rows SRV-54 to SRV-57, EVAL-6, EVAL-7, MCP-15 to MCP-17. Not done: items 5 (left, owner) and 6
(stays, owner). Evidence: `claude-work/2026-11-20-impl-round2-decisions/`.

**Round 2 fixes (2026-11-21, after the re-audit of round 2 and the decisions round):** the
reviewer's re-audit (`claude-work/2026-11-20-review-round2/REAUDIT.md`) found the decisions round's
R1 wrong on its trigger (High H1: ordinary client text could start the server-wide suspension) and
incomplete on fill jobs, and one older High (EVAL2-2). The owner chose 1 (a) and 1-ii (a), 2 (a),
the reviewer's suggestions for 3 (M1–M3, M5, M6) and recommendation for 9, and re-decided 8 as a
memory safety net (`EVAL_D8b.md`, Part F before the merge). Fixed, one commit per item, each with a
test that failed first (tests-only items: the named mutants fail them):
- **Decision 1 revised:** the server-wide part needs the critical tier; a memory message is told by
  its head, never a printed goal (A1); `timed_out` on every path (A2); a new lease clears the mark
  (A3); a suspension stops a fill job as DELETE does, a POST loading meanwhile starts no job, a job
  stopped before it ran ends `error` (A4–A6); a build killed by signal 9 is no verdict (A7); the LSP
  reloads after a reset (A8).
- **Decision 3:** every memory answer says which memory ran out, what the prover used and where to
  look; the memory endpoint says whether a call would be admitted, and shows a suspension; a
  closed session's memory counts as freed until the reading shows it; `bigstep_busy`'s memory
  reason says `unknown`; the harness measurements come back gated by the endpoint (B1–B6).
- **Decision 2:** the client waits for a big-step answer past the request's timeout (C1).
- **Decision 9:** per-run folders with a manifest, a preflight, the stop narrowed to setup faults,
  "setup failed", resume; T4 reads `retry` (D1–D6).
- **Other:** the stdio MCP releases on SIGTERM (E1); surviving mutants killed and timing tests on a
  fake clock (E2, E3); no fill row or interactive sledgehammer answer says a proof was found when
  it rests on a lemma still containing `sorry`, except on targets the same job proved (E4).
- **Decision 8, Part F:** L1 idle GC by `ML_Heap.full_gc`, L9 Poly/ML's out-of-store line, L10
  `oom_score_adj`, the idle release off by default, `ISABELLE_MAX_LEASE_AGE` 7200 in
  `.env.example`, the ladder's actions in `GET /api/v1/memory` (F1–F6).

Tracker rows SRV-58 to SRV-71, FILL-17, FILL-18, EVAL-8 to EVAL-14, MCP-18 to MCP-21, TEST-4,
DEPLOY-2, FILL-19, FILL-20. Recorded for after the merge: the rest of decision 8 (D5, L2–L7, PSI, the cap rule),
the reviewer's Lows (BIG2-3, -5, -7; ISO2-1, -3; FILL2-5–9; EVAL2-6–9; MCP2-1, -3, -5–9; MEM2-4–6,
-8–11) and decision 9's extras 9-5. Evidence: `claude-work/2026-11-21-impl-round2-fixes/`.

**Second fix round (2026-11-23, after the re-audit of the round 2 fixes):** the reviewer's
re-audit (`claude-work/2026-11-23-review-round2-fixes/REAUDIT.md`) found E4 incomplete (High
SORRY3-1, SORRY3-2, SORRY3-4: the check read the goal before the proof closed, and credited by
lemma name) and big-step's memory decision reading client-shaped log text (High MEM3-1). The owner
accepted every recommendation (Q1 (a): the closed theorem plus a final check; Q2 (i), (ii) (a); Q3;
Q4 (a); Q5 (a): "close when free" after the merge; Q6 (i), (ii) (a), (iii); Q7 `stopping`; Q8:
memory management off means no suspension). Fixed, one commit per item, each with a test that
failed first (tests-only items: the named mutants fail them):
- **E4's check (A1–A6):** the fill check walks the closed theorem of a found proof at its host,
  not the open goal, so an `obtain … sorry` or `consider … sorry` the proof uses, and an
  `instance … sorry`, count (sort constraints solved); what the lemma already rested on is
  reported apart (`lemma_rests_on`), never subtracted by name, and a check that cannot tell is no
  proof; a proof resting on the job's own proofs, or on what the job may prove, counts only once
  a final check confirms it (a load of `patched_text` in the job's session when it ends;
  `final_check`, each row's `confirmed`); interactive suggestions resting on sorry leave the
  printed lists; the surviving mutants are killed and the docs say what the check holds. The
  walk's answers on Isabelle2026 are recorded by an offline harness (`tests/ml_harness/`).
- **Memory (B1–B6):** a build's memory failure from process facts only (its exit by signal 9, or
  Isabelle's build-log record of return code 137), never the log's text; the release ledger credits
  only what the reading does not show freed, nothing for a dead prover; the admission facts are a
  dry run of the create path's own rule (relief and pool size); a prover that died at its own cap
  answers `retry: unknown`; with memory management off a memory error suspends nothing; `suspended`
  on every facts row and each probe reading with its own age.
- **Fill job (C1–C3):** a suspension marks its jobs cancelled at once, so no job takes a next
  target; a job being stopped says `stopping` with ETA 0, and a second cancel, a release or a
  close waits for the same end; a POST during a suspension that starts no job keeps the load's
  own answer.
- **Harness (D1–D6):** T6's gate reads the session's own `suspended`; memscale reads the admission
  facts; `--resume` runs setup-failed attempts; no memory facts, no try (`ungated` for a system
  with no endpoint); T4 counts a cold `larger_timeout` apart; the preflight asks the build host,
  the config hash covers the prompt and the MCP launch.
- **MCP (E1–E3, A5 and C2's MCP side):** a stdio end closes the LSP's scratch sessions, every
  release at once; the memory answer follows `state` and a lost session is dropped; the admission
  wording promises nothing about a step; no resting proof is offered; the LSP reads `stopping`.
- **The safety net (F1–F7):** release and close wait for the idle GC, which settles by the next
  probe (Isabelle2026's protocol loop runs one command at a time); the GC pass runs last in the
  sweep and is bounded; it skips a session that owes a reset; L9's lines are in the safety net's
  facts, which show no process id; the turnkey image's lease age is 7200 s; F2's seven surviving
  mutants are killed; live checks of L1 and L9 on Isabelle2026 run in the permissive pass.

Recorded for after the merge (brief §8): Q5 "close when free"; MEM3-6–9, SORRY3-5, SORRY3-7,
EVAL3-8–10, NET3-5–9, NET3-12, NET3-13 (the kept-run case). Evidence: `claude-work/2026-11-23-impl-round2-fixes2/`.

**Third fix round (2026-11-23, after the re-audit of the second fix round):** the re-audit
(`claude-work/2026-11-23-review-round2-fixes2/REAUDIT.md`) found one High left on the sorry rule
(FILL4-1, root SORRY4-1: a row resting on the job's own proofs read `proved` before the final check
confirmed it, and a discard froze that in the 404 `fill_job`) and two regressions (A5 hid every
`apply` suggestion, SORRY4-2; the admission dry run rewrote the release ledger, MEM4-1). The owner
chose open item 1 = (a) (no final check after a memory error's stop), SORRY4-1 = (a), SORRY4-2 =
(a), and "accept all" for the rest. Fixed, one commit per item, each with a test that failed first
(tests-only items: the named mutants fail them):
- **The sorry rule (A1–A5):** a row that waits for the final check reads `awaiting_check`, is not in
  `filled` or the `patched_text` shown, and becomes `proved` only when the check confirms it; every
  end that runs no check leaves it not proved with the reason, the 404 `fill_job` included; the
  final check reads `why_not` under the lock before each load, keeps `max_total_s`, runs
  `on_memory_error` on its own out-of-memory and runs in the job's session when a helper is lost;
  `prior` walks every enclosing goal, and a `consider … sorry` case fact rests on it; interactive
  `apply` suggestions are checked like `by`, and "could not be checked" is said apart.
- **Memory (B1–B4):** the release ledger's read is pure and one answer takes its credit once; each
  sweep runs the bounded GC pass before the relief's evictions (L1 before L2) and reads the tier
  whatever the setting; the named survivors are killed, and CLAUDE.md says a build at its own
  prover's heap cap is a failed build.
- **MCP and harness (C1–C5):** an answer that says `discarded` (a 200 too) drops the session; a
  stepwise batch item's session stays recorded until its close is seen; an HTTP LSP app closes its
  scratch pool at shutdown; the LSP's wording by case and its reading of `awaiting_check`; a light
  host refuses a problem whose heap is absent.

Recorded for after the merge (brief §5): SORRY4-4; FILL4-5–7, FILL4-9 (what A1 and A4 left);
MEM4-2, MEM4-4–7; NET4-1, NET4-3; EVAL4-1–4, EVAL4-6, EVAL4-7; MCP4-3; M1 at a real heap cap (an
experiment, on the owner's word). Evidence: `claude-work/2026-11-23-impl-round2-fixes3/`.

**Fourth fix round (2026-11-23, after the re-audit of the third fix round):** the re-audit
(`claude-work/2026-11-23-review-round2-fixes3/REAUDIT.md`) found two High left on the sorry rule
(FILL5-1: a split leaf on a pass-1 proof that waits for the final check; FILL5-2: a late step
during the final check's lock wait read `confirmed: true`) and four Medium (SORRY5-1, a regression
of A3; SORRY5-2; FILL5-3; MEM5-3). The owner chose Q1 (a), Q2 (a) (decision 4 for every rule that
rests on sorry, both proof styles, "equal to a case premise"), Q3 (a) (L2 waits at most the GC
pass budget) and accepted the rest (a memory-stop field instead of the LSP's phrases; MEM4-4
before the merge; a light host leaves out each problem whose heap is absent). Fixed, one commit
per item, each with a test that failed first (tests-only items: the named mutants fail them):
- **The sorry rule (A1–A7):** a split leaf on a waiting proof waits with it; only rows the final
  check planned and checked are confirmed; a failed sibling never makes the check fail (`prior`
  says "a proof that failed"); decision 4 for every rule resting on sorry (raw blocks, ∀/⟶ rules,
  apply-style `subgoal premises`; an assumption equal to a case premise as instantiated); the
  re-reads keep `max_total_s`; a method prover's status line of a resting proof is not shown; the
  Lows and the named survivors.
- **Memory (B1–B6):** the split reload and a dying prover's out-of-store line are read as memory
  errors in every fill load and step; with management off a slot wait is a queue, never a park;
  the relief waits for the GC pass at most its budget; one credit rule (each drop taken once,
  first-ended first) for the facts and the create; the ledger's prune in one lock hold.
- **MCP and harness (C1–C5):** `stopped_by` and `final_check.cause` state a fill job's end as words
  (`fill_ends.py`), and the LSP reads only them; a late `discarded` answer drops only its session; a
  row the final check refused keeps its lemma advice; a light host leaves out each problem whose
  heap is absent, records it and counts it apart; the advice names `assumptions`.

Recorded for after the merge (brief §5): MEM5-4, MEM5-5, MCP5-2, MCP5-5, EVAL4-2, EVAL5-5; the
client's 30 s `fill_cancel` default against a DELETE that waits for the final load; C2's cost; the
decision-4 shapes the walk still cannot see (FILL-38). Evidence: `claude-work/2026-11-23-impl-round2-fixes4/`.

**Fifth fix round (2026-11-24, after the re-audit of the fourth fix round):** the re-audit
(`claude-work/2026-11-24-review-round2-fixes4/REAUDIT.md`) found three High (SORRY6-1: a failed
proof hides a sorry at its level, as Isabelle2026 reads a derivation only as a whole; FILL6-1: a cut
final load confirmed a candidate on a text it changed; FILLEND6-2: the reaper's record reached the
session's next holder) and four Medium (SORRY6-4, FILLEND6-1, MEM6-1, EVAL6-1). The owner's first
priority: IPS matches Isabelle; refuse only what Isabelle's records show, otherwise accept and name
the sorry as unknown. Fixed, one commit per item, each with a test that failed first:
- **The sorry rule (A1–A4):** SORRY6-1 is a known limit, as Isabelle shows it (FILL-47), and REPL.ML
  holds the one list of known limits; an obtain's or consider's rule is traced (FILL-45); a sorry
  assumption reached only through a theorem Isabelle proved in parallel is named (`may_rest_on`),
  never refused (FILL-46); a cut final load confirms nothing on a text it changed (FILL-48); the
  Lows (FILL-49, FILL-50).
- **Memory (B1–B4):** the ledger credits a closed session while its prover exists, and the relief
  waits for the exit (SRV-89); each sweep's own GC pass, and shutdown stops them (SRV-90); the test
  gaps and comments (TEST-12); `docs/MEMORY.md`, the memory workflow in one place (DOC-5).
- **Ends and MCP (C1–C4):** the reaper re-judges a session under the pool's lock (SRV-91); a gateway
  restart's 404 carries the job (SRV-92); the job's own memory error and a DELETE's 404 (FILL-51);
  per-row `tried`, `cut_by`, `final_check_refused`, read by the LSP (FILL-52); the Lows (FILL-53,
  MCP-36, MCP-37).

Recorded for after the merge (brief §5): EVAL6-1, EVAL6-2, EVAL6-5 (with the harness); MEM5-4,
MEM5-5, MCP5-2, MCP5-5, EVAL4-2, EVAL5-5; the client's 30 s `fill_cancel`; C2's cost; NET3-7
outside the fill job. Evidence: `claude-work/2026-11-24-impl-round2-fixes5/`.

**The replacement round (2026-11-24, after the re-audit of the fifth fix round):** the owner stopped
the fix-and-find loop in two components and decided their redesign after two investigations
(`claude-work/2026-11-24-plan-sorry-check-rethink/PROPOSAL.md`, `…/2026-11-24-plan-memory-rethink/PROPOSAL.md`).
First priority: IPS matches Isabelle and trusts its own records. Tests first, then removal and
addition, one commit per item; the old code removed as a gate:
- **The sorry check, design A (FILL-54, FILL-55):** per row, Isabelle's oracles of the found proof's
  own closed theorem; per lemma, Isabelle's record after the final load plus the `sorry` lines left.
  The same answer in three modes; the climb, case premises, obtain levels, the parallel recogniser,
  `may_rest_on`, the waiting state and the final re-read are gone (REPL.ML 1477 → 821 lines).
- **Memory (SRV-93..97, DOC-6):** no release ledger; the relief waits for the close; one plan
  function for the facts and a create; one GC at a time; a JVM step in L1; `docs/MEMORY.md` states
  every design with its rule and reason.
- **The other findings (SRV-98, FILL-56, FILL-57, MCP-38, MCP-39):** the reaper and a lease's own
  use; a DELETE's body; the Lows where their code survived.

Recorded for after the merge: EVAL6-1, EVAL6-2, EVAL6-5 (with the harness); the per-field size
estimates over-count once the gateway JVM has grown (the safe direction). Evidence:
`claude-work/2026-11-24-impl-round2-fixes6/`.

---

### [To-do]Issue 1: How Isabelle do parallel
When have parallel "have x" statements, can we do this in step. And how do we retrive information when one line is stucked in loop. That is, we need error retrieval for a proof chunk, the server should not just return a timeout error, it should tell, when we build the MCP server, the agent what part of that proof chunk just went wrong.


---

## Open Findings Tracker

Working list of the audit and review findings since 2026-09-21: the code audit of that day,
the 2026-11-13 Scala backend review and the reviews of its rounds, the caller-reporting audit,
the full-operation audit and its re-audit, and the design study of 2026-11-19 (each row names
its source; full write-ups in the internal working notes).
Rules: a row is updated **before** work on it starts; **fixed** needs a commit;
**verified** needs a regression test that passes in-container; a verified
finding is then promoted to a numbered "Bug N" section above and a dated Work
Log row. A row whose newest fix no reviewer has read yet is **open**, with the fix named
(owner, 2026-11-20). Commit subjects use `fix(<ID>): ...` so `git log --grep=<ID>` finds them;
the Fix commit column lists the commits whose subject names the row, the Test column the tests
that pin it.
Status vocabulary: `open` · `in progress` · `fixed` · `verified` · `deferred` · `superseded`
(another change made the row moot) · `recorded` (no fix planned).

| ID | Sev | Title | Where | Status | Fix commit | Test | Notes folder |
|---|---|---|---|---|---|---|---|
| SRV-15 | Low–Med | Between a gateway death and its detection (up to `ISABELLE_CLEANUP_INTERVAL`, 60 s), session calls answer 500 instead of 503: `/commands`, `/verify_chunk` and `/document` wrap the Py4J error in `SessionError`, the probe routes reach the generic handler; the MCP advice then says `http_500`, not `server_recovering` | `session_manager_helpers.py:45-64,324-331`, `session.py:571-577,633-641,775-783`, `main.py:241-266`, `mcp_servers/common/memory_advice.py:223-230,257-260` | partly fixed 2026-11-17 (Bug 55; caller-reporting audit G25): a Py4J error is a 502 `backend_error` with Isabelle's line, not a generic 500; not checked: whether the window before a dead gateway is detected answers 503 `gateway_unavailable`. Open — triaged 2026-11-15: fix after this round | `623e83b`, `95324ff` |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-1) |
| SRV-16 | Low | A generic 500 carries neither `X-Memory-State` nor `X-Request-ID`: Starlette runs the `Exception` handler in `ServerErrorMiddleware`, outside the logging middleware | `main.py:102-113,263-266` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-3) |
| SRV-19 | Low | Task groups do not partition pooling without a heap: `dependency_extra` is set only with `heap_session` / `project`, so a session created for group A can be leased by group B; it keeps `task_group` A while the acquire response says B (listings and attribution only; groups are not a security boundary) | `routes/sessions.py:59-68,167`, `session_manager.py:438-445`, `session.py:76`, `session_manager_helpers.py:149-150` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-7) |
| MCP-9 | Low–Med | Both MCPs send `/diagnostic` a 600 s budget: `PoolAsyncClient.diagnostic` defaults the budget to the client timeout, which the MCP pools set to `HTTP_TIMEOUT` = 600 s, and neither tool passes one; a looping query holds the session past most MCP clients' tool timeouts | `client/execution.py:54`, `mcp_servers/stepwise/config.py:33`, `mcp_servers/lsp/config.py:28`, `stepwise/app.py:195`, `lsp/app.py:183` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-8) |
| SRV-20 | Low | With the code default `ISABELLE_INITIAL_SESSIONS=3`, pre-warmed sessions (`field=HOL`, no theories) match neither MCP's acquire key and hold about 0.9 GB each until the idle reap; `.env.example` sets 0, so shipped configurations avoid it | `config.py:18`, `session_manager.py:106-109,175-184`, `stepwise/app.py:114`, `lsp/pool.py:166-169` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-9) |
| DOC-4 | Low | `CLAUDE.md` and two other records drift from the code: "multiple leases" (a session holds exactly one, `session.py:83-151`); "~380" tests (894 at `82e9115`); two eval scripts that do not exist (`eval_smallstep_isabelle-pool-server`, `eval_smallstep_qisabelle.py`); the Monitoring note says the compose service runs `bash` (the entrypoint starts the server); the client is now mixins; the file tree omits several services; the `ISABELLE_PARALLEL_PROOFS` wording (in PIDE sessions 1 and 2 behave alike); `mypy server …` stops on the duplicate `memory_hooks` module (use `mypy -p server`); the `REPL.ML` line lacks `mem`. Also `config.py:57-60` ("about half the cores" for a formula that gives an eighth) and DESIGN_CHOICES §1.5 (sorted imports, changed by Bug 26). The records Phase 2 found wrong (its `PART2_FIX_AND_IMPROVE.md` §9) are corrected with the first commit that touches each | `CLAUDE.md:105,418` and passim, `server/app/core/config.py:57-63`, `docs/DESIGN_CHOICES.md` §1.5 | partly fixed: `CLAUDE.md` says a session has one lease (round 3 review IR-58); still wrong there: "~380" tests, the two eval scripts that do not exist, the Monitoring note's `bash`. Open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study P-10; 2026-11-13 round PENDING §6) |
| REPL-18 | High | Creation registers and starts the headless session, then calls `use_theories`; a throw leaves the prover with no owner (live: leaked prover). Separately, a load that returns `ok = false` is never checked | `session_manager.scala:220-225` | throw path fixed + verified 2026-11-15 — fork PR #5 (`f9b8bd4`, S3): live seed `tests/live/test_seeds_main_server.py::test_repl18_failed_creation_leaves_no_prover` passes (no poly 90 s after the failed creation); (c), the unchecked `ok`, fixed + verified 2026-11-15 (S3a): `use_theories` returning `ok = false` fails the creation with the theory and its first error; live `tests/live/test_creation_load_live.py` (a failing proof in the initial theory; no poly left) See Bug 28. | `e27159d`, `c37ad09` | `tests/live/test_creation_load_live.py`, `tests/live/test_seeds_main_server.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-22 | Med | The cached ML pid survives `reset()`; after a reset-path load whose header fails, the healthy session is discarded as "prover died" (live) | `backend_probes.scala:94` | Scala half fixed + verified 2026-11-15 (S3b): `reset()` forgets the cached ML pid (`Backend_Probes.forget_ml_pid`); live seed `test_a4_reset_path_keeps_the_session` passes (a `verify_chunk` 10 s after a failed-import reset load answers, the session stays). Python ordering with fork #3 at the merge See Bug 32. | `a240c4a` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-28 | Med (native multi-user host); Low (container) | The Py4J gateway has no auth token, and Scala `protected` members compile to public JVM methods: any local account that reaches the port can call the backend | `repl_backend_gateway.scala:55-61`, `repl_backend_gateway.py:140-166` | token half fixed + verified 2026-11-15 — a fresh `secrets.token_urlsafe(32)` per start in the child's environment only (`IPS_GATEWAY_TOKEN`), `GatewayServerBuilder.authToken`; the JVM refuses to start without it. Live: no token → `Py4JError`, wrong token → `Py4JAuthenticationError`, the token in no argv. The surface (`protected` members) stays open, deferred See Bug 29. | `ef3c633` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-33 | Med (native host); Low (container) | The server account's Isabelle preferences (`$ISABELLE_HOME_USER/etc/preferences`, typically written by jEdit) reach every session and every `isabelle build` the server runs; `skip_proofs`, `quick_and_dirty` or auto tools set there change verdicts and output, and make heap-pool images disagree with session starts | `server_utils.scala:64-65`; `build_verify.py:273-285`; `heap_pool.py:381` | sessions half fixed + verified 2026-11-15 (S3c): `Session_Build.Args(preferences = "")`; live `tests/live/test_preferences_live.py` (a preferences file with `skip_proofs = "true"`: the false lemma still fails, the session starts in 7 s, no image changes); builds half fixed + verified 2026-11-15 (S3d): our tool `isabelle ips_build` (Isabelle's `build` with `prefs = ""`) for big-step and the heap pool; live `tests/live/test_ips_build_live.py` (with `quick_and_dirty = "true"` in the file big-step still refuses `sorry`; an image built with the file present is current for `ips_build -n`; no HOL image changes; the option lists of `build -?` and `ips_build -?` match). Decided 2026-11-15: sessions start with empty preferences (2026-11-15 plan S3c); the server's own builds use our tool `ips_build`, Isabelle's `build` with empty preferences (S3d); a deliberate run-time option is planned after the round See Bug 30. Builds superseded in part by SRV-127 (round 7b): `ips_build` and its live test are gone; big-step runs `ips_process_theories` (Isabelle's `process_theories`) and the heap pool `ips_build_heap` (Isabelle's `Build.build`), both with `prefs = ""`, pinned by `tests/test_build_tools.py` (a live check with a preferences file present could join TEST-18's round). | `31e01c3`, `f46ca79` | `tests/live/test_ips_build_live.py`, `tests/live/test_preferences_live.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| FILL-2 | Low–Med | The fill job does not lock the session between its steps, so a host index can name another command after the document changes; also what FILL-3's guard leaves: a `PUT …/document` during a fill POST's load | `services/fill_sorries.py`, `services/fill_stages.py` | deferred — fix after the 2026-11-15 round (owner: "Fill-job race" decision) |  |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| SRV-36 | High | Strict small-step reads a step's text alone, but Isabelle reads it after the end of the kept document: when that document ends inside an open literal, a step whose own text passes every strict check can run ML in the session's prover before the token-boundary check (IR-40) rolls it back. ML in the prover can change what the session reports afterwards. | `core/input_guards.py`; `services/strict_steps.py` (the door reads the request text) | open — known hole, not to be fixed (owner, 2026-11-19: the step-by-step strict mode is frozen, option A; filtering text in front of Isabelle has no end point). Found live by the full-operation audit (F1, S1-1). The strict mode is documented as best effort because of it. |  |  | `claude-work/2026-11-19-audit-full-operation/` (evidence kept there, not here) |
| SRV-37 | High | A theory header may import a theory by file path, and the strict mode allows it: the imported theory loads into the session's prover with its ML, which can change the session's own strict checks (live: a step resting on `sorry` then answered as clean). Precondition: a theory file the server's account can read (in a shared deployment, one any local account can write). | `core/input_guards.py` (import names); Scala theory loading | open — known hole, not to be fixed (owner, 2026-11-19: the step-by-step strict mode is frozen, option A). Found live by the full-operation audit (F2, B-1). The strict mode is documented as best effort because of it. |  |  | `claude-work/2026-11-19-audit-full-operation/` (evidence kept there, not here) |
| UPSTREAM-1 | High | Isabelle's kernel can derive `False` through the resolution cases of `thm.ML` (isabelle-users, "Soundness-critical issues in thm.ML", 2026-10-27). The maintainers acknowledged it on the list; no release fixes it | Isabelle2026 `src/Pure/thm.ML` (upstream) | open — upstream (owner Q6, 2026-11-19): IPS uses the distributed Isabelle only and applies no unofficial patch; verdicts will record the Isabelle version, so scores can be redone after an official fix. No IPS check can see such a derivation |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| IR-36 (note) | — | Quickcheck's generator equations are unsound (isabelle-users, 2026-11-05); the strict big-step check exempts them (SRV-25, IR-36) | `server/repl/src/ml/IPS_Strict.ML` (the exemption) | noted, no hole (owner Q8, 2026-11-19): the exemption covers only the equations' own entries. A fact derived from them carries `skip_proof`, and Isabelle's oracle query reports it (`claude-work/2026-11-19-design-verdict-integrity/q9_quickcheck_deps.txt`), so the frozen strict mode flags such facts |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| EVAL-3 | High | The MCP-comparison arbiter compares neither the theorem's statement nor the definitions with the problem's: a final file may prove a weaker or changed statement under the target's name | `evaluation/MCP-comparison/common/arbiter.py` | open — recorded only (re-audit and design study, 2026-11-20); the statement comparison comes with the checker, designed and frozen (owner, 2026-11-20). G2 made the name match exact **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| SRV-43 | Med | The writable binds `server/repl/thys` and `server/repl/lib` (docker-compose) let ML run in the permissive mode persist into later sessions and gateway starts | `docker-compose.yml` | open — recorded only (design study, 2026-11-20); isolation is frozen until the administrator approves and the server is free (owner) |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| FILL-20 | Low | The fill check's open edges (E4's residues): nitpick does not run for a target whose try0 proof was refused; a `sorry`-closed local fact used only through the simpset cannot be named, so it gets no `depends_on` credit (refused, the conservative side); a proof ending in `.`, `..` or `qed <method>` counts as unchecked; the check's cost on a large session (HOL-Analysis) and `parallel` > 1 live are not measured | `services/fill_checks.py`, `fill_stages.py` | **open** (recorded, after the merge) Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | — | — | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| FILL-34 | Low | The final check's remaining edges: a DELETE that meets the job's own end answers `cancelled: true` for a job that ends `done` (FILL4-6); in the permissive mode the final load's own errors are not read, a clean row whose proof fails there gets `confirmed: false` through its re-check only (FILL4-7); release, close and reap give one reason; an assumption equal to a sorry rule's case premise counts as resting on it; a later sibling's sorry is not in `prior` (an earlier one is; corrected in the fourth fix round, SORRY5-5); the climb stops at 16 levels | `services/fill_final.py`, `REPL.ML` | **open** (recorded). Fourth fix round: the release/close/reap reasons (FILL-42); the case-premise limits now in FILL-38. FILL4-6 still holds: a DELETE that meets the job's own end answers `cancelled: true` (`fill_sorries.py` `cancel_job`, the `job.ending` wait); the fourth fix round did not handle it (corrected in the fifth fix round, EVAL6-3) Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | — | — | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| FILL-38 | Low | Decision 4's remaining limits: not seen: what an enclosing goal receives after the target (a later sibling), goals above the 16th enclosing one, an apply-style subgoal premise used without `subgoal premises`, a rule whose premise has not the case premise's shape; counted although unused: an assumption at an obtain's level, a same-shaped fact given by `using` before `proof` | `REPL.ML`; the one list is REPL.ML's ("Known limits: the ONE list"; fifth fix round EVAL6-4): CLAUDE.md and `client/execution.py` point to it, the LSP fill docstring copies it in short, numbered as there | **open** (recorded); fifth fix round: the list now has eleven items, (1) is FILL-47 Replacement round: the limits are Isabelle's own blind spots, one list in `client/fill_limits.py` (MCP-39). | — | — | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| EVAL-23 | Med | The MCP-comparison arbiter strips comments with its own regular expression before it looks for `sorry`, `oops` and the target theorem, and the stripper does not know string or cartouche literals, so a `(*` inside a literal can hide a later `sorry` from it (permissive mode only; residue R1 of `AUDIT_G1_G6.md`, Bug 56) | `evaluation/MCP-comparison/common/arbiter.py` (`strip_comments`) | **open** (owner, 2026-11-27: Bug 56 stays resolved and this residue gets its own row). Fix direction, by the owner's core rule "we do not rebuild what is already provided by Isabelle": the arbiter asks Isabelle (the server's `Thy_Header`-based parse of sheet 2.8, or the build's own verdict) instead of its own stripper; the evaluation track or 2.8's round **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | — | — | `claude-work/2026-11-20-verify-findings/AUDIT_G1_G6.md` (R1) |
| FILL-29 | Low | The final check's open edges: it does not run after a memory error's stop or on the job's own exception path (the brief's A2 named a suspension's stop: a load at the critical tier against decision 1's hold on adding calls; waits for the owner), nor after a release, a close or an idle reap (the lease ends with the job), so dependent rows are unconfirmed and not proved; a candidate whose owner never ran a check costs a second final load; a host cannot be mapped when two replacements share a submitted line (that row is unconfirmed); its cost is bounded by its own operation budget, not `max_total_s` | `services/fill_final.py` | **open** (recorded). Third fix round: the memory stop decided (owner open item 1 = (a)); `max_total_s` and the ETA fixed and a lost helper no longer stops the check (FILL-31); the rest in FILL-34 Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | — | — | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-47 | High | A goal or block that holds a proof that failed hides a sorry at that level: Isabelle2026 reads a derivation only as a whole, so the per-node guard of FILL-35 does not hold (SORRY6-1, SORRY6-2) | `REPL.ML` | **open by decision** (owner, 2026-11-24, Q1 (b): as Isabelle shows it). Known limit (1) of REPL.ML's one list; the statements corrected; the sorry is seen once the proof is fixed. Under design A a failed proof reads "could not be read" on a row and `cannot_be_read` on its lemma (FILL-54). | `938f5ef` | `tests/test_round2_fixes5_a1.py` (the harness's forked cases) | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-65 | Med | When two fill workers (`parallel` > 1) fail in the same event-loop turn, the job's `error` names one of the two errors, chosen by the order of a set (measured: either one, depending on the Python version and run), and the other error is neither answered nor logged: `run_pass` collects the stopped workers with `gather(return_exceptions=True)` and raises only one (`claude-work/2026-11-27-study-taskgroup/case4_repeat.txt`). By reading, a step whose session became unknown (`SessionPoisoned`) never reaches this point: the memory hooks discard that step's own session and stop the job (`run_with_memory_hooks`, `_run_step`'s override), so no discard is lost; what is lost is the second failure's cause | `fill/fill_stages.py` (`run_pass`) | **open** (owner, 2026-11-27: recorded, not fixed now; the fill job is another agent's work in development). Fix direction: log every stopped worker's error and choose the reported one by time, not set order | — | — | the TaskGroup study, `claude-work/2026-11-27-study-taskgroup/` (case 4) |
| TEST-19 | Low | `tests/test_round2_fixes6_c2.py::test_u4_a_delete_with_a_release_of_the_same_lease_keeps_the_jobs_body` is flaky: it starts the release once the job reads `ending`, but the release reports `fill_job` only when its own cancel still finds the job running (`routes/sessions._cancel_fill_job`); when the DELETE's end completes first, the release answers without `fill_job` and the test fails. Measured 2026-11-28: 1 of 160 fresh processes at `209420a` and 1 of 160 at round 4's head, 0 of 300 calls in one process at either; one failure in round 4's container unit run | `tests/test_round2_fixes6_c2.py` (the fill track's) | open: the test should hold the job's last step until the release's cancel has begun (a fake step that waits on an event), not race it | — | — | the review of round 4, 2026-11-28 |
| IR-35 | Low | Strict-mode false positives: `fun eval :: …` is refused; `oops` sets `used_sorry: true` though nothing is stored; strict big-step refused a theory named like a library theory (`List`) with a raw "Duplicate theory name" (round 3 implementation review, reviewer B) | `strict/strict_check.py`, `server/repl/src/ml/IPS_Strict.ML` | library-name case fixed 2026-11-16 with IR-20 (`ebc60cc`): the check theory imports the submitted theory by its session-qualified name and asserts its long name; Isabelle allows one theory of a base name per ancestry (`Pure/context.ML`, `eq_thy_consistent`), so the strict check cannot check a theory named like one of its ancestors and says so in plain words, while the permissive build builds it. The `oops` flag stays (accepted by the round 3 re-review: without it an abandoned claim reads as proved). The `fun eval` refusal stays by the owner's S3f-D1 (the token `eval` is refused in every spelling; `claude-work/2026-11-13-plan-scala-backend-findings/REPLY_REVIEW_IMPL_ROUND3.md` §2.6). Row added 2026-11-27 (history out of the code): the code named the ID | `ebc60cc` | `tests/test_s3f_check_theory.py`, `tests/live/test_ir20_global_theory_live.py` | `claude-work/2026-11-16-audit-round3-implementation/`, `claude-work/2026-11-16-impl-round3-review-fixes/` |
