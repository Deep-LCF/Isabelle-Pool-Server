# Memory management

The server runs one Poly/ML prover for each session, inside one container with a memory limit.
A prover holds 1–4 GB, so a few sessions too many can exhaust the container. The server
therefore measures its real memory, admits new work only when the measurement allows it, and
frees memory in steps when it runs short. It never repeats a refused call on its own: every
refusal says why, what state it left, and `retry: unknown`; the caller decides.

The steps, from the mildest to the strongest:

| Step | What happens | When |
|---|---|---|
| Admission | A new session or build starts only if the memory allows it | each create, each build |
| L1, idle GC | A full garbage collection in sessions with no operation, one at a time | each sweep |
| L1, JVM step | The gateway JVM gives back its free heap | each sweep at warning or critical |
| L2, relief | Idle sessions with no lease are closed, largest first | a create's plan; a sweep at the critical tier |
| Slots | Fewer Sledgehammer runs at once (fill steps wait; interactive calls are refused at critical) | the tier |
| Memory error | The failing call is undone and answers 503; at critical every session's new work stops until the tier drops | Poly/ML's out-of-store line, a memory error message |
| L10, OS | The kernel's OOM killer is told which processes to kill first | always, on Linux |

`ISABELLE_ENABLE_MEMORY_MANAGEMENT=false` turns off admission's memory rule (the pool size still
applies), the relief, the suspension and the slots' tier (a slot wait is then a queue, never a
park); the measurement and L1 keep reading the tier.

## 1. Measurement

**One reading** (`MemoryMonitor.read`, `services/memory_monitor.py`):
- **used:** the cgroup's `memory.current` (v2; v1 `memory.usage_in_bytes`) minus the reclaimable
  file cache (`inactive_file`). Without a cgroup: the host's `MemTotal − MemAvailable`. With
  nothing readable: 0 (source `fallback`; the admission gate is then inert, and the start logs a
  warning).
- **limit:** `memory.max`, else the host's `MemTotal`, else `ISABELLE_MEMORY_FALLBACK_SYSTEM_MB`.
- With a cgroup, also the host's available memory and whether other processes on the host press
  on it (`external_pressure`).

There is no timer of its own. A create, a build admission, each sweep, `GET /`, `/metrics`, the
memory facts and a memory refusal's facts take a fresh reading; the `X-Memory-State` header, the
slots' capacity and the GC's order read the last one.

*Why the cgroup, minus `inactive_file`:* the container's limit is what the kernel enforces, and
reclaimable file cache would otherwise read as used (the kubelet measures the same way, §8).

**The rule.** Work is admitted when, with the new work added, the used memory stays under
`ISABELLE_MEMORY_PRESSURE_THRESHOLD` (85 %) of the limit **and** more than
`ISABELLE_MEMORY_MIN_AVAILABLE_MB` (512 MB) stays free; with a cgroup, the host's available memory
must also stay above that floor.

**The tier**, shown in every answer's `X-Memory-State`:

| Tier | Meaning |
|---|---|
| `ok` | under `ISABELLE_MEMORY_WARNING_THRESHOLD` (70 %) |
| `warning` | at or above 70 %, and the rule still admits with nothing added |
| `critical` | the rule refuses even with nothing added |
| `unknown` | no reading yet |

A create can be refused at `ok` or `warning` too: the rule adds the new session's size.

*Why a threshold and a floor:* the threshold keeps room for what a running prover still grows; the
floor keeps the host itself from swapping or killing.

**Per session:** the sweep reads each prover's RSS (its `poly` process and children) from `/proc`;
a probe after a request reads the Poly/ML heap (`size_heap`) at most every
`ISABELLE_MEMORY_PROBE_MIN_INTERVAL_S` (15 s). Solver processes (ATPs) are sampled while a
Sledgehammer runs and shown per session; admission does not use them.

## 2. Admission

### 2.1 A new session

1. **Its size:** the field's estimate (`ISABELLE_MEMORY_SESSION_ESTIMATES`, default
   `HOL=2048,HOL-Library=3072,HOL-Analysis=4096` MB; other fields
   `ISABELLE_MEMORY_SESSION_ESTIMATE_MB`, 2048), plus what is already reserved: creates in flight
   and running builds (`ISABELLE_MEMORY_BUILD_ESTIMATE_MB`, 4096 each).
2. **The plan** (`services/memory_plan.py`; the replacement round, M3), on a fresh reading, before
   any prover starts:
   - **the pool:** the sessions, the creates in flight and this one must fit `ISABELLE_POOL_SIZE`
     once the planned sessions are closed;
   - **the host floor:** when the host itself is under the available floor (other users'
     memory), idle sessions are closed only if their counted memory would lift it; otherwise the
     create is refused at once, and no session of IPS is closed for memory others hold;
   - **the budget rule** (1): idle sessions with no lease are counted as closed, the largest RSS
     first (unsized ones after, oldest first), while the rule refuses.

   A plan refused even with every idle session closed closes nothing, with one exception: an idle
   session with no RSS reading (no theory begun yet, so no prover pid to read) is **unknown**, not
   0 MB. When such sessions are among the closes, the facts say `unknown: true` and a create
   closes the planned sessions one at a time, in the plan's order, with a reading and a decision
   after each, and stops as soon as it is admitted, as the relief does (owner, 2026-11-25,
   decision 3 (b): one close made room where all four were closed before). *Why:* pre-warmed sessions and
   sessions released before their first theory have no reading, and counting them 0 refused
   creates that closing them would admit (owner D1, seventh round, MEM8-2). *Cost:* such a create
   may close idle sessions and still be refused. The host floor's rule counts only measured
   memory.
3. **The closes:** the planned sessions are closed one at a time. A close returns after its
   prover's exit (§2.4), so there is no separate wait. A close that fails to stop its prover (the
   JVM's stop failed or timed out) closes no second session, and the facts say so
   (`relief_stopped`). A leased session is never closed for memory.
4. **Decide** on one fresh reading, with the same plan, closing nothing more: no second round, no
   retry (owner, round 2 decision 3).
5. **Refused:** 503 `memory_pressure` (`state: unchanged`, `retry: unknown`, the memory facts and
   `check: /api/v1/memory`), or 503 `pool_full` when the pool cannot take one more session.

Two differences between the plan and what a create then sees are inherent: the plan counts a
session's last RSS reading, while a close frees what the kernel measures; and other calls can run
between a plan and the create's decision. The reserved work (creates in flight, running builds) is
read in each of the create's two plans, so a create or a build that starts between them makes the
decision ask for more than the first plan closed for (MEM8-7).

*Why one plan function:* the facts' dry run and the create used to compute the same decision in two
code paths, differently in 11 places, and they disagreed in three rounds (the replacement round,
M3; owner, 2026-11-24: "ok plan function looks good"). *Why largest first, never a lease:* the
largest idle prover frees the most per close; a leased session belongs to a client (owner).

Reusing a pooled session (`acquire`) needs no memory check: its prover already runs.

### 2.2 A build

Big-step and heap builds are admitted by the same rule with `ISABELLE_MEMORY_BUILD_ESTIMATE_MB`
added; a build never evicts. The check runs on two threads of its own, within the request's
deadline (409 `bigstep_busy` / `heap_busy` when it cannot finish in time).

### 2.3 The admission facts

`GET /api/v1/memory` → `admission` reports the plan (§2.1) for each field of the estimate table,
the default field and any field asked for (`?field=`): `admit`, `headroom_mb`, `closes` (how many
idle sessions the create would close first), `reason` when refused (`pool_full`, `host_floor`,
`memory`) and `unknown` (refused on the measured memory, but the create would close the planned
idle sessions, some of unknown size, one at a time and stop when admitted, §2.1; `closes` is then
the most it would close); and for a build, `admit` and
`headroom_mb`. It decides nothing: a create runs the same
plan on its own fresh reading. The evaluation harnesses wait for `admit: true` before they try
once.

### 2.4 No release ledger

**Rule.** Admission decides on the fresh reading alone; no close is credited.

**Why.** A close returns only after its prover has exited and the kernel has freed its memory:
Isabelle's `Session.stop` waits for the prover's reset, which follows the JVM's wait on
`bash_process`, which exits after `poly` (since 2026-11-15). Measured live: 4 of 4 client closes
returned in 0.6–0.7 s with the prover gone and the reading already lower by its RSS. A ledger that
credited recent closes (2026-11-21 to 2026-11-24) answered a lag that no longer existed; its five
credit rules each inferred "freed" from the container's total reading, and each failed on a
sequence a test showed (the replacement round, M1; owner, 2026-11-24: "remove it").

**Cost.** A create that runs while another close is still in progress sees the old reading and may
be refused (`retry: unknown`; the caller decides).

## 3. The sweep

Every `ISABELLE_CLEANUP_INTERVAL` (60 s), or every `ISABELLE_MEMORY_WARNING_SWEEP_INTERVAL_S`
(10 s) at `warning` or `critical`, in this order:

1. Close sessions idle past `ISABELLE_IDLE_TIMEOUT` (1800 s, no lease) or leased but unused past
   `ISABELLE_MAX_LEASE_AGE` (7200 s); a fill job on such a session ends with it (`stopped_by:
   reap`).
2. Discard poisoned sessions; reset runs kept past `ISABELLE_KEEP_MAX_S`.
3. Read every prover's RSS; discard a session whose prover died.
4. Rank the processes for the OS (§6).
5. Read the tier, whatever the memory-management setting (so L1 and the interval follow it).
6. **L1, idle GC** (`services/memory_gc.py`), only with a live gateway: a full GC
   (`ML_Heap.full_gc`, the command Isabelle/jEdit's memory monitor sends) in each session with no
   operation and no GC since its last activity: at `ok` only sessions idle for 60 s, at `warning`
   and `critical` every such session, largest heap first, leased ones included; never a session
   whose document still runs (a kept run, `background_since`), until that run ends. A GC runs as the
   session's operation, so it never runs during a step; a call that arrives waits for it, and a
   release or a close waits too, bounded. **One GC at a time** (the replacement round, M4): a GC
   ends when the prover's GC ends, seen by a fresh heap probe after it (a probe that hits its
   budget means the GC still runs), at most two probes' budget; then the session's RSS is read
   again. A GC whose end was not seen (that bound reached, or no probe can see it: a session with
   no theory begun) ends the pass, so no second prover collects meanwhile. The next pass waits for
   it first, once more at most that bound, as the GC's own operation (a release or a close waits
   for it, and it never runs a new lease's owed reset); its end still not seen, or the mark older
   than the bound, the pass goes on. Any fresh heap sample of the session clears the mark (the
   probe ran after the GC in the prover's protocol loop). *Why:* a probe that cannot answer (a
   kept run whose last command still runs) used to stop L1 for every session for up to an hour,
   and its re-settle answered a release with 409 (seventh round, MEM8-3); and a kept-run session
   whose holder kept calling got a new GC every pass, which ended every pass, so the sessions
   after it got none (owner, 2026-11-25, decision 2 (a); MEM9-1). *Cost:* the GC of a session
   with no theory begun ends its pass; a kept-run session gets no GC until its run ends, the next
   load clears its mark, or the sweep finds it settled past `ISABELLE_KEEP_MAX_S`; a session whose
   probe fails for another reason, while its holder keeps calling, can still end each pass it is
   first in. One pass at a time: a sweep whose earlier pass still runs starts none.
   A pass starts no GC after half the sweep interval, and the sweep waits for it at most that long
   (owner Q3 (a)); the relief then skips the session of the GC in progress, which is in use.
   Shutdown stops the pass. *Why:* a GC operation used to end at its probe's budget while the
   prover's GC went on, so the earlier limit of two passes let four GCs run at once (MEM7-2).

   **The JVM step** (M5; owner, 2026-11-24): after the pass, the sweep reads the gateway JVM's
   memory (the JDK's `MemoryMXBean`, through IPS's Scala `Jvm_Memory`) and, at `warning` or
   `critical`, asks it for a full GC (`System.gc()`). The gateway starts with IPS's own launch
   options: ZGC's uncommit delay `ISABELLE_GATEWAY_UNCOMMIT_DELAY_S` (30 s; the JDK's default is
   300 s), so the freed heap goes back to the OS within it, and its own GC log
   (`logs/gateway-jvm-gc.log`): the GC-log option `Admin/ensure_settings.sh` puts in Isabelle's
   tool JVM options never reached the gateway. A failure is
   logged once and never fails the sweep. The facts show the JVM's share (`jvm`: heap used,
   committed, maximum, non-heap committed, the last release). *Why:* measured live, about 3 GB of
   free JVM heap stayed committed for over 6 minutes after two sessions closed, against a 14 GB
   container. *Cost:* a short delay makes the JVM commit and uncommit again as sessions come and
   go; and at `warning` the sweep runs every 10 s, so the gateway JVM does a full GC that often
   while the tier stays there (a ZGC full collection runs mostly concurrently, seconds of CPU on
   a large heap). Each JVM call is bounded (30 s); at `critical` the step runs before L2, so it
   can delay the relief by that bound (whether to bound it inside the pass budget, or run it after
   L2, is an open question).
7. **L2, relief** with memory management on, when a new reading says `critical`: the idle
   sessions with no lease, in the plan's order (the largest RSS first, unsized ones after), closed
   one at a time with a reading after each, while the tier stays critical; whatever a plan would
   say, but never against the host floor's rule (§2.1). *Why:* at critical the server must give
   memory back even when one round cannot end the pressure, as the kubelet's eviction does; the
   earlier rule ("a refused plan closes nothing") closed nothing exactly then (owner D1, seventh
   round, MEM8-1). *Cost:* idle sessions can be closed while the pressure stays, which a later
   create then has to start again.
8. If the gateway JVM is dead: replace it, ending every session; else stop any prover no session
   owns.

## 4. Sledgehammer slots

| Tier | Slots |
|---|---|
| `ok` | `ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER` (default about cores/8, 1 to 8) |
| `warning` | 1 |
| `critical`, or `external_pressure` | 0 |

A fill job's step waits (parks) for a slot until its `max_total_s`; an interactive `/sledgehammer`
is refused with 503 at 0 slots. With memory management off, a wait for a slot is a queue, never a
park.

*Why:* the solvers Sledgehammer starts are the largest short-lived memory users, and too many at
once ran the gateway out of memory; the slots shrink as the tier rises.

## 5. A memory error

**What counts:** Poly/ML's own "Run out of store" / "Failed to recover" line on the prover's stderr
since the call began; else an error whose first line begins with one of
`ISABELLE_MEMORY_ERROR_PATTERNS`, or is `Interrupt` at `critical`; never a call that timed out. For
a build: only an exit by signal 9 (137) or Isabelle's build log recording 137. A build that reaches
its own heap cap is a failed build (200, `retry: change_input`), not a memory error.

**The call:** undone in its own operation (a step rolled back, a load's document reset, a dead
prover's session discarded), then 503 `memory_pressure` with `state`, `retry: unknown`,
`memory_scope` (`prover_cap`: this prover reached its own limit and the same text fails again;
`container`: the server was short; `unknown`), the prover's last heap and RSS readings with their
ages, and `check`.

**At `critical` only** (memory management on): every session is marked suspended, every fill job
stops (`stopped_by: memory_error`), every kept background run is reset. A suspended session
refuses calls that add text (503, nothing ran) while the tier stays critical; its next such call
below critical runs and ends the mark. No timer ends it; reads, rollback, release and close always
work; a new lease starts clean.

*Why:* the call that ran out of memory must leave nothing half done, and at the critical tier any
session's next text could fail the same way (owner, round 2 decision 1); reading the prover's own
line is what Isabelle shows, not a guess from the container's total.

## 6. The OS layer

On Linux the server writes `oom_score_adj` on its own child processes, so the kernel's OOM killer
follows the same order: solvers 1000, builds 900, sessions with no lease 800, leased idle 500,
leased with a running operation 300. It never writes the server or the gateway JVM. Where the
kernel refuses a lowering it only raises; another OS logs once and goes on. A gateway JVM that runs
out of memory marks itself dead and is replaced (`ISABELLE_GATEWAY_FATAL_ON_OOM`, on by default);
every session on it ends.

Each action (GC, JVM release, a relief that stopped, out-of-store line, score change) is recorded
and shown in `GET /api/v1/memory` → `safety_net`, never with a process id.

*Why:* when the kernel must kill, it should kill what the server would close first; the scores are
an optional OS signal, so another OS loses nothing but that hint (the safety net is universal).

## 7. What a client sees

- `X-Memory-State` on every answer (the last tier; no new reading).
- `GET /api/v1/memory` (`?field=` adds that field's plan): the tier and reading, reserved memory,
  evictable and leased sessions with their RSS, heap, expiry and last GC, `admission` (the plan per
  field), `jvm` (the gateway JVM's share), `relief_stopped`, `suspension`, `safety_net`.
- `GET /` and `/metrics`: the reading, the tier, session counts; counters of evictions by reason,
  refusals, memory failures and gateway restarts.
- Every memory refusal: `error: memory_pressure`, `state`, `retry: unknown`, the facts.
- The MCP servers pass these fields through and word the advice by `memory_scope`.

## 8. How other systems handle the same problems

Primary sources, checked 2026-11-24.

| System | Admits by | Freed-but-not-yet-measured memory | Graded steps |
|---|---|---|---|
| Kubernetes scheduler | declared requests; an "assumed" pod counts until its binding is confirmed | not measured, so no lag; an expiry on assumed pods (15 min, later 0, now removed) caused double booking when it fired before the confirming event ([PR 110925](https://github.com/kubernetes/kubernetes/pull/110925)) | — |
| Kubernetes kubelet | measured `memory.available` (working set, minus `inactive_file`) | evicts **one pod per interval**, waits up to 30 s until the pod is finished, then acts only on a reading taken after that ([eviction_manager.go](https://github.com/kubernetes/kubernetes/blob/master/pkg/kubelet/eviction/eviction_manager.go)) | thresholds; pressure held 5 min; order by usage over request, then priority; `oom_score_adj` −997 / formula / 1000 ([docs](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/)) |
| Borg (EuroSys 2015) | declared limits for prod; reservations decay from declared to measured after 300 s | handled per task, not from a total ([paper §5.5](https://research.google/pubs/large-scale-cluster-management-at-google-with-borg/)) | over-limit tasks preempted first |
| systemd-oomd | — (kills only) | waits 15 s after a kill, since "pressure counters are lagging" ([man page](https://www.freedesktop.org/software/systemd/man/latest/systemd-oomd.service.html), `oomd-manager.c`) | one cgroup per pass |
| earlyoom | — (kills only) | waits up to 10 s for the victim to exit; added after it "sometimes kills more than one process when one would be enough" ([repo](https://github.com/rfjakob/earlyoom)) | SIGTERM, then SIGKILL |
| Android lmkd | — (kills only) | waits on the victim's pidfd; `kill_timeout_ms`; `process_mrelease` to free faster ([docs](https://source.android.com/docs/core/perf/lmkd)) | by `oom_adj` level; a hook may free memory first |
| Ray | — (kills after the fact; retries the task, unlike IPS) | waits until the killed worker is gone before choosing another ([docs](https://docs.ray.io/en/latest/ray-core/scheduling/ray-oom-prevention.html)) | idle workers first, largest first |
| Hadoop YARN | declared container sizes | kills one at a time and re-reads; its own comment: "If the kernel has a delay this may kill more than necessary" | per-container RSS checks |
| SQL Server | declared memory grants (a semaphore queue) | internal accounting, no lag | waits in queue, then error 8645 ([docs](https://learn.microsoft.com/en-us/troubleshoot/sql/database-engine/performance/troubleshoot-memory-grant-issues)) |
| Jupyter servers | count of kernels | not measured | idle culling by time |
| Kimina Lean Server | count of REPLs (CPUs − 1) | not measured; an old REPL is closed in the background | per-REPL address-space cap (8 GB) |

Why a reading lags a free: the prover has to exit and the kernel has to uncharge its pages; a
runtime may hand memory back lazily (Go 1.12 `MADV_FREE` raised reported RSS until Go 1.16 went
back to `MADV_DONTNEED`; the JVM returns heap only at a full or concurrent GC, [JEP
346](https://openjdk.org/jeps/346)); and page cache stays charged to the cgroup after the process
ends ([cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html)). Poly/ML returns heap
memory at a full GC: it compacts the heap, deletes the 1 MB segments it emptied and unmaps them
(`gc.cpp`, `memmgr.cpp` of its sources), which is what L1 relies on; an idle prover never collects
by itself.

**What IPS shares and where it differs.** Like the kubelet, Ray and YARN, IPS measures real memory
instead of trusting declared sizes, frees idle work first and ranks processes for the kernel. Unlike
all of them it admits by measurement **and** must answer at once without a retry. Its close waits
for the prover's exit, as earlyoom and lmkd wait for their victim's, so the reading after a close
already shows the free, and a create decides on one fresh reading (§2.4). No system found splits
one measured drop among several releases: they free one thing at a time, measure each item apart,
or wait for the released process to exit and then take one fresh reading. IPS's earlier release
ledger tried to split such a drop and failed in five rules; it is gone.
