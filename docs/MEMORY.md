# Memory management

The server runs one Poly/ML prover for each session, inside one container (or host) with a memory
limit. A prover holds about 0.5–10 GB, so a few sessions too many can exhaust the container. The
server measures its real memory, admits new work only when a fresh reading allows it, and closes
idle sessions one at a time when memory runs short. It never repeats a refused call on its own:
every refusal says why, what state it left, and `retry: unknown`; the caller decides.

This is design (B) of the memory round (owner, 2026-11-25: "Keep the 12 core design recorded"): a
small core of mechanisms, the common design of pools of heavy worker processes, on the platform's
own per-prover cap. The research behind it is in the round's records (the memory simplification
study, 2026-11-25); this page states each mechanism, its rule and its reason.

| Mechanism | Rule, in short |
|---|---|
| Measurement | the cgroup's reading minus reclaimable file cache, else the host's; critical when the admission rule refuses |
| Per-prover readings | heap and GC figures from Isabelle's statistics stream; the pid asked once at the prover's start; RSS from `/proc` by that pid |
| The Poly/ML cap | `--maxheap` per prover (`ISABELLE_ML_MAXHEAP_MB`), set by Isabelle's own settings |
| Admission | a create or a build starts only on a fresh reading that admits it; no size estimated; creates one at a time; the pool by count |
| Relief | one procedure for a create that is refused and for the sweep at critical: idle unleased sessions closed one at a time, largest first, a reading after each |
| Solvers | a fixed Sledgehammer slot count; no new solver while critical |
| A memory error | decided by the prover's own records only (Poly/ML's out-of-store line, a kill by signal 9); the failing call undone; 503 `memory_pressure` to that call only |
| Dead prover | its session discarded, told with Isabelle's record of how the prover ended |
| A timed-out answer | keeps "timed out", adds the tier when the call ended and the prover's latest heap |
| Kernel ranking | `oom_score_adj` on the server's children (Linux, optional) |
| Gateway out of memory | the gateway JVM replaced |
| Kept-run bound | a run kept by an incremental load is reset after `ISABELLE_KEEP_MAX_S` |
| Facts | `GET /api/v1/memory`, the `X-Memory-State` header, `GET /`, `/metrics` |
| The MCP servers | pass the facts through, word the advice, free their own idle sessions first (§14) |

`ISABELLE_ENABLE_MEMORY_MANAGEMENT=false` turns off admission's memory rule (the pool size still
applies), the relief and the solvers' critical rule (a wait for a slot is then a queue only); the
measurement, the facts and the kernel ranking stay.

## 1. Measurement

**One reading** (`MemoryMonitor.read`, `server/app/memory/memory_monitor.py`):
- **used:** the cgroup's `memory.current` (v2; v1 `memory.usage_in_bytes`) minus the reclaimable
  file cache (`inactive_file`). Without a cgroup: the host's `MemTotal − MemAvailable`. With
  nothing readable: 0 (source `fallback`; the admission rule is then inert, and the start logs a
  warning).
- **limit:** `memory.max`, else the host's `MemTotal`, else `ISABELLE_MEMORY_FALLBACK_SYSTEM_MB`.
- With a cgroup, also the host's available memory and whether other processes on the host press on
  it (`external_pressure`).

**The rule** (`can_admit`): the used memory is under `ISABELLE_MEMORY_PRESSURE_THRESHOLD` (85 %) of
the limit **and** more than `ISABELLE_MEMORY_MIN_AVAILABLE_MB` (512 MB) is free; with a cgroup, the
host's available memory must also stay above that floor. Nothing is added for the work being
admitted.

**The tier**, shown in every answer's `X-Memory-State`: `critical` when the rule refuses (so a
create or a build is admitted exactly when the tier is not critical); `warning` at or above
`ISABELLE_MEMORY_WARNING_THRESHOLD` (70 %); else `ok`; `unknown` before the first reading.
`critical` drives the server's mechanisms (admission, the relief, the solvers' rule). `warning`
drives three things: the sweep's shorter interval (§11), the MCP servers' memory reminders, and the
LSP MCP's closing of its own warm scratch sessions idle for `ISABELLE_MCP_LSP_ADVICE_IDLE_S` (at
critical, every idle one; §14).

A create, a build's admission, each sweep, the solvers' slot check, `GET /`, `/metrics` and the
memory facts take a fresh reading; the `X-Memory-State` header reads the last one.

*Why the cgroup, minus `inactive_file`:* the container's limit is what the kernel enforces, and
reclaimable file cache would otherwise read as used (the kubelet measures the same way, §12).
*Why a threshold and a floor:* the threshold keeps room for what a running prover still grows; the
floor keeps the host itself from swapping or killing.

## 2. Per-prover readings

**Rule** (owner, 2026-11-25, sub-decision ④: "a"; the ZhichengHui fork's `Heap_Watch`, fork
`92c15b0`, ported to `server/repl/src/main/scala/repl/memory/heap_watch.scala`):
- **Heap and GC figures** come from Isabelle's own statistics stream. Every PIDE session starts a
  monitor process (Isabelle's `ML_Statistics` handler) that reads the prover's statistics every
  0.5 s and posts them on `Session.runtime_statistics`; `Heap_Watch` keeps the latest post of each
  session. `heap_mb` is `size_heap`, the dynamic heap Poly/ML has reserved.
- **The pid** is asked once, when the prover has started and loaded IPS's wrapper theory: an IPS
  protocol handler sends the protocol command `REPL.ML` defines and keeps the pid the prover runs
  as (the pattern of Isabelle's own `print_operations` handler). A reset starts a new prover,
  which is asked again. Where `/proc` is absent the pid is unknown.
- **RSS** (the prover's `poly` process and its children) is read from `/proc` by that pid: at the
  create, in each sweep, and fresh before a relief.

The server reads both in the JVM, off the session's worker and bounded by
`ISABELLE_REPL_MEM_TIMEOUT` (5 s): at a create, after each backend call, in each sweep and in a
memory 503. Solver processes (ATPs) are sampled every `ISABELLE_FILL_SAMPLE_S` (2 s) while a
Sledgehammer runs and shown per session; admission does not use them.

*Why:* the stream needs no prover worker and no begun theory, so every session has a heap reading
from its start and while its commands run (the earlier overlay probe needed both, and left sessions
without a theory of unknown size). The stream carries no pid, and Isabelle sends the pid only to
its own handler, so IPS asks it once (reuse before rebuild: Isabelle's stream, the fork's reader).

## 3. The Poly/ML cap

**Rule.** Every prover and every build runs with Poly/ML's own heap cap, `--maxheap
ISABELLE_ML_MAXHEAP_MB` (9216 MB), which `server/repl/Admin/ensure_settings.sh` writes once into the
Isabelle user settings (`ML_OPTIONS`, with `--minheap 500 --enablegcsharing`). It is fixed at the
prover's start and the same for all provers. The start-up check logs a warning when it is more than
half the memory limit.

**What it covers.** The prover's ML heap only: not the loaded heap image, the code, the thread
stacks, the statistics monitor, Sledgehammer's solvers, Nitpick's Kodkod or the gateway JVM. At the
cap, Poly/ML prints "Run out of store - interrupting threads" and Isabelle's scheduler cancels the
prover's running work; if the next allocation fails again it prints "Failed to recover - exiting"
and exits (by reading Poly/ML's sources; §6 reads that line).

*Why:* it is the one platform-owned, per-prover limit; IPS adds no rule of its own on it.

## 4. Admission

**Rule** (owner, 2026-11-25, sub-decision ③: "a": the size estimates go; `server/app/memory/memory_plan.py`):
- **A create** starts only if a fresh reading admits it (§1's rule, nothing estimated, nothing
  reserved). Creates run **one at a time**: a create holds its turn from its admission until its
  prover runs and is registered, so each reading includes the previous create's prover. A create
  cancelled after its prover started (a fill job's helper session while the job is cancelled)
  hands the unregistered session to a closing thread, with no await: the cancel returns at once,
  the prover is closed, and its backend counts as a creation in flight until that close returns,
  so the orphan reaper leaves it to the close. *Why:* a prover outside the pool runs outside every
  count and every relief until the server stops; an awaited close would hold the cancel (up to
  about 125 s on a wedged JVM), and a close that raised would replace the cancel.
- **The pool**, by count, before any prover starts: the sessions, the create in flight and this
  one must fit `ISABELLE_POOL_SIZE`. Idle sessions with no lease are closed for it, the largest
  first; with too few, 503 `pool_full` and nothing is closed.
- A create the reading refuses runs **the relief** (§5) first; still refused, 503
  `memory_pressure` (`state: unchanged`, `retry: unknown`, the facts, `check: /api/v1/memory`).
- **The host floor** (owner, as stated for the replacement round): when the host itself is under
  the floor and the idle sessions' memory cannot lift it, no IPS session is closed for memory other
  processes hold; the create is refused.
- **A build** (big-step, heap pool) starts only if a fresh reading admits it, and its slots bound
  how many run (`ISABELLE_MAX_CONCURRENT_BIGSTEP_BUILDS`, `ISABELLE_MAX_CONCURRENT_BUILDS`). A build
  never closes a session. Its check runs on two threads of its own, within the request's deadline
  (409 `bigstep_busy` / `heap_busy` when it cannot finish in time), once before the slot and once
  more when the slot is held.
- Reusing a pooled session (`acquire`) needs no memory check: its prover already runs. A call on a
  session the caller holds is never refused for memory, except a Sledgehammer call, which starts
  no solver while memory is critical (503 `memory_pressure`, §6).

*Why:* a measured size per session varies about 0.5–10 GB, and the estimates were 2.3–3.2 times
the measured cost, so they refused early; the owner: "I dont think it is necessary to estimate the
usage". Serialising creates lets the reading itself see the last create's prover, which is what
the estimates and the reservations stood in for. *Cost:* two creates never start provers at the
same time; a create waits for the one before it. The reading cannot see what the create it admits
is about to add, so the threshold must leave room for one session's start: measured on
Isabelle2026 with a HOL session, about 650 MB for its prover and up to about 360 MB of growth in
the gateway JVM while it starts (the pressure test, 2026-11-25). At the default 85 % that room is
there from a limit of about 7 GB; on a smaller container lower `ISABELLE_MEMORY_PRESSURE_THRESHOLD`
(at 85 % of 5 GB a create admitted just under the threshold took the container to its limit and the
kernel killed a prover).

## 5. Relief

**Rule** (`memory_plan.relieve`): one procedure for a create the reading refuses and for the sweep
when a fresh reading says critical (memory management on). The idle sessions with no lease are
closed one at a time, the largest first (RSS read fresh; the heap where no RSS can be read), with a
fresh reading after each, until the reading admits. A close returns only after its prover has
exited (Isabelle's `Session.stop` waits for the prover's process), so the reading after it shows
the freed memory. A close that failed to stop its prover stops the relief (`relief_stopped` in the
facts). The host-floor rule holds (§4). A leased session is never closed for memory. Each close is
recorded in the facts' `safety_net` (kind `relief`: the session, its size, the pressure before and
after).

**One admission or relief at a time.** A create's admission (its whole run) and the relief hold
one lock (`relief_lock`, held by the worker thread that runs them), so each reads after the
other's closes, and a cancelled create's admission keeps it until its closes end. The sweep does
not wait for it: while another admission or relief runs, the sweep skips its relief this pass (that
one reads after each close and stops at the same reading). After a candidate that was skipped
(another path closed it, or it was leased or busy meanwhile) the relief reads again and stops if
the reading admits. A create cancelled while its admission waits for the lock does nothing once it
holds it. A session leased between the relief's choice and its close is kept: the close checks the
lease again under the pool's lock, where a lease is attached.

*Why:* this is what the field does under pressure (the kubelet evicts one pod per pass and waits;
Ray kills idle workers first, largest first, one at a time), and one procedure for both paths has
one set of rules; two reliefs at once each read before the other's close had freed its memory and
closed a second session where one was enough. *Cost:* idle sessions can be closed while the
pressure stays (leased work holds it), which a later create then has to start again; a sweep that
skips while a create is refused for the pool count waits for the next sweep (at most
`ISABELLE_MEMORY_WARNING_SWEEP_INTERVAL_S`, 10 s). *Residual:* a close by another path (the idle
reaper, a client's close) whose prover has not exited yet is still in the reading, so the relief
may close one session more; fixing it needs a record of memory about to be freed, which design (B)
does not keep.

## 6. Solvers

**Rule** (`server/app/automation/sledgehammer_slots.py`): one counter bounds every Sledgehammer run
(the interactive `/sledgehammer` and `/sledgehammer_at`, and the fill job's steps) at
`ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER` (about cores/8, 1 to 8), whatever the tier. No new solver
starts while a fresh reading says critical, decided in this one place:
- **an interactive call** (`/sledgehammer`, `/sledgehammer_at`) reads on arrival, before it joins
  the queue: at critical it is refused at once (503 `memory_pressure`, nothing ran, the facts of the
  reading that refused), wherever it would have waited (behind a parked fill step, or with every
  slot running). It reads again at the head of the queue with a free slot, and once more when its
  wait ends with no slot: at critical it then gets the memory answer, else 409
  `sledgehammer_slots_busy`. With memory management off no reading runs (a wait is a queue);
- **a fill step** waits (`parked`) and reads again every `ISABELLE_FILL_PARK_POLL_S` (5 s) until its
  `max_total_s`. The parked reason is a fact about the queue: `critical` while a step is parked
  because its own reading said so (`parked_reason` in the job, `sledgehammer_parked_reason` in the
  facts), else null; a step only queued behind a running one is never shown as parked.
A running step is never interrupted.

*Why:* the solvers run outside every prover's cap and were the largest short-lived users (16 at
once ran the gateway out of memory; with the bound, 32 of 32 completed with memory flat). The
earlier slot count that shrank with the tier, and a second critical refusal, had no record of
acting and duplicated this rule. *Why on arrival:* a call that would not run at critical gains
nothing by waiting, and its answer must say why (memory, `retry: unknown`), not "slots busy, retry
later" (Envoy's overload manager answers new requests with 503 at once in the same state). *Why
three readings, not one per wake:* a reading per wake held the queue's lock while a thread read
the cgroup, so a finished step's `release()` waited for it.

## 7. A memory error

**What counts** (owner, 2026-11-26, decision 4: "a"): the prover's own records only. Poly/ML's own
"Run out of store" / "Failed to recover" line on the prover's stderr since the call began (read in
the JVM, also after the prover died: a prover that died after that line ran out of memory), or a
prover found dead that was killed by signal 9 (Isabelle's record of its end, return code 137 "KILL
SIGNAL"; §8). No message text decides it: an error whose text says "Out of memory", an
`Interrupt`, or `exception Size raised` is an ordinary failed call with Isabelle's error (`retry:
change_input`). The read of Poly/ML's record has three outcomes: a line, no line, or unreadable
(the read failed or reached its bound, or every read worker was held); unreadable is said so in the
answer's `note` (no memory word, and no "not memory" either). For a build: only an exit by signal 9
(137) or Isabelle's build log recording 137. A build that reaches its own heap cap is a failed
build (200, `retry: change_input`), not a memory error.

*Why the records only:* a message's text is what the client's own text can print (a goal, a
`writeln`, an `error` in ML), and an `Interrupt` has many causes; Poly/ML's out-of-store line and
Isabelle's return code are written by the runtime and the prover's host, never by the text.

**Rule** (owner, 2026-11-25, sub-decision ①: "a", which revises round 2 decision 1's server-wide
part; `server/app/memory/memory_error.py`): the failing call is undone in its own operation (a
step rolled back, a load's document reset, a dead prover's session discarded) and answers 503
`memory_pressure` with `state`, `retry: unknown`, `memory_scope` (`prover_cap`: this prover reached
its own limit while the server had room, the same text fails again; `container`: the server was
short, at critical or after the kernel's OOM killer acted; `unknown`), the prover's last heap and
RSS readings with their ages, and `check`. **That call only:** no other session is marked, no fill
job is stopped, no kept run is reset, and the same session's next call runs as any call does. In a
fill job: a sledgehammer step or the try0 and nitpick probe whose prover lives but printed Poly/ML's
line since it began is that row's memory error (`outcome: error`, `cut_by: memory_error`; a proof
Isabelle checked stands), and the job goes on with the next `sorry`; a load (the split pass's
reload, the final load) that does is that load's error (`final_check.cause: memory_error`); a prover
of the job that died of memory stops the job (`stopped_by: memory_error`).

*Why:* the call that ran out of memory must leave nothing half done; at critical the protection is
admission, no new solver, the relief one session at a time, the kernel ranking and each prover's
cap. No other system found stops every worker's new work because one worker failed.

## 8. A prover's death, the gateway, timeouts, kept runs

Owner, 2026-11-26 (decision 2b): "must inform the caller, you cannot let the caller guess what is
the reason of a failure."

- **A prover's death.** Before and after each backend call, and in each sweep: a prover whose
  process is gone (pid and start time; while the pid is unknown, Isabelle's session phase) is
  discarded; a Py4J error discards the session as `session_poisoned`. Before the discard the
  server reads the prover's own records (`server/app/memory/prover_records.py`): Poly/ML's
  out-of-store line since the call began, else Isabelle's record of how the prover ended, the
  return code of its `Terminated` phase (`Process_Result.rc`; the JVM waits a moment for that
  phase, since the process can be gone just before Isabelle reads its exit):
  - Poly/ML's line, or return code 137 (killed by signal 9, what the kernel's OOM killer sends;
    Isabelle's words "KILL SIGNAL"; checked live, 2026-11-26, a prover killed with `kill -9`): a
    memory error, 503 `memory_pressure`, `state: discarded`, `retry: unknown`; for a kill,
    `memory_scope: container` when the cgroup's OOM-kill count rose during the call or the tier was
    critical, else `unknown`, and the text says "the prover was killed by signal 9, as the kernel's
    OOM killer does"; a fill job whose prover it was ends `stopped_by: memory_error` (and, its own
    prover, `final_check.cause: memory_error`), also when the sweep finds it;
  - any other return code: `error_kind: prover_died`, with Isabelle's return code and its words
    (`Process_Result.RC`: 1 error, 2 failure, 130 interrupt, …);
  - the end unreadable: `prover_died`, saying that the server could not read how the prover ended.
  The next call's 404 `session_gone` gives the same cause.
  *Why:* the owner's rule above; Isabelle records the code, and the kill is the platform's own
  fact (the rule big-step builds already follow, process facts only).
- **The gateway.** A gateway JVM thread that dies of `OutOfMemoryError` marks the gateway dead
  (`ISABELLE_GATEWAY_FATAL_ON_OOM`, on by default); the server replaces a dead gateway and every
  session on it ends, leased ones included (owner, decision B-22). Each ended session's `why` (its
  next call's 404) and a fill job's 404 record say the cause the server saw: the JVM ran out of
  memory (with its own line), it did not answer the liveness probe within its bound, it answered
  the probe false (its Event_Timer wedged), or its process exited with code N (a signal named; 9
  "as the kernel's OOM killer does"). The job's `stopped_by` stays `session_lost`: its own prover
  did not die.
- **A timed-out answer** (owner, 2026-11-26, decision 3: "a"; `server/app/memory/timeout_facts.py`).
  Neither the server nor Isabelle records why a run was slow. Every answer whose `retry` is
  `larger_timeout` (a step, a chunk, a document load, a diagnostic, a tip sledgehammer, a big-step
  build) keeps "timed out" and `retry: larger_timeout` and adds the facts the server has:
  `memory_state`, the tier on a fresh reading when the call ended, and the session's prover's
  latest heap from Isabelle's statistics stream with its age (`heap_mb`, `probe_age_s`; null for a
  big-step build, which has no session). Every other answer has them null. No word of the caller
  contract changes; the caller decides whether a larger timeout or less memory pressure comes first.
- **The fill job's final load at critical** (owner, 2026-11-26, decision 2: "a", with the
  condition "will, if its failure cause my memory drain will be informed to the caller, then it is
  acceptable"). The final load of `patched_text` runs at any tier, like any load on a held session:
  no memory guard stops it. The condition holds by the rules above: a load that reaches its
  prover's cap reads Poly/ML's line (`final_check.cause: memory_error`); a prover the kernel kills
  reads return code 137 (`memory_error`); a gateway that runs out of memory names it in the job's
  record; a load slowed until its budget runs out says the tier and the heap.
- **Kept-run bound.** A run kept by an incremental `PUT …/document` that outlives
  `ISABELLE_KEEP_MAX_S` is stopped by a reset of that session's document, leased or not (owner,
  decision B-23).

## 9. Kernel ranking

On Linux the server writes `oom_score_adj` on its own child processes, so the kernel's OOM killer
follows the same order as the relief: solvers 1000, builds 900, sessions with no lease 800, leased
idle 500, leased with a running operation 300. It never writes the server or the gateway JVM. Where
the kernel refuses a lowering it only raises; another OS logs once and goes on. *Why:* when the
kernel must kill, it should kill what the server would close first; the scores are an optional OS
signal (the design is universal).

## 10. No GC lever

**Rule** (owner, 2026-11-25, sub-decision ②: "accept a, remove it"): the server never asks a prover
or the gateway JVM to collect garbage. Poly/ML collects on its own schedule; Isabelle prunes old
document versions (`headless_prune_delay`, 30 s by default), which makes them garbage for Poly/ML's
next collection; the gateway JVM starts with IPS's own launch options, ZGC's uncommit delay
`ISABELLE_GATEWAY_UNCOMMIT_DELAY_S` (30 s; the JDK's default is 300 s), so the heap the JVM frees
by itself goes back to the OS soon, and its own GC log (`logs/gateway-jvm-gc.log`).

*Why:* no counterpart asks its provers to collect (Isabelle/jEdit only on a click; isabelle-pide-ai
and the ZhichengHui fork never); a full GC may leave most memory in use in some PIDE cases, and with
the sharing pass it can stall a prover about 37 s. *Cost:* a held idle session keeps its grown heap
until its own work makes Poly/ML collect (the memory round's pressure test measures how much).

## 11. The sweep and the facts

**The sweep**, every `ISABELLE_CLEANUP_INTERVAL` (60 s), or every
`ISABELLE_MEMORY_WARNING_SWEEP_INTERVAL_S` (10 s) at `warning` or `critical`, in this order: close
sessions idle past `ISABELLE_IDLE_TIMEOUT` (no lease) or leased but unused past
`ISABELLE_MAX_LEASE_AGE` (a fill job on such a session ends with it, `stopped_by: reap`); discard
poisoned sessions; reset runs kept past `ISABELLE_KEEP_MAX_S`; read every session's pid, heap and
RSS and discard a session whose prover died; rank the processes for the kernel (§9); read the
tier; at critical, the relief (§5); replace a dead gateway, else stop any prover no session owns.

**What a client sees:**
- `X-Memory-State` on every answer (the last tier; no new reading).
- `GET /api/v1/memory` (`?field=` adds that field's row): the tier and the reading, builds in
  flight, evictable and leased sessions and every pool session with `rss_mb`, `heap_mb` (from its
  start), `mem_sampled_at`, the solvers' share and the expiry; `admission`: `enforced`,
  `sessions.<field>.{admit, reason}` for the default field and the field asked for, and
  `build.{admit, reason}`, read from this reading alone (`reason`: `pool_full`, `host_floor` or
  `memory`; at `memory` a create would run the relief first, so the facts can say `false` where a
  create then succeeds); `relief_stopped`; `safety_net` (the recent relief closes, out-of-store
  lines and score changes, `ISABELLE_MEMORY_FACTS_LIST_CAP` (50) per kind, never a process id);
  `sledgehammer_parked_reason`, `critical` while a fill step is parked because its own reading said
  so (§6), else null. Facts only, never advice.
- `GET /` and `/metrics`: the reading, the tier, session counts and RSS; counters of evictions by
  reason, refusals, memory failures and gateway restarts.
- Every memory refusal: `error: memory_pressure`, `state`, `retry: unknown`, the facts.
- Every timed-out answer: `memory_state`, `heap_mb`, `probe_age_s` (§8).
- The MCP servers pass these fields through and word the advice (§14).

The start-up check logs (never stops the server): a Poly/ML cap above half the limit, a warning
threshold not below the pressure threshold, and a monitor that cannot measure anything.

## 12. How other systems handle the same problems

| System | Admits by | Under pressure | Notes |
|---|---|---|---|
| Kubernetes kubelet | measured `memory.available` (working set, minus `inactive_file`) | evicts one pod per interval, waits until it is gone, reads again | thresholds; `oom_score_adj` by QoS ([docs](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/)) |
| Ray | — | kills idle workers first, largest first, one at a time, after the last is gone | retries the task, unlike IPS ([docs](https://docs.ray.io/en/latest/ray-core/scheduling/ray-oom-prevention.html)) |
| uWSGI | a soft RSS limit (no new workers) | `reload-on-rss` after the request | per-worker RSS |
| systemd-oomd, earlyoom, Android lmkd | — | kill one, wait for its exit, read again | one per pass |
| Jupyter servers | count of kernels | idle culling by time | — |
| Kimina Lean Server | count of REPLs | — | a per-REPL address-space cap |

**What IPS shares and where it differs.** Like the kubelet, Ray and the OS killers, IPS measures
real memory, frees idle work first, one at a time with a reading after each, and ranks processes
for the kernel; like Kimina it relies on a per-worker cap (Poly/ML's). Unlike most of them it
admits new work by measurement and must answer at once without a retry. No system found estimates
a newcomer's size per kind, asks its workers to collect garbage, shrinks a helper budget by tier or
stops every worker's new work after one worker's memory error; IPS's earlier mechanisms that did
are gone.

## 13. Not in scope (recorded for the owner)

- **The gateway JVM's heap size.** The gateway runs on the `isabelle scala` launcher's default
  heap (4 GB); the ZhichengHui fork saw it run out at 34–64 sessions and raised it to 32 GB (its
  PR #15). A setting for the owner to decide. The other side, measured in the pressure test
  (2026-11-25): in a 4.5–5 GB container the JVM's resident memory grew from about 1.2 GB to 2.7 GB
  during a few session starts, under its 4 GB maximum, and the kernel killed it at the container's
  limit; the admission reading saw none of that growth before it happened.
- **The fork's soft cancel** of a session's running work at 75 % of its prover's cap (its PR #22),
  read from the same statistics stream.

## 14. The MCP servers' memory mechanisms

The two MCP servers (`mcp_servers/stepwise`, `mcp_servers/lsp`) stand between the agent and the
server. Their memory mechanisms (`mcp_servers/common/guard.py`, `memory_advice.py`,
`memory_facts.py`, `lsp/server.py`, `lsp/scratch.py`):

- **The server reports facts; the MCP words the advice** (owner, decisions D3 and D4). The server
  never words advice; each MCP keeps a list of the sessions it holds (kind, what for, idle time,
  expiry, memory; never an id or a lease to the agent) and turns every memory answer into its own
  tools' names. *Why:* only the MCP knows its tools and what the agent does with each session.
- **The advice order.** Release what the agent holds and does not use (scratch sessions always,
  bindings and batch items idle for `ISABELLE_MCP_LSP_ADVICE_IDLE_S` (120 s); never the stepwise
  theory); else say that the server closes others' idle sessions itself; on repeated failures,
  builds in flight, other task groups holding the memory or external pressure, stop and tell the
  user. The advice is worded by `memory_scope` (`prover_cap`: change or split the text, no release
  advice; `container`: it may work once memory frees, read the memory tool first; `unknown`) and
  passes `heap_mb`, `rss_mb`, `probe_age_s` and `check` (the MCP's own memory tool) through.
- **Reminders.** After a successful call, while the client's last `X-Memory-State` is `warning`
  or `critical`, a `memory_reminder` is attached to the answer. *Why:* the agent learns of the
  pressure before a refusal.
- **Its own sessions first.** At the same moment the LSP MCP closes its own warm scratch sessions:
  at `warning` those idle for `ISABELLE_MCP_LSP_ADVICE_IDLE_S`, at `critical` every idle one; the
  agent's `isabelle_release_idle` (LSP) and `close_theory` (stepwise) close what it names. *Why:* the
  MCP frees what it holds before it asks the agent for anything.
- **No repeat.** Neither MCP server repeats a caller's call (owner, round 2 decision 3: "it is up to
  the caller whether to retry, so no automatic retry should be allowed"). A memory answer says
  `retry: unknown` with no time; `state` says what the call left (`discarded`: the session is gone
  and the MCP drops it, so the next call starts a new one).
- **Timed-out answers.** They pass `memory_state`, `heap_mb` and `probe_age_s` through (§8) and add
  one line when `memory_state` is critical (a slow run can be memory pressure, not the text); the
  call is not repeated.
- **The idle release** (`ISABELLE_MCP_IDLE_RELEASE_S`, `ISABELLE_MCP_LSP_IDLE_RELEASE_S`) is off by
  default; set, it releases a connection with no tool call for that long, as when its MCP session
  ends.
