# DESIGN_CHOICES.md

Design rationale for Isabelle Pool Server (renamed on 2026-10-05), written down after the fact so the choices — and the
roads not taken — survive the people who made them. Format per choice: what we chose, what
the old/alternative option was, pros and cons of each, why the chosen option won, and what
possibilities the choice deliberately gave up. Bug numbers refer to ISSUES.md (open bugs) and
ISSUES_ARCHIVE.md (resolved ones); deeper
histories live in the internal working notes (not tracked).

---

## 1. Isabelle Pool Server — from local REPL gym to a concurrent server

### 1.1 Deployment model: embedded Python library → HTTP service

**Old:** the earlier prototype was an in-process Python library. Every training/eval worker
embedded its own REPL and spawned its own Isabelle.
**Chosen:** a FastAPI HTTP service (`server/`) owning all Isabelle state; clients speak REST.

- *Embedded pros:* no network hop, no serialization, trivially simple to start.
- *Embedded cons:* every worker pays full Isabelle startup; no sharing of warm sessions; no
  central resource control (N workers = N uncoordinated multi-GB `poly` processes); Python-only
  clients; nothing to monitor.
- *Server pros:* one warm pool shared by all clients; central admission control, metrics
  (`/metrics`, Grafana), and crash recovery; language-agnostic (the MCP server, eval scripts,
  and curl are all just HTTP clients); containerizable for cluster use.
- *Server cons:* operational surface (leases, pools, timeouts), request/response overhead,
  and a whole class of concurrency bugs we then had to fix (Bugs 1–8).

**Why:** the target workload is many concurrent LLM agents/rollouts against a resource that
costs gigabytes and tens of seconds per instance. Sharing and gating that resource is the
whole game; an embedded library cannot do either. **Abandoned:** the local install path
(an old installer, removed 2026-11-10) is unmaintained — the server assumes the container layout (`/app`,
`/opt/isabelle`) and that is deliberate: one supported layout instead of N half-working ones.

### 1.2 Prover bridge: Scala-side PIDE via Py4J → one gateway JVM

**Chosen:** a Scala program (`server/repl/`, an Isabelle component) using Isabelle's own Scala API (Headless PIDE sessions),
exposed to Python through a single Py4J gateway JVM.
**Alternatives:** (a) the official `isabelle server` JSON/TCP protocol; (b) research bridges
(scala-isabelle / PISA-style); (c) driving `isabelle console` as a subprocess REPL.

- *(a) pros:* stable, documented, no custom Scala. *cons:* too coarse — no per-command status
  inside a document, no transient probes, limited document-edit control; exactly the
  capabilities `verify_chunk`/`diagnostic` are built on.
- *(b) pros:* faster start. *cons:* third-party maintenance risk, and we still would have
  needed custom ML plumbing (subgoal/fact extraction in `server/repl/src/ml/`).
- *(c) pros:* trivially simple. *cons:* scraping stdout of a console is fragile, has no
  document model at all, and cannot express rollback/checkpoint semantics.

**Why:** the product differentiator is *fine-grained feedback* (which line failed, which line
is looping, state probes that don't pollute the script). Only the PIDE document model offers
that, and PIDE is only fully reachable from Isabelle/Scala. Py4J then bridges Scala↔Python
with the least ceremony. **Cost accepted:** a hand-maintained mirror (`ReplBackend` Protocol
in `repl_backend_gateway.py`) that must stay in sync with the Scala class.

### 1.3 One shared gateway JVM vs JVM-per-session

**Chosen:** all sessions live in one JVM; each `ReplBackend` owns its own Isabelle session
(own `poly` process and PIDE document), so state queries read that document's own results
and need no per-backend routing. (Until 2026-09-30 a `channel_id` tag routed ML→Scala
channel replies to the right backend; the channels are gone — see 1.14.)
**Alternative:** a JVM per session.

- *Per-session pros:* crash isolation; no cross-session interference.
- *Per-session cons:* a JVM heap per session on top of each `poly` process — memory roughly
  doubles; multi-second JVM spawn per session.
- *Shared pros:* amortized JVM cost; instant backend creation.
- *Shared cons:* shared fate — when sledgehammer bursts OOM-killed the JVM (Bug 6), every
  session died at once.

**Why:** memory is the binding constraint (each session's `poly` is already 1.5–2.5 GB); a
per-session JVM would halve pool capacity. The shared-fate risk was made acceptable by
**gateway crash recovery** (detect dead JVM → purge sessions → rebuild, instead of a bricked
server) and by removing the crash *causes* (sledgehammer semaphore, memory admission).
**Note:** each backend still constructs its own Scala `Session_Manager` (own in-JVM Isabelle
server); a shared variant exists but is unused — consolidation is a known open item.

### 1.4 Backend concurrency: one dedicated worker thread per session

**Chosen:** `ThreadedBackend` — every session's Py4J calls are serialized through a single
worker thread and a job queue.
**Alternatives:** a lock around backend calls; or trusting async/await.

- The Scala backend is not thread-safe and Py4J multiplexes one socket, so *some*
  serialization is mandatory. A plain lock serializes too but lets calls run on arbitrary
  threads (including the event loop — see 1.9) and gives no place to implement drain/reject
  semantics on shutdown. Async doesn't help: the underlying socket calls are blocking.

**Why:** a queue-owning thread gives ordering, a natural shutdown protocol, and a single
choke point for instrumentation. **Hard-won lessons encoded here:** `exit()` must go through
the same queue (calling it directly raced in-flight jobs — Bug 1), and the shutdown guard
must not reject the backend's *own* exit job (Bug 8 — the regression that silently leaked
every session's poly process).

### 1.5 Session lifecycle: LRU pool + exclusive leases + dependency-key reuse

**Chosen:** sessions live in a capacity-capped LRU pool; a client *acquires* a session and
gets an exclusive lease token (`X-Lease-Id`) that all session operations must present;
sessions are reusable across clients when their **dependency key** (sorted imports + field
hash) matches; idle and abandoned-lease sessions are reaped by a background sweep.
**Alternatives:** create-and-destroy per request; sticky client→session affinity without
tokens; no reuse at all.

- *Create-per-request:* correctness by construction, but a 30–60 s session start per request
  is unusable interactively.
- *Sticky affinity without leases:* races the moment two workers guess the same session, and
  leaks sessions when clients die silently.
- *Leases pros:* exclusive use is enforced by the server, not by client discipline;
  expiry (`MAX_LEASE_AGE`) plus force-close bounds the damage of a vanished client. There is
  a formal concurrency proof for acquire/release (`evaluation/Server_Concurrency.thy` of the
  evaluation repository).
- *Reuse pros:* amortizes the dominant cost. *cons:* a reused session carries document state.

**Why:** leases give multi-client safety with a self-healing failure mode. On reuse, the
proof-leakage incident (an agent reading a previous attempt's proof via `source()`) taught us
the refinement now used by the MCP layer: **clean-only reuse** (`reuse_dirty=False`) — reuse
is only worth its risk when the session has no command history. **Abandoned:** cross-client
sharing of *dirty* sessions, and the Scala-side session cache (`enable_cache`, default off) —
PIDE-level sharing of one session between backends was never made safe enough to trust.
**Enforced by the server (owner, 2026-11-20, A3 (a)):** the default acquire (`reuse_dirty=True`)
still handed a used session to the next client with its document, history, last report,
checkpoints and fill job (verify finding J-N1). Now a used session that goes to a new lease starts
clean: those records are cleared at acquire, and the document is reset (a new prover) before
the new holder's first call, unless that call is a whole-document load, which resets anyway
(`smallstep/clean_start.py`). `reuse_dirty` only chooses whether a used session may be reused.

### 1.6 Memory management: JVM-heap heuristics → cgroup admission control

**Old:** the Scala layer measured `Runtime.getRuntime` JVM heap and made "memory decisions"
that were never actually wired to anything — and measured the wrong thing anyway (each
session's memory lives in a separate `poly` OS process the JVM cannot see).
**Chosen:** a Python `MemoryMonitor` reading the **container cgroup** (the number the OOM
killer actually uses) — or, on a native cgroup-v2 host, the server's **own cgroup directory**
(`/proc/self/cgroup`), so a systemd `MemoryMax` on the unit or a `systemd-run --scope` applies
to the gate (2026-10-20) — corrected by subtracting reclaimable `inactive_file` page cache;
admission control before session creation; under pressure, evict idle sessions (never
busy/leased ones) before refusing with 503. *Superseded in part:* the rules now in force (one
plan function, a close that waits for its prover's exit, no retry, the relief at critical) are
stated, each with its reason, in `docs/MEMORY.md`, the one source; this section keeps the history.

- *Per-session quotas (alternative):* poly offers no cooperative way to cap or account its
  heap from outside; enforcing per-process rlimits kills sessions mid-proof unpredictably.
- *Do nothing / trust the OOM killer (alternative):* the killer takes the shared JVM first
  (biggest RSS) — one greedy request destroys every session (Bug 6's failure mode).

**Why:** admission at create time plus bounded eviction is the only lever that matches where
the memory actually is. The page-cache correction came from the close-then-create race:
teardown → kernel accounting lags → false "no memory" rejections (the close now waits for the
prover's exit instead, `docs/MEMORY.md` §2.4).

**Update 2026-10-17 (memory awareness, plan `claude-work/2026-10-17-plan-memory-mcp-awareness`):**
the cgroup stays the truth for the total; on top of it:

- *Attribution from the ML side (owner decision D2):* a Query_Operation in `REPL.ML`
  (`isabelle_pool_server_mem`) returns the session's ML pid (read from `/proc/self` — `PolyML.ml_pid`
  and `Posix` are hidden from user-level ML by the sanitized name space) and the Poly/ML runtime
  statistics; the server reads the process's resident size (+ sledgehammer children) from `/proc`
  once per sweep and keys "prover alive" on pid + start time. Isabelle itself runs an
  `ML_Statistics.monitor` poly next to every session, so `Session.runtime_statistics` already
  streams the same heap numbers — a possible zero-overlay source later.
- *Facts, not advice (D4):* every 503 body carries an `error` key with the structured facts,
  every response an `X-Memory-State` tier (cached, no I/O), `GET /api/v1/memory` the full picture;
  results carry `error_kind` (`memory` from the ML out-of-memory text, `prover_died` from the
  request-path death check — a dead poly otherwise answers a step with stale output). The MCP
  servers word the advice (§2.10).
- *Leased sessions are never evicted (D3):* the server reclaims idle *unleased* sessions
  (largest first when sized) and reminds clients; the MCPs let their own go (scratch TTL,
  `release_idle`). **Exception (B-22, 2026-11-14):** a gateway that runs out of memory is
  replaced (`ISABELLE_GATEWAY_FATAL_ON_OOM`, default on, from fork PR #6), and every
  session on it ends, leased ones included. **Second exception (B-23, 2026-11-15):** a run
  kept by an incremental `PUT …/document` that outlives `ISABELLE_KEEP_MAX_S` (default the
  request cap) is stopped by a reset of that session's document, leased or not; the session
  stays, shows the run as `background_since` until then, and its next load says why it
  starts fresh (SRV-23).
- *Admission on the reading (the memory round, design (B), 2026-11-25; superseding the budget
  admission with per-field estimates and reservations):* a create or build is admitted only on a
  fresh reading under the threshold and the floor, nothing estimated; creates run one at a time,
  so each reading includes the previous create's prover (the live runs had shown concurrent
  creates all passing a gate read before their provers existed). Builds keep their slot count and
  do not bypass the gate; native hosts fall back to `/proc/meminfo` (the gate used to read 0
  there); `external_pressure` names memory held outside the container. The rules now in force:
  `docs/MEMORY.md`.
- *The process table through psutil (owner, sheet 2.1 = (b), 2026-11-27; round 4):* psutil
  (`psutil>=7.2.2,<8`) reads the table, the trees and parent chains, the environment markers, the
  resident sizes, and signals the processes a kill ends (its handle holds the start time, so a
  reused pid takes no signal); `os.getpgid`, `os.killpg` and the `/sys` cgroup files stay stdlib.
  One module, `server/app/core/procfs.py`, reads what psutil does not give or only estimates: the
  `stat` line (state, `PF_EXITING`, start time in one read, so the identity and the state come
  from the same moment), `SigPnd`/`ShdPnd`, `oom_score_adj`, `MemTotal`/`MemAvailable` (psutil
  estimates where the kernel gives none) and `/proc/self/cgroup`. Two choices of the builder: the
  walks share one psutil scan (psutil's own walk scans the whole table per call, and the sweep
  and the solvers' sampler walk every prover), and the kill's wait stays a poll with the rule
  that a zombie has ended (psutil's `wait_procs` collects the server's own children with
  `waitpid`, taking the exit status their `Popen` or asyncio watcher reads, and counts another
  parent's zombie as alive). psutil's RSS equals `VmRSS` (checked on the container's provers
  before the change). Evidence: `claude-work/2026-11-27-impl-round4-psutil/`.

### 1.7 Heavy-operation gating: server-wide sledgehammer semaphore

**Chosen:** a global semaphore (`MAX_CONCURRENT_SLEDGEHAMMER`) queues sledgehammer requests; since
the memory round (2026-11-25) its count is fixed and no new solver starts while a fresh reading
says critical (`docs/MEMORY.md` §6).
**Alternatives:** unbounded (Bug 6: W=16 concurrent sledgehammers OOM-killed the gateway);
per-session limits (useless — the burst comes from *many* sessions at once).

**Why:** sledgehammer is itself a multi-prover parallel job; the measured throughput knee was
~4 on 32 cores, so queueing beyond that costs nothing and prevents the one workload class
that reliably killed the JVM. Backpressure (waiting) beats failing.

### 1.8 Execution granularities: small-step, `verify_chunk`, big-step — all three, with
`verify_chunk` as the centerpiece

**Old:** small-step only (one command per round trip, subgoals after each) — the natural REPL
inheritance.
**Chosen:** keep small-step (checkpoints/rollback/RL uses), add **`verify_chunk`** (a whole
chunk as ONE PIDE edit under a single wall budget, returning per-command
`ok/failed/running/unprocessed` in source order, a partial report naming the `stuck_line` on
budget expiry, and automatic rollback of failed chunks), and keep **big-step**
(`isabelle build` on a temp session) as the strict ground truth.

- *Small-step-only cons:* for an LLM agent, one command per round trip explodes rounds and
  tokens; per-command timeouts surface as opaque failures.
- *Whole-file-only (big-step) cons:* no incremental state, no "which line is looping",
  minutes per iteration.
- *verify_chunk cons:* `success=True` means "no command errored", NOT "theorem proved" — a
  subtlety that must be (and is, aggressively) documented, because agents will happily
  self-deceive. Proved requires `success ∧ ¬proof_open ∧ ¬used_sorry`.

**Why:** the chunk is the natural unit of LLM proof output. One edit checks it with
intra-chunk parallelism, and the per-command report converts "timeout" from a dead end into
actionable feedback (*this* line loops). Big-step stays because a fresh `isabelle build` is
the only verdict immune to warm-session artifacts — the comparison arbiter runs on it, and
the I/Q "attempt 10" incident (in-session check accepted a metis call that fails cold)
proved that independence matters. **Abandoned:** the RL-era vector environment
(`vector_step`/`vectorise`), removed from the backend in the restructure's phase 0 (REPL-14).

### 1.9 Event-loop discipline: every blocking call off the loop

**Old (implicit):** router handlers called session methods via `asyncio.to_thread`, but
`_create_session` still did gateway spawn and Py4J calls inline; sledgehammer/metadata paths
similarly leaked blocking work onto the loop.
**Chosen:** all Py4J traffic and process spawning runs in worker threads; the event loop only
schedules.

**Why:** observed failure — a busy JVM turned one inline Py4J call into a frozen server
(every endpoint, including `/healthz`, unresponsive). In an asyncio server there is exactly
one rule: the loop never waits on the prover. The alternative (multi-worker uvicorn) doesn't
fit because the SessionManager is deliberately a single-process singleton owning one gateway.
**Gap closed 2026-09-30 (audit SRV-1, ISSUES_ARCHIVE.md Bug 16):** the idle/pressure cleanup
coroutine used to call the synchronous `close_session`, the settle-sleeping memory relief and
the gateway probe/recovery inline; `/readyz` and `/` ran the (5 s-cached) probe inline too.
All of them now go through `asyncio.to_thread` (`Sweep.cleanup_once`), and
`tests/sessions/test_sweep.py` measures loop gaps during a sweep so the rule cannot regress
silently. `/metrics` never needed it: the instrumentator's endpoint is a sync `def`, which
FastAPI runs in the threadpool.

### 1.10 Diagnostics as transient probes with a syntactic guard

**Chosen:** `POST /diagnostic` runs read-only Isar queries (`thm`, `find_theorems`,
`print_*`, …) as *transient* PIDE edits — output captured, edit discarded, rollback chain and
history untouched — gated by an allowlist (leading keyword) + denylist (`ML`, `setup`,
file-IO anywhere) in `diagnostic_guard.py`, plus (since Bug 12) the ML-execution guard of
`input_guards.py` that every text endpoint shares.
**Alternatives:** let clients run queries through the normal step path (pollutes the script
and rollback chain; earlier sledgehammer probes literally leaked `ML_val` into saved proofs);
or allow arbitrary commands (a prover command like `ML` is remote code execution).

**Why:** agents need lookups constantly, and lookups must be free of side effects — both on
the proof state and on the host. The conservative guard knowingly rejects a few legitimate
queries (documented trade-off) because the denied class includes code execution.
**Scope note (2026-09-30):** the transient-EDIT mechanism now applies ONLY to `diagnostic`
(`probe_transient` — an arbitrary Isar command cannot run any other way). The state queries
(subgoals, in-proof, facts, sledgehammer, proof state) no longer edit the document at all —
they are overlay queries, see 1.14.

### 1.11 Per-session PIDE parallelism: modest fixed defaults, env-tunable

**Chosen:** `parallel_proofs=2`, ML `threads` capped at 4 by default (not 0 = auto),
overridable per deployment (`ISABELLE_PARALLEL_PROOFS`, `ISABELLE_SESSION_THREADS`).
**Alternative:** Isabelle's auto settings (each session grabs all cores).

**Why:** with M concurrent sessions, auto-threads oversubscribes cores M-fold and spikes peak
heap (a Bug 6 contributor). The cap trades single-session latency for pool stability. For
single-agent workloads (the MCP comparison), the right tuning inverts: one session, all
cores (`threads=8`) — which is why it's config, not a constant.
**Correction (audit REPL-8), itself corrected 2026-11-15:** the audit called
`ISABELLE_SESSION_THREADS` a no-op. It is not: Isabelle2026 routes the session's `threads`
option to the ML scheduler (`isabelle_process.ML:190-199`, `future.ML:314-321`). Measured
2026-11-15 in one HOL session each (M2, the live layer's own gateways): `threads=2` gives
4 scheduler workers and 9 ML threads; `threads=8` gives 16 workers and 21 ML threads.
The levels of `ISABELLE_PARALLEL_PROOFS` (default 2), as Isabelle reads them in an interactive
session, which every IPS session is (a `Headless.Session`): 0 checks proofs sequentially, and any
value above 0 gives Isabelle's interactive level 3, which forks proofs at every level, nested
`have`/`show` bodies included (Isabelle2026 `Pure/PIDE/interactive.ML`, `parallel_proofs`), so 1
and 2 act the same. The batch levels (1 top-level proofs only, 2 also nested ones) apply to an
`isabelle build`; big-step's builds do not read this setting. Measured against 0: about 8x on
independent structured proofs.

### 1.12 Container is the unit of deployment — and must be native-arch

**Chosen:** everything runs in one container (repo volume-mounted for dev, heaps in a named
volume); the image builds for the host architecture, selecting the matching Isabelle tarball
(x86-64 vs ARM) with a mirror-fallback download chain.
**Old:** `platform: linux/amd64` pinned — which silently ran the entire prover stack under
qemu on Apple Silicon at a 5–20× penalty (session creation went from ~1 min to many minutes;
one heap build measured 15+ min emulated vs 2m56s native).

**Why:** Isabelle's path assumptions and component registration make "works on my machine"
expensive; one blessed layout keeps it reproducible. The arch lesson is recorded because it
was invisible: everything *worked*, just absurdly slowly.

### 1.13 Imports: static verified heaps in a shared heap pool — not live file sync

**Chosen (2026-08, for the LSP-like read-only mode):** imported theories are **static** for
a session's lifetime and are served from **verified session heaps** — each project is built
once with `isabelle build -b` (build passing IS the verification gate), kept in a
server-side heap pool, and shared by every session working on that project. Agents write
qualified heap imports (`imports "HeapTest.Bar"`); the wrapper theory states them (the
header-overwrite behavior in `edit_utils.scala` is load-bearing: a document's own import
list only gates loading — the visible context comes from the wrapper). Stale sources →
explicit rebuild, never silent live re-sync. Whether a heap is stale is Isabelle's own `build -n`
since round 7c (1.21); before it, an outdated heap that IPS's hash missed was rebuilt silently by
Isabelle's session start, inside the gateway JVM.
**Alternative researched and rejected: live draft-node syncing** (editor-style: watch/pull
file changes, `use_theories` reloads, dependencies auto-open — Isabelle-MCP's model).
A second alternative, the **overlay/query-operation query layer** (Pure's
`Query_Operation`, no vscode fork needed), was also fully researched and validated as
feasible — then deferred, not rejected.

- *Live-sync pros:* imports editable mid-session; matches how human editors work.
- *Live-sync cons:* it is an IDE feature, and our workload is agents — dependency sets are
  fixed per attempt, the agent edits the entry file, and mid-run import changes essentially
  don't happen. It also needs the full style-4 stack (real-path nodes, perspective-driven
  evaluation, live dependency manager, document-bookkeeping rework) — weeks, for a
  capability agents won't use. Spike evidence: file-backed nodes accept content reloads but
  not interactive probe edits (without perspective work), and the probe ML environment
  cannot reach them (ML envs inherit only through imports — hard Isabelle semantics).
- *Heap-pool pros:* build = verification (an unbuildable import can never be served);
  startup ~4 s vs tens of seconds re-checking sources (this is also the fix for the slow
  HOL-Computational_Algebra-scale wrapper loads); heap pages shared read-only across
  sessions via mmap/COW; imports are Milan's reuse boundary made explicit (the original REPL prototype
  already treated "import a finished theory" as the freeze point for sharing results).
- *Heap-pool cons:* import edits require an explicit rebuild (deliberate — that IS the
  gate); agents must write qualified names (a header-normalization shim is a deferred
  option); disk footprint of the pool needs watching (PISA's ~35 GB/instance duplication
  is the cautionary tale — our pool builds once per project, not per instance).

**Why:** the target is agent workflows (training/eval + MCP), not interactive editing. The
heap model gives verified, fast, shareable imports with one small Scala change (`dirs`
plumbing), while live sync buys nothing agents use and costs the largest reconstruction on
the table. **Given up (deliberately):** live import editing without rebuild. The overlay query layer
was deferred here and then ADOPTED on 2026-09-30 as the mechanism behind every state query
(1.14); what remains unadopted is only its "any node" generality — queries still target the
session's own document. Full
evidence was in the 2026-08 research notes (`research-use-theories-spike`,
`research-heap-pool`, `research-style4-feasibility`, `research-lsp-readonly-mode/
IMPORT_SYNC_PLAN.md`) — NOTE (2026-09-30 review): those folders are no longer under this
tree's internal working notes; the surviving record is this section and the work log in ISSUES_ARCHIVE.md. The
overlay path's sledgehammer parity became `sledgehammer_at`, and since 2026-09-30 the same
machinery backs every state query (1.14); the generic one-registration diagnostic
dispatcher proven in that spike remains a possible upgrade for `diagnostic`.

### 1.14 State queries as PIDE overlay queries — not probe edits (2026-09-30)

**Old:** every read-only state question (open subgoals, in-proof, local/global facts,
sledgehammer, rendered proof state) was an `ML_val ‹Repl.send_*_tagged …›` command appended
at the document tip; the ML side pushed the answer back through a per-backend
`Scala.Fun_Strings` channel queue tagged with the backend's `channel_id`, the Scala side
blocked on that queue, waited for the probe to consolidate ("settle"), then removed the
edit (`discard_last_edit`). Finished theories needed a second path that inserted the probe
*before* the trailing `end`.
**Chosen:** every state query is a PIDE **overlay query**: a `Query_Operation` registered in
`REPL.ML` (since restructure step 13 in `IPS_State_Queries.ML`, the sledgehammer one in
`IPS_Sledgehammer.ML`, 1.17) (`isabelle_pool_server_goals`, `_in_proof`, `_local_facts`, `_global_facts`, `_state`,
`_sledgehammer`) is attached as a temporary overlay to the document's **last command**
(`Document_Utils.current_state_host`; the command before `end` for the fact queries on a
finished theory), runs against that command's result state — which IS the current toplevel
state — and each `writeln_result` becomes an instance-tagged entry in the host's
`command_results` that `Document_Utils.overlay_query` collects under a per-query budget and
then removes the overlay. Nothing is inserted. The LSP-like `sledgehammer_at` (host = the
command at a line) and the stepwise `sledgehammer` (host = last command) are now one
operation. `probe_transient` (`diagnostic`, 1.10) stays insertion-based because it runs an
arbitrary Isar command.
**Alternative kept in mind:** patch the insert/discard bracket (`with_probe_settle`) so a
retried probe is discarded first — the minimal fix for the leak (audit REPL-1).

- *Probe-edit pros:* no PIDE-internal API beyond text edits; the ML function sees the
  toplevel state directly. *cons:* a read-only question implemented as a mutation that must
  be undone — every bug in this area was a restoration bug: a probe whose channel reply timed
  out stayed in the script and the rollback chain forever (REPL-1; `_MLVAL_RE` in
  `build_verify.py` existed to scrub such residue out of bigstep text; an earlier incident
  needed two `rollback` calls to undo one line); the ML→Scala channel plumbing (~200 lines of
  queues, `CH:` tags, `Scala_Functions` service) was shared JVM state that one ML compile
  error broke for every session at once; the settle barrier was an unbounded wait (REPL-2);
  finished theories needed a special insertion path.
- *Overlay pros:* zero document mutation — the leak class cannot occur; results come back
  through PIDE's own `command_results` with a PIDE-generated instance id (no queues, no
  routing, no shared mutable state between backends); the wait is bounded by construction
  and removing the overlay IS the cancellation (PIDE drops the print task); one host
  selection rule replaces the finished-theory special case; the output is XML with markup
  intact, which is what structured feedback (audit REPL-7) will need. Net −300 lines.
- *Overlay cons:* an overlay's print task runs only after its host command has finished
  evaluating, so a query issued while a long command runs returns "timed out" at its budget
  instead of an answer (the same visible outcome as the old channel timeout, now bounded); the
  ML function's return path is `writeln_result` per line rather than a typed list.

**Why:** the migration (owner decision, Option B: migrate directly rather than patch first)
removes the whole class of restoration bugs instead of fixing one instance, deletes more
code than it adds, and unifies the two MCPs on one mechanism that had already been validated
in production by `sledgehammer_at`. Verified live on the Isabelle2026-RC2 image
(internal working notes): all probes in proof / after `qed` / after
`end`, `verify_chunk`'s internal probes, no `ML_val` in the source at any point, and a query
against a still-running 45 s command failing cleanly at its 20 s budget with no residue.
**Given up:** the forked, non-blocking ML sledgehammer thread (the overlay's print task is
the async unit now) and the `ISABELLE_REPL_*_TIMEOUT` knobs' old meaning as channel poll
timeouts — same names, now overlay wall budgets.

### 1.15 Every prover wait is wall-bounded; a timed-out small step rolls back (2026-09-30)

**Old:** one helper, `stable_node_snapshot`, waited until *every* command in the node was
consolidated, with no deadline, and almost every read went through it — including the
purely syntactic ones (where does the header end, is the last command `end`, which command
contains line N). `verify_chunk` had its own budgeted loop; nothing else did. A looping
`metis` sent through `POST /commands` therefore blocked the session's single worker thread
for as long as the loop ran: the Python future timed out, the JVM never returned, and every
later request queued behind it (audit REPL-2, ISSUES_ARCHIVE.md Bug 15).
**Chosen:** two snapshot primitives with different contracts — `node_snapshot` waits only
for a *stable* session (no pending edits) and is used by every syntactic or
read-what-is-there query; `settled_node_snapshot(budget_ms)` waits for consolidation under a
deadline and reports whether it settled, and is used only where a command's *results* are
printed. The budget is the request's own timeout, threaded from Python into `step` and
`diagnostic` (the Python future timeout sits a grace period above it, so the backend's
answer always arrives first). Waits with no request behind them (`rollback`)
use one env default. **On expiry, `step` discards the command it inserted** — the same rule
`verify_chunk` has always applied — and returns `success=false` with an error naming the
timeout.
**Alternative (Option B, rejected by the owner):** keep the timed-out command running and
report "still running"; the worker is freed, but PIDE evaluates strictly in document order,
so every later command would queue behind the runaway inside the prover and the client would
have to `rollback` by hand before doing anything useful.

- *Roll-back pros:* the session is immediately usable, the retry story is one line ("retry
  with a larger timeout"), and it matches the chunk path agents already know. *cons:* a slow
  but eventually-successful command no longer completes in the background — the small-step
  contract changed, and clients that relied on "timeout means still running" must adapt.
- *Read-only queries never waiting:* `goals_at_line`, hover, definition and the header /
  `end` checks now return what exists at that moment (jEdit semantics); the LSP `sync` is the
  barrier, which is what the file-sync contract already said.

**Why:** removing the edit is the only cancellation primitive PIDE gives us (REPL-3 is still
open), so "bounded wait + remove on expiry" is the strongest guarantee available without new
machinery, and it turns the worst failure mode (a wedged worker until the lease reaper) into
an ordinary error result. **Given up:** background completion of timed-out small steps.
`sync_document` deliberately keeps its "leave the replace in place on timeout" semantics
(there is no single insert to remove), but nothing blocks behind it any more.

### 1.16 One operation per session at a time (2026-11-15, SRV-26)

**Old:** a session ran each backend call on its own worker thread, so single JVM calls never
overlapped, but nothing kept a second request out of a running operation of several calls.
Two requests on one session interleaved call by call: a command sent while a reset-path
`PUT …/document` ran failed with "Cannot make edits without entering theory" in 19 of 21
trials, and a lemma sent beside a `by simp` reported no subgoal in 17 of 21 (live, before the
fix). Read routes did not mark the session busy, so the reaper and `close` could act during
them. **Chosen** (owner: L1–L4 (a)): an `asyncio.Lock` per session, taken by one helper
(`smallstep/session_ops.py`) at every session route, every fill-job step and the S16 sweep;
held until the operation's thread ends (a done-callback releases it), so a cancelled request
or an expired Python wait never frees the session under a running call; the session counts
as `in_use` while it is held. A request waits at most its own wait budget (the D12 rule), then
gets 409 `session_busy` with `Retry-After`: nothing ran, a retry is safe. After the fix: 0 of
21 in both trials. **Alternatives:** a `threading.Lock` inside the session (covers every
caller, but a waiting request parks a thread of the shared executor); refuse at once (the LSP
MCP's parallel reads would get "busy"); lock only mutating operations (reads would still see
half-done states and stay invisible to the reaper); hold the lock for a whole fill job (the
client is shut out for minutes). **Given up:** a request's worst case is now its wait plus its
run (CLI-2); the memory probe and the death check stay outside the lock.

### 1.17 The ML files: one per function, `init.thy` their one list (2026-11-27, restructure step 13)

**Old:** one file, `REPL.ML` (834 lines), held the ML half of every query (the sorry check, the state
queries, Sledgehammer, the fill probe, the pid, the strict registrations), and three theories listed
the ML files by hand: `IsabelleREPL.thy` (a session with no imports), `init.thy` (the template of every
generated wrapper) and the sorry-check harness's theory; two functions shared the name `local_facts`.
**Chosen** (owner, 1a = M1 and 1b = (c)): one file
per function (`IPS_Text`, `IPS_Sorry_Check`, `IPS_State_Queries`, `IPS_Sledgehammer`,
`IPS_Fill_Probe`, `IPS_Prover_Pid`, `IPS_Strict_Queries`, after `IPS_Strict`), each query's
registration beside the code it calls, at the top level after the file's structure, the strict
registrations outside `IPS_Strict.ML` (big-step embeds it); and no base theory: `init.thy` is the one
list, the default theory `IsabelleREPL` is generated from it under the same name and path (the owner:
"The init.thy and IsabelleREPL.thy are actually the same except import has a placeholder"), and the
harness builds its base from it with `ThyInit`'s own substitution. The record's pin covers that base
theory and every file `init.thy` loads: the harness loads them all, so a change to any of them (the
fill probe's too) is recorded again, a light run that shows nothing the harness reads changed. A wrapper is written only when its text differs, through a temporary file and
`os.replace`. Behaviour-preserving: the harness printed the record's 489 lines unchanged before and
after the split, and the prover sees the same theories in the same order. **Alternatives:** one file
(M0); all registrations in one last file; a base theory `IPS_Base.thy` that loads the ML and that
each wrapper imports (sheet 1b (a): checked equal in the harness, but one more theory node and name).
**Given up:** the ML structure `Repl` (each file's structure is named after the file).

### 1.18 A document load restarts the prover only when it must (2026-11-28, round 6, Zhicheng Hui's PR #3)

**Old:** every whole-document load that did not take the incremental path reset the backend first, a stop
of the session's prover and the start of an identical one, the first load of a new session included (4.3 s
median on a fresh HOL session locally, the fork measured 21 s with a large heap); and an incremental load
fell back to that reset whenever the character diff placed its first change inside `theory … begin`, which
it did for a lemma inserted right after `begin`. **Chosen** (owner O4 (a), the port of the fork's PR #3):
the load resets only a backend that is not pristine (`Session._load_resets`): a call that may change the
document reached it since its prover started (`backend_used`, set in `backend_waits.call_backend` before
every call but a declared read, cleared by every successful reset), a new lease's clean start is owed, or the
Scala session cache is on. A pristine backend holds the state a reset gives (the same `new Repl_Session` of the
same theories, field and directories), and its reads change nothing (no theory is entered, so each answers at
once). The header check diffs after the common prefix and ends the header at `begin`; an edit at its end that
leaves no whitespace after `begin` is still a header change. Measured: the first load 4.32 s → 0.43 s; a lemma
inserted after `begin` is incremental, with no prover start. **Alternatives:** the fork's flag, set by every
call (the full-file load's own header read would keep every reset); a list of the calls that change the
document (a call added later would skip a needed reset); a flag in the JVM. **Given up:** nothing the caller
sees but time; two glued header edits that the incremental path applied before (with `thy_name`, `beginlemma
…` read `success: true`) now take the reset path and answer as the same text on a fresh session (SRV-125).

### 1.19 A killed big-step build: the build tool's exit code and the sessions' kill rule (2026-11-28, round 7a)

*The rule as it is now, with its reason, is stated in `docs/MEMORY.md` §7; this section keeps the choice's
history.*

**Old:** a failed build was a memory error when the build tool exited by signal 9 (137 or −9) or when
Isabelle's build log database recorded return code 137 for the build's session (an SQLite read of
`<heaps>/<ML_IDENTIFIER>/log/<session>.db`), and every such kill answered 503 `memory_pressure`, scope
`container`, whoever sent the signal. **Chosen** (owner, sheet 2.6 (a) and the big-step kill rule (a),
2026-11-27): the build tool's own exit code alone says "killed" (the database read and its setting
`ISABELLE_HEAPS` are gone), and the build follows the sessions' kill rule (§2.11, decision 1): the
container's OOM-kill count is read when the build's process starts and when it ends; a kill while it rose
answers 503 `memory_pressure` as before, a kill while it did not rise, or with no count to compare, the new
503 `build_killed` (`state: unchanged`, `retry: unknown`, `killed_by: signal_9`, `memory_cause: unknown`),
in the sessions' words (`prover_judge.kill_words`); both MCP servers word it. The premise was settled live
first, on the code before the change: a looping build on the HOL image, its prover killed by hand, answered
with the build tool's exit by signal 9, not the database's record (Isabelle's build tool exits with the
largest return code of its sessions, and a killed session keeps 137). **Alternatives:** keep the database
read (b), which repeats the exit code; keep every kill a memory error. **Why:** Kubernetes, Docker and
systemd never set a memory cause from exit code 137 alone, and the sessions already follow that rule; one
rule keeps both answers in the same words and fields. **The time limit** (sheet 2.6 (d)): IPS's own kill at
the request's deadline stays the build's only time limit; Isabelle's build `timeout` option is not passed,
since its timer starts only after the JVM and the session setup and so cannot keep the request's deadline
(it would add a guessed start margin and remove nothing). **Given up:** a build whose prover was killed
while the build tool itself ended another way is a failed build, not a kill (a known limit,
`docs/MEMORY.md` §8).

### 1.20 Big-step on Isabelle's `process_theories`, heap builds on Isabelle's `Build.build` (2026-11-28, round 7b)

**Old:** big-step wrote a ROOT file into a temporary folder (with a guard against quotes, since the field
and the theory names went into its text), named the session `Build_<10 hex>_<10 hex>`, and ran
`isabelle ips_build -D <dir> -j 1 -o document=false -o browser_info=false <session>`; the heap pool ran
`isabelle ips_build -b -d <dir> <session>`. `ips_build` was a 200-line copy of Isabelle's `build` command
line with the preferences file off, to be re-synced at every Isabelle release, with a live test that
compared the two option lists. Each distinct big-step text left its build log database in the server
account's heaps folder. **Chosen** (owner, sheet 3.1 (b), "b with ips_build reduced the same way",
2026-11-27): two small tools of the component, each a fixed-argument call of an Isabelle function with
`Options.init(prefs = "")`.
- `ips_process_theories -l <field> -D <dir> <theory> [<check theory>]` calls
  `Process_Theories.process_theories` ("the proper way to process individual theories under program
  control", NEWS): Isabelle builds the theories as its private `Draft` session on the field's image, in a
  folder it creates and deletes with the session's build database, and the tool exits with the build's
  return code. No ROOT is written, every name is one argument, and no database stays; the strict check
  theory imports `Draft.<theory>`. Its options are those of Isabelle's `process_theories` tool, which
  reads no `ISABELLE_BUILD_OPTIONS`; `document` and `browser_info` keep their defaults (off).
- `ips_build_heap [-n] -d <dir> <session>` calls `Build.build` of one session with its heap stored, its
  options as Isabelle's `build` tool reads them (`ISABELLE_BUILD_OPTIONS` included) but for the
  preferences file; `-n` builds nothing and only checks that the session is current: the heap
  staleness check (1.21).
- `ips_build.scala` and its option-sync live test are gone; `ips_global_theories` stays.

**Alternatives:** keep the ROOT and `ips_build` (a); `process_theories` as distributed, with an IPS-owned
`USER_HOME` (c), not taken: it spreads the configuration over a second home. **Why:** the owner's core
rule, not to rebuild what Isabelle provides: the session description, its name and the option parsing
are Isabelle's, and only the fixed call is IPS's. **What a caller sees** (checked live, before and after,
under the cap): the same verdicts and `retry` words (15 real builds in both modes, the strict and
permissive heavy big-step live tests, the strict big-step cases of the verdict corpora); the error texts name the session `Draft`, lose the ROOT
positions and Isabelle's closing total-time line, and an unknown field reads `Undefined session(s):
"<field>"` in place of `Bad parent session "<field>" for "Build_…"`. **Given up:** about 1.7 s per build
(4.9 s → 6.7 s on average for small theories on HOL): `process_theories` first checks that the field's
image is current (`Build.build_logic`, a second session load) before it builds the `Draft` session. A
build that IPS kills at the request's deadline (its JVM with it) leaves Isabelle's private folder, with its
`Draft` database, in Isabelle's temporary directory, as the killed JVM's own process files already did; a
build that ends by itself leaves nothing.

### 1.21 A heap's staleness is Isabelle's own `build -n` (2026-11-28, round 7c)

**Old:** at a session start on a project heap, the pool hashed the ROOT text it had stored at build time and
the project's top-level `*.thy` files, and compared the hash with the build's. It missed an edited user ROOT
(the stored text was hashed, not the file), a theory in a subfolder, and an ML file or any other file a theory
loads. The heap then read "ready", and Isabelle's own session start (`Server_Commands.Session_Start`, whose
`Session_Build` runs `Build.build` with `build_heap = true`) rebuilt the outdated image inside the gateway JVM,
with no admission, during the start; an `acquire` handed out an idle session on the old image. **Chosen**
(owner, sheet 2.5, "Yes, after one measured run"): `check_stale` asks Isabelle. The pool's build tool with
`-n` (`ips_build_heap -n -d <root_dir> <session>`, `Build.build` with `no_build`) builds nothing and exits 0
only when Isabelle's digest of the session's sources (its ROOT entry, its theories, the files they load), its
ancestors' heaps and its own image match its build record (`isa:src/Pure/Build/build_process.scala`,
`start_session`). Exit 1 ("not current") and exit 2 (Isabelle's error: a ROOT that no longer reads, an
undefined session) answer 422 `heap_not_ready` "stale" with the reason, `retry: change_input`, and the record is
marked `stale`. A project without a ROOT of its own first has its ROOT written again from its top-level theories
and compared with the stored one, since Isabelle reads the stored ROOT, which cannot name a theory added since.
A check with no answer (it could not start, ended with another exit, or ran past `Heap.CHECK_TIMEOUT_S`, 120 s)
answers 502 `heap_check_failed` (`state: unchanged`, `retry: unknown`), and the heap's status stays. The check
runs off the event loop, one at a time server-wide (each is a JVM of about 1.2 GB for 3–4 s; `docs/MEMORY.md`
§4), on every session start on a ready heap, an `acquire` that reuses a session included; a check whose heap
was rebuilt or deleted while it ran marks nothing and never reads "ready". `fingerprint` stays as it was: it is
a field of the heap API and part of the sessions' pool key. **Alternatives:** keep the hash and extend it to
every file under the project (it would still miss what Isabelle counts: options, ancestors, the image itself,
files a theory loads from elsewhere); no check at all, leaving it to Isabelle's session start (an unadmitted
build inside the gateway at a session start). **Why:** the owner's core rule, not to rebuild what Isabelle
provides; Isabelle's digest is the one its own session start uses, so the two agree. **What a caller sees**
(R1, live, before and after, under the cap: `tests/live/test_heap_staleness_live.py`): after each of the three
changes the hash missed, a session start answered 200 in 8.3–8.8 s with the image rebuilt during it, and now
answers 422 stale in 3.3–3.9 s with nothing started; after the rebuild, 200 with the new code; a theory added in a
subfolder that nothing imports stays current; a new top-level theory of a project without its own ROOT reads
stale as before. During a build of the same heap Isabelle's `-n` answers exit 1 in the normal time (the build
cleared the session's record at its start), and IPS answers "is still building" from the pool's status, as
before. **Given up:** one JVM per session start on a project heap (`-n` median 3.47 s on a current heap, 3.55 s
on a stale one; a start on a current heap 7.9–9.8 s, was 4.5–6.5 s), also for an `acquire` that reuses an idle
session (3.6 s, was 0.0 s). The sessions' pool key holds the heap's build time
(`built_at`), so after a rebuild no idle session started on the old image matches, and an `acquire` starts a new
one on the new image (the owner's (a), 2026-11-28; SRV-129). Known limit: a change made between the check and the
session start is still rebuilt by Isabelle's session start inside the gateway.

---

## 2. MCP server — agent-facing design

### 2.1 Thin layer over the HTTP client — no prover logic in the MCP process

**Chosen:** `mcp_servers/` — the chunk-centric `stepwise/` server this part describes and the
LSP-like `lsp/` server of 2.9, over shared `common/` helpers — wraps `PoolAsyncClient`
(plain HTTP). No Py4J, no Isabelle,
no core edits.
**Alternative:** embed the gym in the MCP process (one fewer hop), or fork a special agent
server.

**Why:** the server already solved pooling, leases, memory, and recovery — duplicating any of
it in a second process would fork the truth. The MCP process becomes stateless-ish and
restartable at will; the extra HTTP hop is noise next to prover latencies. *Con accepted:*
MCP capabilities are capped by the HTTP API — which turned into a feature: every capability
an agent needed (diagnostic, verify_chunk) had to be added at the API level, where every
other client also benefits.

### 2.2 Sessions and leases are invisible to the agent

**Chosen:** the agent calls `enter_theory(name, imports)`; the pool acquires a leased gym
session behind the scenes, keyed to the MCP connection. `close_theory` (or a new
`enter_theory`) disposes it. The agent never sees `session_id` or lease tokens.
**Alternative:** expose `create_session`/`acquire`/`release` as tools (some Isabelle MCPs
expose their session machinery).

- *Exposed pros:* an agent could in principle juggle several sessions.
- *Exposed cons:* every round trip burns tokens on plumbing; models mismanage handles
  (the I/Q token-mutation incident is the canonical example of making a model carry
  credentials/handles it doesn't need); leaked leases block the pool for hours.

**Why:** the agent's vocabulary should be proof concepts, not infrastructure. The one real
capability lost (multi-session use) was reintroduced deliberately and safely as
`verify_batch` (2.6). **Refinements from incidents:** `_begin_theory` closes the just-acquired
session if `enter_theory` fails (else the lease leaks for `MAX_LEASE_AGE`), and acquisition
uses `reuse_dirty=False` so an agent can never inherit another attempt's document (the
confirmed proof-leak instance).

### 2.3 Connection identity: weak-keyed by the MCP session object (the "stdio key" choice)

**Chosen:** per-connection state lives in a `WeakKeyDictionary` keyed by the MCP
`ctx.session` *object*; stdio (or any transport without a session object) falls back to a
single pool-owned sentinel object (`_StdioKey`).
**Old:** a plain dict keyed by the string `f"conn-{id(ctx.session)}"`.

- *Old cons:* entries were never removed (dropped connections leaked state forever), and
  `id()` is a memory address — after GC, a **new** connection's session object can reuse the
  address and silently inherit the old connection's half-finished proof session.
- *New pros:* identity is bound to the object itself (recycling impossible by construction),
  and weak keys make cleanup automatic — when the transport drops the connection, GC removes
  the entry with no disconnect hook.
- *New cons:* no eager close callback for the underlying gym session; it waits for the
  server's abandoned-lease reaper. (A `weakref.finalize` + async close was judged more
  machinery than the residual risk warranted.)

**Why the sentinel:** weak dict keys must be weak-referenceable (a `str` is not), and a
stdio server has exactly one logical connection for its lifetime — so one strongly-held
sentinel object is both necessary and semantically correct.

### 2.4 `verify_chunk` is the ONLY execution tool

**Chosen:** one tool submits Isar text — one command or a whole proof — and returns the
per-command status report. No `step` tool.
**Alternative:** mirror the REPL (step/undo per command), as several Lean/Isabelle MCPs do.

- *Step-tool cons:* rounds ≈ commands; token cost explodes; the agent must orchestrate its
  own batching anyway.
- *verify_chunk pros:* matches how models naturally emit proofs (blocks); per-line feedback
  (`failed` with messages, `running` with `stuck_line`) tells the agent *where* to intervene
  — the design goal distilled from the Lean ecosystem survey (`lean-lsp-mcp`'s
  multi-attempt/diagnostics tools) in the internal MCP research notes.
- *Renderer choice:* terse summary by default, `detail=True` for the full table — token
  economy with an escape hatch. Failure messages are truncated; `proof_open`/`used_sorry`
  warnings are spelled out in the OUTPUT (not only in docs) because agents act on what they
  see this turn, not what the schema said.

**Why:** granularity is the token budget. One tool with rich output beats five chatty tools.
**Abandoned:** exposing `step`, `checkpoint`-centric workflows as the primary loop
(checkpoint/restore/rollback remain available but secondary), and exposing raw subgoal
objects (state is fetched on demand via `proof_state`).

### 2.5 `diagnostic` as a separate read-only tool

**Chosen:** a dedicated tool for `thm`/`term`/`find_theorems`/`print_*` that returns output
the execution path would discard, running transiently under the server-side guard (1.10).
**Alternative:** let agents put queries inside `verify_chunk` chunks.

**Why:** queries inside chunks pollute the document (and their output is dropped by the
status report), so agents either lost information or corrupted their scripts. Separating
"look" from "touch" gives the agent a safe reflex — and the guard means "look" can never
execute code. The tool description enumerates concrete examples because models use tools
they can pattern-match.

### 2.6 `verify_batch`: bounded inter-session parallelism for a sequential agent

**Chosen:** one tool fans out N independent chunks concurrently, each in its own throwaway
leased session, bounded by a semaphore (`ISABELLE_MCP_MAX_PARALLEL`), returning per-item
summaries.
**Alternatives:** teach agents to hold multiple sessions (rejected in 2.2); or nothing.

**Why:** an MCP agent is a sequential loop, but the server pool is parallel — this tool is
the bridge, letting one round test several lemma variants at once without the agent managing
sessions. The bound respects the memory admission gate; without it, one enthusiastic call
could flood the pool.

### 2.7 Transport: stdio and streamable-HTTP from the same process

**Chosen:** both, switched by env (`ISABELLE_MCP_TRANSPORT`); stdio for local single-agent
use (Claude Desktop/Code, the comparison harness spawns it per attempt), HTTP for remote or
multi-agent setups.
**Why:** stdio is zero-config and process-per-connection (isolation for free); HTTP needs
the per-connection keying of 2.3 to keep agents isolated — which is exactly why that keying
exists. Fresh-process-per-attempt (harness style) also gives clean-slate guarantees that a
long-lived server cannot.

### 2.8 The tool docstrings are the system prompt

**Chosen:** the semantics agents must not get wrong — `success=True ≠ proved`, the
proved-only-when triple, "never sorry/oops to pass", auto-rollback behavior, restart
etiquette — are written into the tool descriptions themselves (and repeated in outputs at the
moment they matter). The bundled `prove_theorem` MCP prompt is minimal and optional.
**Alternative:** rely on each client's system prompt to explain the tools.

**Why:** tool schemas are the only channel guaranteed to reach *every* MCP client unchanged;
harness prompts vary per experiment (four variants exist), but the invariants must not.
The comparison runs validated this: the failure modes that survived all prompt variants were
exactly the ones later fixed in tools/output text, not in prompts. *Con accepted:* longer
schemas cost tokens on every round — mitigated by keeping per-call outputs terse (2.4).
*Mechanics (bitten twice, 2026-09-30 and 2026-10-17):* only a string LITERAL as the first
statement is a docstring — `"""text""" + CONST` is an expression and FastMCP ships the tool with
an empty description; append notes inside the literal (or set `__doc__` in a decorator, as
`synced_tool` does). `tests/mcp/common/test_tools.py` guards this in-container.

### 2.9 The LSP-like file-sync MCP: a second server for file-editing agents (2026-08 →)

**Chosen:** a second MCP server, `mcp_servers/lsp/`, for harnesses whose agent edits a `.thy`
FILE (isabelle-humanize style) rather than emitting chunks: `isabelle_open(path)` binds the
file to a leased session (one `FileBinding` per canonical path), `isabelle_sync` pushes the
file's current text through `PUT /document` (incremental spliff-diffed replace since Phase
B1 — a tip edit re-processes only the changed tail; NOTE the diff→edit conversion silently
corrupted the node whenever an insert sat next to a deletion until 2026-09-30, ISSUES_ARCHIVE.md
Bug 18 — spliff's ops are simultaneous base-coordinate ops, PIDE edits are sequential, and
the shared `Edit_Utils.diff_edits` now does that mapping in one place), and the read-only tools are
position-explicit: `isabelle_goal` / `isabelle_command_at_line` (snapshot-based), `hover_info`
/ `definition` (Rendering), `isabelle_sledgehammer` (overlay, 1.14), `diagnostic_messages` /
`last_report` (the stored per-command report), plus facts, source, checkpoints, `run_code`
(gated, 1.10), heap build/status (1.13). `isabelle_multi_attempt` tries N candidate
proofs concurrently in a bounded scratch pool of extra sessions (`SCRATCH_POOL_SIZE`). Env
prefix `ISABELLE_MCP_LSP_` so both MCPs run side by side (the pre-merge `mcp_lsp_server` /
`mcp_stepwise_server` launch shims were retired on 2026-10-05).
**Alternative:** grow the chunk-centric server (2.4) with file tools.

**Why:** the two agent shapes want opposite contracts — chunk agents want transactional
`verify_chunk` (failed text rolls back), file agents want the broken state KEPT so they can
inspect and fix it (the dual, `step_chunk_report`) — and one tool surface serving both
confused models. Splitting keeps each docstring set honest (2.8). Both share the HTTP client
and the pool/lease design (2.2, 2.3); prover logic stays in the server (2.1).
**Audit gaps, all four closed 2026-09-30 (ISSUES_ARCHIVE.md Bugs 17, 19, 20, 21).**
**(Bug 21, MCP-4):** file bindings acquire with `reuse_dirty=False`, the same clean-only rule
as 2.2 — a released binding's session holds the previous file's document and cost a full
reset on reuse anyway. **(Bug 17, MCP-1):** scratch slots are now taken and
returned through one `scratch_session` bracket (released, or dropped on 404 / cancellation,
always in `finally`), the wait for a slot is bounded, and a dropped session that the server
still reports busy is closed by a deferred retry — one client disconnect can no longer wedge
`multi_attempt` for a whole run. **(Bug 19, MCP-2):** a binding is only
created for a path that exists, so a typo no longer leases a session. **(Bug 20, MCP-3):** binding creation is single-flight
per path, so concurrent first calls share one session.

---


### 2.10 Memory protocol: the server reports facts, the MCP words the advice (2026-10-17)

*The mechanisms as they are now, each with its rule and reason, are stated in `docs/MEMORY.md`
§14 (the one source for memory designs); this section keeps the choice's history.*

**Chosen:** the server never words advice and never evicts a leased session (owner decisions
D3/D4): it publishes structured facts (503 `error` keys, `X-Memory-State`, `/api/v1/memory`,
`error_kind`). Each MCP server keeps a **registration list** of the sessions it holds (kind, what
for, idle time, server expiry, attributed memory; session id and lease stay private, the agent
sees a display-only `ref` that no tool accepts), wraps every tool with a guard that turns an HTTP
error into `{"error": "memory_pressure", "your_sessions", "others", "advice"}` and attaches a
`memory_reminder` while the tier is warning/critical, and offers `list_my_sessions` /
`memory_status` / `release_idle` tools. Advice rules, in order: release what you hold but do not
use (scratch always, bindings/batch items idle for `ADVICE_IDLE_S`; never the stepwise theory —
idle there means the model was thinking), retry after `retry_after_s` when the server can reclaim
others' idle sessions, and — on repeated failure, running builds, other task groups holding the
memory, or external pressure — stop and tell the user: the agent cannot free that memory.
Advice is computed from the registry at the moment of the refusal: when sibling creates of one
fan-out are still in flight, the first refused item may see nothing releasable yet and get the
retry line instead of rule 1 — correct at that instant, and the next refusal names the scratch.
**Alternative:** advice text in the server's 503 (one source of truth for every client).
**Why:** the server is hidden from the agent; only the MCP knows its own tool names and what the
agent is doing with each session. The LSP server also frees its own warm scratch sessions first
(by tier) before asking the agent for anything. Verified live (batch 4, lock-protected run 12 on a
second server instance with a test threshold): three concurrent candidates reserve their estimates
at the admission decision, so one is refused with rule-1 advice; `isabelle_release_idle` closes the
warm scratch sessions and the retried single candidate is admitted — the agent's loop closes.
That the release is *necessary* is shown by the unit test on budget-driven relief, not by the live
run (the live threshold is a lever); the gateway JVMs' own memory is in the cgroup figure but
attributed to no session (open item).

### 2.11 A dead prover: one record, one judge (2026-11-26)

*The rules as they are now, with their reasons, are stated in `docs/MEMORY.md` §8 (the one source
for memory designs); this section keeps the choice's history.*

**The problem:** the answer for a dead prover was built in 19 places (5 detectors, 4 line windows,
5 answer shapes) and grew from 122 to 710 lines in 40 days; each fix round fixed the builders its
brief named and left the others (the round's research: `claude-work/2026-11-26-plan-prover-death-answer/`).
**Chosen (owner, 2026-11-26, "a", the compromise):** detection stays where it worked, right around
each backend call (the memory hooks), and only the part that looped is replaced: one record of the
dead prover, read once and kept on the session, and one pure judge that every path calls; the 13
routes with no check get the hooks' death check (decision 5: "all 13"); rare or platform-hidden
cases are known limits, and a stopping rule bounds the reviews. **Alternatives:** a check point
around the whole operation with per-prover ids and marks (versions 1 and 2: moving the detection
point caused three Highs, and version 2 needed new machinery only to repair the move); a patch per
path; the two Highs alone. **Why:** the supervisors and prover servers surveyed decide once, from
one record per worker, and every call answers from it; where a second path rebuilds the answer,
the answers differ.

**The decisions inside it (owner, 2026-11-26):**
- *Decision 1, "Take the common procedure":* a kill by signal 9 is a memory death only when the
  cgroup's OOM-kill count rose since the prover was last seen alive; otherwise a death with
  `killed_by: signal_9`, `memory_cause: unknown` and words that say the sender is unknown. It
  replaces decision 2b's "a prover killed by signal 9 is a memory error". *Alternative:* decision
  2b as built (a bare 137 is memory, scope unknown). *Why:* Kubernetes, Docker and systemd never
  set a memory cause from exit code 137 alone; the count is the one kernel record the server can
  read.
- *Decision 2:* Poly/ML's memory exit over the dead prover's life ("Lets try over the prover's
  life, but if it continues to produce holes, then we have to switch back to safer approach"),
  with a switch-back rule to "only since the call began" (`prover_judge.DEAD_PROVER_WINDOW`).
- *Decision 3, "scope gateway":* a fill job ended by a gateway that ran out of memory says
  `stopped_by: memory_error`, `memory_scope: gateway` (replacing the fix round's builder choice
  `session_lost`).
- *Decision 4, "fields":* a timed-out fill load's memory facts as fields (`final_check`, the fill
  POST's answer, `split_end`), an unreadable record as `memory_record: "unreadable"`.
- *Decision 5, "all 13":* the death check on state, subgoals, the facts, diagnostic, command at
  line, goals, hover, definition, `sledgehammer_at`, checkpoint save, restore and rollback.

**The fixes round's decisions (owner, 2026-11-26; `claude-work/2026-11-26-plan-prover-death-fixes/`):**
- *The compromise set:* "This is too rare, if it turn out to be not rare we can still fix it
  later. So teh comprimise is good to go". Each fix removes a second decision path or stays in the
  one judge; the Scala fix of the 609 s wait (Isabelle's `progress.stopped`) and the resets outside
  the memory hooks are known limits (`docs/MEMORY.md` §8). *Alternative:* the full set now (the
  forecast: a new loop on the reset path is likely). *Why:* the stopping rule.
- *Q1, "keep stricter life window":* Poly/ML's exit line counts over the prover's life only when
  the prover then exits with Poly/ML's own code 1, or with an end Isabelle could not read; the
  forged message (permissive ML, then a kill) is the life window's first hole, and the
  switch-back stays as the owner left it. *Alternative:* switch back to "since the call began".
  *Why:* code 1 is how Poly/ML and Isabelle record a memory exit; the switch-back would bring back
  a kept run's memory death told as "Return code: 1".
- *D3, "a":* a reset whose new prover did not start is `prover_died`, "the reset's new prover did
  not start", with `memory_cause: "unknown"`; the field's meaning widens to "the server cannot
  tell whether memory caused the end", and a rise of the OOM-kill count during the call is said
  as a fact, never as a memory error. *Alternative:* `memory_cause: null`. *Why:* null reads as
  "not memory", which the server cannot know (Isabelle records 127 there, not the exit).
- *D4, "a":* the LSP fill tool's timed-out load is worded only: the load timed out after the
  tool's fixed budget (`ISABELLE_MCP_LSP_LOAD_TIMEOUT`), which the tool cannot raise, and the agent
  can shorten or split the file or ask the operator. *Alternative:* a `load_timeout` parameter on
  the tool (a feature). *Why:* no new tool surface in a closed fix round.

## 3. How the server works (report v2, Appendix E; moved here 2026-10-27)

The technical report keeps the client's view (its Section 4) and points here for the mechanism.

**Tiers.** A Scala backend, packaged as an Isabelle component, creates headless sessions through
`Headless.Session`, the API behind `isabelle server`, hosted in its own process; one backend object per
session owns a draft theory node and the edit and rollback bookkeeping. All backends live in one gateway
JVM, reached from Python over a bridge whose calls are serialised per session, since neither the bridge
nor the backend is thread-safe. A FastAPI server owns the pool and the HTTP API, keeps its event loop free
of prover waits by running backend calls on worker threads, and exposes metrics and probes. The Python
client and the two MCP servers sit above it. A session starts and stops through Isabelle's own server
commands (`Server_Commands.Session_Start.command`, `Session_Stop.command`), called directly: no `isabelle
server` runs, and no reflection on its private `Server.Context` remains (round 5, sheet 2.4).

**The owned document.** Each session's document is a string the backend appends to. Every insert is
recorded in a parent-linked chain of status snapshots, so rollback removes the last insert, a checkpoint
is a snapshot, and restore replays the difference. The theory header is parsed from the accumulated text
and overwritten by a wrapper import so that the session's imports supply the visible context.
Whole-document replacement, used by the file MCP server, is diffed into sequential edits. Because PIDE
spans for a string node carry no file positions, diagnostics are located by the owning command's range.

**Verification.** The one-command call inserts a command, waits under a budget for its status, and
removes it on expiry. The chunk call inserts the block as one edit, waits for every command to settle or
the budget to expire, classifies each command, and removes the block if any command failed or the budget
expired. The whole-file check writes the theory to a temporary directory, runs Isabelle's `process_theories`
on it (a private `Draft` session, 1.20) with a content-addressed cache, and returns the result.

**State queries.** Goals, in-proof status, local and global facts, rendered state and Sledgehammer are
query operations registered in Isabelle/ML and invoked from Scala as temporary overlays on the document's
last command (Wenzel 2014, PIDE); the backend polls the command's results for a finished marker under a
budget and then removes the overlay. Only the diagnostic endpoint inserts a transient command. PIDE MCP is
a headless PIDE front-end in the same sense (Wenzel 2019); the two differ in what the document is, not in
how PIDE is driven.

**Pool, leases, admission.** Sessions are keyed by sorted imports, base heap and heap fingerprint. A lease
is a token presented on every call; expired and abandoned leases are reaped on a timer, as are idle
sessions. Admission reads the server's own cgroup memory accounting, since the JVM cannot see the prover
processes' memory; a create is admitted on a fresh reading alone, with no size estimated, and before
refusing it closes idle unleased sessions the largest first, one at a time, with a fresh reading after
each (`docs/MEMORY.md`); a refusal carries the facts (used, limit, available, what is leased) so the client can
decide what to do. A prover death is detected on the next call, reported as such, and the session
discarded; a gateway crash restarts the gateway. Project heaps are built with Isabelle's `Build.build`
(1.20); at every session start on one, Isabelle's own `build -n` says whether it is still current, and
one that is not returns a stale-heap error (1.21).

**Where to look.** Session start in `server/repl/src/main/scala/repl/prover/session_manager.scala`; document
edits in `repl_session.scala` and `edit_utils.scala`; overlay queries in `document_utils.scala` and
`src/ml/` (1.17); the per-command report in `document_utils.scala`; the HTTP layer in `server/app`; the
pool in `server/app/sessions`; the memory monitor in `server/app/memory`; the guards in
`server/app/strict` and `server/app/core/validate.py`; the MCP servers in
`mcp_servers/stepwise` and `mcp_servers/lsp`; the experiments in the evaluation repository's
`evaluation/memory_scaling` and `evaluation/training_metrics`.

## 4. The rules in force (moved here from CLAUDE.md, 2026-11-29)

§§1–3 tell how each choice was made; this part states the rules that hold today, as CLAUDE.md held
them until the docs diet of 2026-11-29 (CLAUDE.md now keeps one short statement of each and points
here). The memory rules have their one source in [MEMORY.md](MEMORY.md); the code's layout is in
[ARCHITECTURE.md](ARCHITECTURE.md). Finding IDs refer to [ISSUES.md](ISSUES.md) and its
[archive](ISSUES_ARCHIVE.md).

### 4.1 Session management and pooling

The session manager keeps the pool in an OrderedDict (recency order, O(1) moves). Which idle
sessions are closed for memory or for the pool size is the relief's choice, not the recency order:
the largest RSS first (the heap where no RSS can be read), one at a time with a fresh reading after
each (`memory/memory_plan.py`; `docs/MEMORY.md`).

The server maintains a pool of warm Isabelle sessions. Idle sessions (older than
IDLE_TIMEOUT_SECONDS) are automatically cleaned up by a background task. When the pool is exhausted,
new sessions are created on-demand up to POOL_SIZE; past it a create closes idle unleased sessions
as its plan says (largest RSS first), else answers 503 `pool_full`.

### 4.2 Leases and one operation per session

A session has at most one lease (an `X-Lease-Id` that one client holds; a second acquire is refused
while it is held, round 3 review IR-58). Releasing a lease keeps the session for reuse instead of
destroying it. Any call under a lease marks the session used and moves its activity time, which the
reaper reads (`deps.LeasedSession`; owner D5, seventh round), and `acquire` with `reuse_dirty:
false` never hands out a used session, reads included (SRV-41, audit F13: `enter_theory` and
`verify_chunk` used to leave a session looking clean). A used session that goes to a new lease
starts clean (owner, 2026-11-20, A3 (a); `smallstep/clean_start.py`): its history, last report,
checkpoints and fill job are cleared at acquire, and its document is reset (a new prover) before the
new holder's first operation, unless that operation is a whole-document load, which resets anyway;
`reuse_dirty` chooses only whether a used session may be reused. A fill job ends with its lease
(release forgets it), and a 404 `session_gone` carries an ended session's `fill_job` only for the
lease that held it (J11, J11b). A request's operations check its lease again once they hold the
session's lock (`session_ops.check_request`, round 2 A1, re-audit ISO-2): the previous holder's late
request runs nothing on the next holder's session and gets the answer of a wrong lease. The lease
dependencies are async (`deps.leased_in_request`, `editing_in_request`): FastAPI runs a sync
dependency in a copy of the request's context, which the handler never sees, so the request's claim
(its lease, and whether it changes the document) is recorded there.

One operation per session at a time (SRV-26, 2026-11-15): every session route, every fill-job step
and the sweep go through `smallstep/session_ops.py` (`run_op` / `start_op`), an `asyncio.Lock` per
session held until the operation's thread ends; the session is `in_use` meanwhile, reads included. A
request waits at most its own wait budget, then gets 409 `error: "session_busy"` with `Retry-After`
(nothing ran; retry). Two more 409s say why nothing ran: `sledgehammer_slots_busy` (every
server-wide sledgehammer slot stayed in use for the request's wait, which the lock wait and the slot
wait share; IR-55) and `snapshot_outdated` (the document was still being updated, so nothing was
read; `Retry-After: 1`; IR-52). While a fill job runs on a session (or its POST loads the text), a
call that changes the document (step, `verify_chunk`, `PUT …/document`, `enter_theory`, checkpoint
restore, rollback, diagnostic) answers 409 `fill_in_flight` (nothing ran; `deps.EditingSession`,
results round B6; checked again once the operation holds the session's lock, so a fill POST that
arrives between the check and the lock is seen, round 2 A2, re-audit ISO-1): the job's steps use the
command indices of the document it loaded. `start_op`/`run_op` take a `check` that runs under the
lock too (a fill job's probe and reload refuse to start past `max_total_s`). A route that calls
`asyncio.to_thread` on a session directly fails `tests/smallstep/test_session_ops.py`.

### 4.3 The caller contract (owner, 2026-11-17)

Every call that fails or does nothing tells the caller why, what it left and whether a retry helps.
Every non-2xx body is `{error, detail, state, retry}` (+ `retry_after_s` and `Retry-After` when the
retry waits): `state` is unchanged | rolled_back | kept | reset | discarded | unknown, `retry` is
safe | after_seconds | larger_timeout | change_input | new_session | check_state | never | unknown.
`unknown` (owner, 2026-11-20, round 2 decision 3: "it is up to the caller whether to retry, so no
automatic retry should be allowed") says the server cannot tell whether a retry helps: the memory
answers (`memory_pressure`, `pool_full`, `bigstep_time_cut`, `heap_busy`, `bigstep_busy` for its
memory check, round 2 fixes B5) carry it with their facts and no wait, as does 503 `build_killed` (a
build killed by signal 9 whose sender the server cannot tell), and nothing in the server, the
client, the MCP servers or the evaluation harnesses repeats a refused or failed call by itself (a
session create decides on one memory reading; `ISABELLE_MEMORY_ADMISSION_RETRIES` is gone).
Fill-step parking stays: a parked step never ran. Every error class in `server/app/errors.py` (and
`heaps/heap_errors.py`) states the four in its own body, every answer is built by
`api/v1/answers.py`, and `tests/repo/test_caller_contract.py` fails a hand-built `HTTPException` or
4xx/5xx `JSONResponse`. Step, chunk, document and big-step answers carry `state`, `retry` and `note`
(`api/v1/outcomes.py`; Scala `Repl_Result.in_node/inserted/timed_out`); sledgehammer answers
`outcome: not_run` with `error` when there is no goal. A session the server ended answers 404
`session_gone` with when and why (and a fill job's last state); a backend error is 502
`backend_error` with Isabelle's own line; the memory 503's tier is `memory_state`. A rollback never
removes a document load (409), a rejected theory header inserts nothing (rolled back in both modes),
`enter_theory` with imports never inserts a second header (the same header again is a no-op; a
theory that holds other text is 409 `theory_already_begun`, SRV-42), a `report: false` load that
timed out or inserted nothing answers `reset` (SRV-40), checkpoint ids are never reused. Cancelling
a fill job (`DELETE …/fill_sorries`, release, either close) returns once its last step has left the
session, and release and both closes report the job as `fill_job` (SRV-39). The MCP servers pass the
fields through with advice (`mcp_servers/common/memory_advice.contract_answer`): `retry: unknown`
gets no time, the advice gives the facts and leaves the choice to the caller; in the MCP's memory
answer `state` is what the call left and `memory_state` the tier; neither MCP server repeats a
caller's call (a lost scratch or file session answers `session_gone` and the next call takes a fresh
one; an answer whose `state` is `discarded`, a 200 as well as an error, drops the session at once in
both MCP servers (only the session it was about: a late answer never drops a theory entered after
it, MCP5-1), and a fill status or cancel that answers 404 `session_gone` drops the file's binding,
MCP4-1; a read during which the fill job ended answers `fill_ended_during_call`) (owner, round 2
decision 3); they pass a memory answer's `memory_scope`, `heap_mb`, `rss_mb` and `probe_age_s`
through and word the advice by scope (`prover_cap`: change or split the text, no release advice;
`container`: it may work once memory frees, read the memory tool first); `check` names the MCP's own
memory tool, and their memory status tools show `admission` as facts
(`mcp_servers/common/memory_facts.py`; round 2 fixes B1–B3, MCP side); an LSP load that a memory
error reset makes the next sync load the file again (A8); the client raises
`client._base.ServerError` with them. Audit and evidence:
`claude-work/2026-11-17-plan-caller-reporting-and-features/`,
`claude-work/2026-11-17-impl-caller-reporting/`.

### 4.4 Small-step and big-step verification

- **Small-step** (execute_command): Interactive, maintains session state, allows checkpoints and
  rollback. Used for step-by-step proof development. The request `timeout` is a JVM wall budget: a
  command still running when it expires is ROLLED BACK and reported as `success=false` with a
  timeout error (retry with a larger timeout) — it never keeps running in the background (ISSUES_ARCHIVE.md
  Bug 15). The one exception, a timed-out incremental `PUT …/document`, keeps its command, shows it
  as `background_since` and is bounded by `ISABELLE_KEEP_MAX_S` (SRV-23). A `PUT …/document`
  restarts the prover only when it must: a fresh session's first load starts no second prover, and
  an incremental load (`report: true`, the same theory) falls back to the reset path only for a
  header change, i.e. a first change before the end of `begin` (the texts are diffed after their
  common prefix, `Edit_Utils.text_diff_edits`) or an edit at its end that leaves no whitespace after
  `begin` (`Repl_Session.replace_document`). Ported from Zhicheng Hui's fork, PR #3 (round 6). Every
  step, chunk and document reports `used_sorry` (a `sorry` in the text, or a fact it added that
  rests on one, also an earlier one; both modes) and `oracles` (U16, SRV-33). The strict mode below
  is best effort, with known holes (SRV-36: a step read after a document that ends inside an open
  literal; SRV-37: a theory imported by path), so it is not a guard against an adversarial agent; it
  is frozen (owner, 2026-11-19). In the strict mode a cheat word (`quick_and_dirty`, `skip_proof`,
  `smt_oracle`, `eval`, `normalization`, `inductify`) or an unnamed top-level goal (keyword kind
  `thy_goal_stmt`, names read with Isabelle's own statement grammar, so `lemma "":` is unnamed) is
  refused with 422 `strict_refused`: before the step runs, on its text, and again after it, on the
  step's own commands as PIDE parsed them (round 3 review IR-18, IR-19); `sorry` stays a flagged
  placeholder (owner O9); a fact resting on any other oracle, or on a proof that failed, fails the
  step; and every failed step is rolled back in the same call (owner O15 (a)), with Isabelle's own
  error. A step or chunk must start at a token boundary as PIDE reads the node: one whose text
  continues a comment, string or cartouche the earlier text left open fails with a plain error, in
  both modes (strict rolls it back; permissive keeps it as Isabelle reads it; IR-40, owner O21).
  Responses also carry `failed_proofs`, the facts the text added that rest on a proof that failed,
  with Isabelle's error (IR-44). A strict document keeps Isabelle's errors, also with `report:
  false` (IR-41), and is reset on a door finding, an oracle, a check that could not run or a load
  that timed out (owner Q1); the fill input is refused (IR-47), and a fill job whose split-pass
  reload is refused or times out (also reset) ends `status: "error"`, its `error` saying why and
  that the document was reset, its rows and `patched_text` kept with the splits reverted (IR-61,
  owner 2026-11-17). A failed proof is a row of the walk, never `probe_failed`. Cost: two overlay
  queries per step; the fact names stay in the prover (IR-37).
- **Big-step** (verify_bigstep_text): Batch verification via Isabelle's build, no session reuse,
  good for whole-theory checking and parallelization. It runs Isabelle's `process_theories` through
  the component's fixed-argument tool `ips_process_theories -l <field> -D <dir> <theory>` (round 7b,
  sheet 3.1 (b)): Isabelle builds the theory as its private `Draft` session on the field's image, in
  a folder it creates and deletes with the session's build database, and the tool exits with the
  build's return code; no ROOT is written and no build database stays (a build IPS kills at its
  deadline leaves that folder in Isabelle's temporary directory). In the strict mode
  (`ISABELLE_ALLOW_ML_COMMANDS=false`) the build also runs a server-written check theory, a second
  theory of the `Draft` session that imports `Draft.<theory>` (`strict/strict_check.py`, ML in
  `server/repl/src/ml/IPS_Strict.ML`; S3f, SRV-25): it refuses `sorry`/`\<proof>`, the tokens
  `quick_and_dirty`, `skip_proof`, `smt_oracle`, `eval`, `normalization`, `inductify` (Isabelle's
  own lexer, every spelling), unnamed top-level goals, and any fact resting on any oracle
  (quickcheck's generator equations excepted), and the error says which. `field` and `theory_name`
  are validated (SRV-27), and in both modes a `theory_name` Isabelle declares global (`Main`,
  `Complex_Main`, `Pure`, …) is refused with 422 `theory_name_refused`: the build would check the
  library's theory, not the text (IR-20). In the permissive mode big-step is a plain build with
  Isabelle's own verdict. Big-step runs no walk, so its answers carry `used_sorry`, `oracles` and
  `failed_proofs` as `null` (B4). A build killed by signal 9 is no verdict on the text, judged by
  the sessions' kill rule (`docs/MEMORY.md` §7; the big-step kill rule (a), round 7a): the kill is
  the build tool's own exit code, 137 or −9 (Isabelle's build tool exits with the largest return
  code of its sessions; no build log database is read, sheet 2.6 (a)), and the container's OOM-kill
  count is read at the build's start and end. Killed while the count rose, it answers 503
  `memory_pressure` (`state: unchanged`, `retry: unknown`) (round 2 decision 1, replacing B2's 200
  `after_seconds`; that build's own error: nothing else stops); killed while it did not rise, or
  with no count to compare, 503 `build_killed` (`state: unchanged`, `retry: unknown`, `killed_by:
  signal_9`, `memory_cause: unknown`: the server cannot tell who sent the signal). This is told by
  process facts only, never the log's text (second fix round B1, MEM3-1). A build whose prover
  reached its own heap cap (Poly/ML prints "Run out of store", then "Failed to recover", and exits
  1) is a failed build: 200, `success: false`, `retry: change_input`, as a failed proof answers; the
  same text fails again at the same cap, and the MCP-comparison arbiter scores it unsolved (MEM4-3).
  The project's client waits for a big-step answer for the request's `timeout` plus
  `client.execution.BIGSTEP_ANSWER_GRACE_S` (60 s, at least the server's kill of a timed-out build),
  so the 200 `larger_timeout` and the 503 `bigstep_time_cut` reach the caller (round 2 fixes C1).
  Its `timeout` is bounded (`> 0`, at most `ISABELLE_REQUEST_TIMEOUT_CAP`, finite) and covers the
  whole request: the waits for a build slot and for the same text's earlier build count in it, and a
  request whose budget runs out while waiting answers 409 `bigstep_busy` (nothing was built, `retry:
  after_seconds`); the memory gate runs again once the build's slot is held, for heap builds too
  (B9). Both memory checks keep the request's deadline too (a check that cannot finish in time
  answers 409 `bigstep_busy` naming the memory check) and run on two threads of their own
  (`MemoryPolicy._admission_executor`), so a default thread pool full of session operations cannot
  hold a big-step or heap admission (isolation round 2 E1, BIG-2); the heap route's first check runs
  there too, bounded by `Heap.ADMISSION_WAIT_S` (30 s; past it 409 `heap_busy`, `retry: unknown`,
  nothing built; round 2 decision 4 (b)). A build that times out answers in one of two ways (owner
  Q2 = (c), isolation round 2 B3): when the waits before it started (a build slot, the same text's
  build, the memory admission, the first read of Isabelle's global-theory table) took at most
  max(`Timeouts.BIGSTEP_SETUP_ALLOWANCE_S` = 1 s, `BIGSTEP_SETUP_ALLOWANCE_FRACTION` = 5% of the
  timeout) (`build_verify.setup_allowance`; round 2 decision 2 (b)), the build had its full time and
  the answer is 200, `success: false`, `state: unchanged`, `retry: larger_timeout`; when they took
  more, the build did not have its full time and the answer is 503 `bigstep_time_cut` (`state:
  unchanged`, `retry: unknown`; `build_s`, `waited_s`, `timeout_s` in the body): nothing was
  verified, a server error, not a verdict. Its cache is keyed by the text, `theory_name`, the field,
  its dependencies and the mode, and capped (B3). The MCP-comparison arbiter records the server's
  `ml_mode` with every score (audit F7); it scores by the answer's `retry` (solved:
  `theory_verified`; unsolved: `change_input`, `larger_timeout`; no verdict: any other word,
  `unknown` included, or no answer at all), and it stops the run (exit 2) only on an answer that
  proves the setup wrong (no `retry`, as from a server older than the caller contract such as `main`
  at c723e06, a body that is not JSON, `retry: never`, a 422 on its own input,
  `theory_name_refused`; round 2 fixes D2), keeping the attempt unscored for `--resume` (the
  evaluation repository's `common/arbiter.py` `ArbiterStop`, `run_until_stopped`); no check says
  whether a permissive score rests on ML in the text (the gate that tried was removed, owner
  2026-11-19; a checker is designed and frozen, 2026-11-20). A timed-out build is killed with its
  Poly/ML process (each build carries a marker in its environment, SRV-38). IPS's kill at the
  request's deadline is the build's only time limit: Isabelle's build `timeout` option is not
  passed, since its timer starts only after the JVM and the session setup, so it cannot keep the
  request's deadline (sheet 2.6 (d)).

### 4.5 Sledgehammer

Sledgehammer is exposed end-to-end as a small-step automation primitive: the
`isabelle_pool_server_sledgehammer` Query_Operation in server/repl/src/ml/IPS_Sledgehammer.ML runs
Isabelle's sledgehammer as a PIDE overlay on a host command (Document_Utils.overlay_query),
Backend_Probes.sledgehammer hosts it on the document's last command (the LSP-like sledgehammer_at
hosts it on the command at a given line — same operation), and the FastAPI endpoint POST
/api/v1/sessions/{session_id}/sledgehammer (routes/automation.py, schemas
SledgehammerRequest/SledgehammerResponse) runs it on the current proof goal under a lease. Outside a
proof it returns no suggestions. No text edit is made, so nothing can leak into the proof script.
`success` (and `found` of `/sledgehammer_at`) is true only for a `Try this:` line; both carry
`outcome`/`method` from success_checker.classify_sledgehammer. The server-side **fill_sorries job**
(merged 2026-10-21 from impl-de-sorry) builds on the same mechanism: the
`isabelle_pool_server_sledgehammer_fill` Query_Operation (max_proofs, optional prover list, a
`subgoals=N` line) hosted on a command by chunk-report index
(Document_Utils.sledgehammer_at_command_json, the session's `FillQueries` in fill/fill_queries.py);
fill/fill_sorries.py runs it sequentially on every `sorry` of a submitted text, patches the proof,
reports an ETA, and is started/polled/cancelled via routes/fill.py; automation/sledgehammer_slots.py
is the one counter for interactive sledgehammers and fill steps (a fixed
`ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER`; no new solver while a fresh reading says critical — jobs
park, interactive calls are refused; with memory management off a wait for a slot is a queue, never
a park); memory/atp_attribution.py walks the gateway JVM's descendants (the solvers run in their own
sessions under `bash_process`) and attributes their RSS to the session whose step runs
(`sledgehammer_mb` / `_peak_mb` / `_shared_with` in `GET /api/v1/memory`). The LSP MCP exposes it as
`isabelle_fill_sorries` / `isabelle_fill_status` / `isabelle_fill_cancel`. Each interactive
suggestion is checked the same way (owner ii (a); 10 s in all; design A: Isabelle's oracles of the
suggestion's own closed theorem on its subgoal, no hypothesis read): `success` / `found` / `outcome:
proved` only for one whose theorem holds no `skip_proof`; the others are listed only in
`rests_on_sorry: [{method, lemmas, reason}]`, never in `suggestions`, `results` or `raw_output` (an
unchecked one too; owner Q3, second fix round A5; both MCP sledgehammer tools filter the same way,
`mcp_servers/common/proof_search.py`); their `Try this:` line, and the status line of a prover that
is that proof's method ("simp found a proof...", "simp: Duplicate proof"; Isabelle2026 runs try0's
methods as provers), are in none of `suggestions`, `results`, `raw_output` (fourth fix round R-1);
an `apply` or `prefer i apply` suggestion (sledgehammer prints one for a goal with two or more
subgoals) is checked on its subgoal like a `by` (owner, third fix round A2, SORRY4-2); a check that
could not run is said apart from one that rests on sorry, with `retry: unknown` (`change_input` when
every proof rests on sorry; never `safe`), and `/sledgehammer_at` carries `state` and `retry` then;
when all rest on sorry, `outcome: rests_on_sorry`, `error` names the lemmas, `retry: change_input`
(no `del:` there; FILL2-10). NOTE: the Query_Operation registrations are intentionally at the top
level of each ML file, after its structure (the structure only holds the functions); see commit
ca73379 for the original placement conflict.

### 4.6 The fill job and the sorry check (design A)

The client's `fill_sorries()`, `fill_status()` and `fill_cancel()` (`client/async_client.py`)
start, poll and stop it; the LSP MCP's tools wrap it (`mcp_servers/lsp/README.md`). The request's
fields `try0_s` (5), `nitpick_s` (10), `isar` (true), `split` (true) and `parallel` (1) select the
stages (`fill/fill_stages.py`); `timeout_s` is the per-sorry sledgehammer budget (default
`ISABELLE_FILL_TIMEOUT_S`, 30 s) and `max_total_s` the job's wall budget, parking included
(default `ISABELLE_FILL_MAX_TOTAL_S`, 600 s; the rest is skipped).

fill_sorries() starts the server-side job on every `sorry` of a text (202; per-sorry results, ETA,
`patched_text`), fill_status() polls it, fill_cancel() stops it.

Staged since 2026-11-10 (fill/fill_stages.py): try0 -> nitpick on failure (outcome `false`) ->
sledgehammer -> isar retry -> intro-split with a second pass on the leaves; `parallel` siblings;
options `try0_s`/`nitpick_s`/`isar`/`split`/`parallel`; rows carry `stage`, `goal`, `shape`,
`split`, `nitpick`, and a split row its `leaves` (each leaf's outcome, method, reason, nitpick);
`pass` says which pass runs, `current` stays an index into the targets; a cancel keeps the proof of
the step it waited for, and every untried row says why (results round B5). `max_total_s` covers the
parallel helpers (none is acquired after it, each load gets the time left), the probe and the
split-pass reload check it again once they hold the session, and work it cuts never reads as tried
and failed: an untried leaf, a split with untried leaves and a skipped isar retry say `max_total_s`
in their reason and carry `cut_by: max_total_s`, which the LSP advice reads (never the reason's
words) and answers with "call again" (round 2 C1–C3). A split row is closed whenever its pass ends
or is cut (`fill/fill_splits.py`, `close_split`): no leaf tried, back to the hammer's verdict; some,
kept with its proved leaves or reverted; a cancel or an error closes it too, a leaf's late result
closes it again, and `patched_text` never keeps a skeleton Isabelle did not check (round 2 C4).
`pass` says 2 from the split pass's reload on: the LSP MCP then refuses file reads, since the
session holds the job's text (round 2 D1).

**The sorry check is design A** (the replacement round; owner, 2026-11-24: "Adapte A";
`claude-work/2026-11-24-plan-sorry-check-rethink/PROPOSAL.md`): IPS reads Isabelle's own two records
and rebuilds no third.

**Per row** (and per interactive suggestion): a found proof is `proved` when Isabelle accepts it at
its place and its own closed theorem holds no `skip_proof` oracle (IPS_Sorry_Check.ML replays it on
a goal of its own, Isabelle's `subgoal` without its focus, unforked, and reads
`Thm_Deps.all_oracles`; no hypothesis is read); else `rests_on_sorry` with `rests_on` the sorried
theorems the walk names, or `error` "could not be read: …" when a fact it uses has a failed proof.
Another oracle than `skip_proof` (`eval`, `normalization`; permissive mode) is accepted, as Isabelle
accepts it: the row is `proved` and names it in `oracles` (owner D3, seventh round). Sledgehammer's
`using <facts> prefer i apply <method>` line runs its leading `using` and `prefer` at the host
(ROW8-1). A proof that uses another target of the same job reads `rests_on_sorry` (that target still
has `sorry` in the job's document; the split pass checks its leaves against the submitted text with
only the split skeletons in, owner D2, seventh round, and the LSP advises "this job proved X; call
again" when the final load proved it); no row waits on another ("a lemma should never be proven by
some lemma that contains sorry", owner 2026-11-21, held per row for a sorried theorem used and per
lemma by Isabelle's record).

**Per lemma**, after the final load of `patched_text`: `lemmas: [{name, line, verdict, cause,
rests_on, sorry_lines, oracles, error}]`, one per goal statement (Isabelle's goal-statement kind,
`thy_goal_stmt`), from Isabelle's record of every stored fact (`fact_records`, each fact placed only
by the report index of the command that bound it; `sorry_check/fill_lemmas.py`), the names each
statement binds as Isabelle's statement grammar reads them (IPS_Sorry_Check `goal_names`), and the
skip-proof commands left in each lemma's text (`sorry` and `\<proof>`; an Isabelle build rejects
them; owner decision 3, LEMMA8-2): `proved` (another oracle named in `oracles`, owner D3),
`rests_on_sorry`, or `cannot_be_read` with its `cause` (owner D4, seventh round): `failed_proof` (a
failed proof or command in it, Isabelle's error; `oops`), `unnamed` (an unnamed statement stores no
fact), `read_failed` (IPS could not read the record); the LSP words each cause; `lemmas: null` when
no final load ran or a proof landed after it (then `late_proof`, unless the check already had a
cause, which a late proof never replaces; the document flag reads false), `final_check.cause` says
why. A `sorry` that an `obtain`, `consider`, case premise or `subgoal` premise carries shows at the
lemma, not the row: Isabelle records it there.

**The final load** (`fill/fill_final.py`) runs when the job ends by itself, by a DELETE, or with
only a helper lost, once, and confirms the rows: `confirmed: true`; a row it rejects is dropped from
`patched_text` (`confirmed: false`, Isabelle's error in its reason) and the text loaded again;
`confirmed: null` when no final load ran; it never re-reads a row. The job's sledgehammer gets
`del:` for every fact resting on sorry.

Known limits (Isabelle's own blind spots): the one list `client/fill_limits.py`
(`FILL_CHECK_LIMITS`), from which the LSP's tool description is generated.

Every fill load and step reads its memory error the same way: the split reload as the final load
(`load_undone` with its `since`; the pass ends with the reason, and `split_end` gives it as fields);
a prover found dead in a step, the probe, the split reload, the final load or the fill POST is
judged by the memory hooks, as every route's is (`docs/MEMORY.md` §8); a living prover's memory
error is that step's or load's own, nothing else stops (the memory round, sub-decision ①). No final
load starts once the job's prover died of memory, or past `max_total_s` (`why_not`, read under the
session's lock before each load); a final load that runs out of memory reads Poly/ML's own line; the
ETA counts the check (A4).

Rows carry `confirmed`, the body `final_check: {status, loads, reason, cause,
document_holds_patched_text, note}`, `lemmas`, `stopped_by`, `memory_scope` (a job a memory error
stopped: `prover_cap`, `container`, or `gateway` after its gateway's memory end) and `split_end`
(null, or why the split pass ended early: `cause`, `reason`, a timed-out reload's `memory_state`,
`heap_mb`, `probe_age_s`, `memory_record`).

Two fields say why a job ended, as words defined once (`fill/fill_ends.py`; owner Q4, fourth fix
round C1): `stopped_by`, on the body and the 404 `fill_job` of a discard, a gateway restart or the
reap (for the lease that held it; the reaper re-judges a session under the pool's lock before it
cancels the job and again in its close, and skips a session another lease took meanwhile or its
judged lease used since the judgment, where every call under the lease is a use
(`deps.leased_session` moves the activity time; owner D5, seventh round): `sessions/reap.py`, fifth
fix round C1, FILLEND6-2, FILLEND6-5), null when the job ended by itself, else `memory_error`,
`cancel`, `release`, `close`, `reap` or `session_lost`; `final_check.cause`, null when the check
confirmed or was not needed, else `max_total_s`, `memory_error`, `release`, `close`, `reap`,
`session_lost`, `job_error`, `load_failed` or `second_check`. A caller reads these, never the
`error` or `reason` texts. A job being stopped says `stopping: true` with ETA 0, and a second
cancel, a release or a close waits for the same end (owner Q7, C2).

The LSP MCP reads `stopping` (the job is ending: poll, do not resubmit) and reads only fields, never
a phrase of `reason` or `error`: `stopped_by`, `final_check.cause`, per row and leaf `outcome`,
`rests_on`, `tried`, `cut_by` (an end word of `fill_ends`) and `confirmed`, and the lemma verdicts:
after `memory_error` in any of them no new job is advised (whether one helps is unknown), also on a
DELETE's 404 record, `max_total_s` names the budget; its fill advice lives in
`mcp_servers/lsp/fill_advice.py`.

### 4.7 Caching (optional)

Session caching can be enabled to reuse initialized sessions for the same import dependencies. By
default disabled to avoid stale state issues.

## Cross-cutting lesson

Nearly every choice above was refined by an incident rather than foresight: exit-through-queue
(Bug 1/8), crash recovery (Bug 6), cgroup accounting (Bug 5/6), clean-only reuse (the proof
leak), weak connection keys (the id-recycling hazard), fresh-build arbitration (attempt 10),
native-arch containers (the qemu discovery). The meta-choice that made those refinements
cheap: **small, typed, observable layers** — every layer (HTTP API, pool, backend thread,
gateway, ML) can be probed and swapped without rewriting its neighbors, and every incident
above was diagnosed from logs/metrics those layers already emitted.
