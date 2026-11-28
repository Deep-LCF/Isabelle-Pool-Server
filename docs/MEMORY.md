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
| Per-prover readings | heap and GC figures from Isabelle's statistics stream; the pid asked once at the prover's start; RSS by that pid (psutil) |
| The Poly/ML cap | `--maxheap` per prover (`ISABELLE_ML_MAXHEAP_MB`), set by Isabelle's own settings |
| Admission | a create or a build starts only on a fresh reading that admits it; no size estimated; creates one at a time; the pool by count |
| Relief | one procedure for a create that is refused and for the sweep at critical: idle unleased sessions closed one at a time, largest first, a reading after each |
| Solvers | a fixed Sledgehammer slot count; no new solver while critical |
| A memory error | decided by the prover's own records only (Poly/ML's out-of-store line since the call began); the failing call undone; 503 `memory_pressure` to that call only; a kill by signal 9, of a prover or a big-step build, is memory only when the kernel's OOM-kill count rose (§7) |
| Dead prover | found by the hooks around every backend call and by the sweep; one record read once, one judge, three answer shapes; a kill by signal 9 is memory only when the kernel's OOM-kill count rose since the prover was last seen alive (§8) |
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
  file cache (`inactive_file`). Without a cgroup: the host's `MemTotal − MemAvailable`, as the
  kernel states them in `/proc/meminfo` (never an estimate where it states none). With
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
  protocol handler sends the protocol command `IPS_Prover_Pid.ML` defines and keeps the pid the prover runs
  as (the pattern of Isabelle's own `print_operations` handler). A reset starts a new prover,
  which is asked again. Where `/proc` is absent the pid is unknown.
- **RSS** (the prover's `poly` process and its children) is read by that pid with psutil (the
  kernel's resident size: on Linux the `VmRSS` of `/proc/<pid>/status`), one scan of the process
  table for all the provers at once: at the create, in each sweep, and fresh before a relief.

The server reads both in the JVM, off the session's worker and bounded by
`ISABELLE_REPL_MEM_TIMEOUT` (5 s): at a create, after each backend call, in each sweep and in a
memory 503. Solver processes (ATPs) are sampled every `ISABELLE_FILL_SAMPLE_S` (2 s) while a
Sledgehammer runs and shown per session; admission does not use them. A sample is one walk of the
process table from the gateway JVM (`memory_monitor.gateway_descendants`): its descendants outside
every prover's subtree, less the plumbing (`bash`, `bash_process`, `java`, …), are the solvers.

*Why:* the stream needs no prover worker and no begun theory, so every session has a heap reading
from its start and while its commands run (the earlier overlay probe needed both, and left sessions
without a theory of unknown size). The stream carries no pid, and Isabelle sends the pid only to
its own handler, so IPS asks it once (reuse before rebuild: Isabelle's stream, the fork's reader).

**The process table and `/proc`.** The table, the trees and the resident sizes are psutil's
(`server/app/core/process_tree.py`), the same on Linux and macOS. The records psutil does not give,
or gives only as an estimate, the server reads from `/proc` in one module
(`server/app/core/procfs.py`): a process's state, flags and start time in one read of its `stat`,
so its identity (pid and start time) and its state come from the same moment; a SIGKILL queued and
not yet taken (`SigPnd`, `ShdPnd` of its `status`); `oom_score_adj` (§9); `MemTotal` and
`MemAvailable` (§1); the server's own cgroup line. Where `/proc` is absent these read nothing: on
native macOS the prover's pid stays unknown (the prover reads it from `/proc/self`), so a prover's
RSS, start time and sightings are not read there, and the admission rule keeps its fallback (§1);
the solvers' sizes are read there, and the trees the server ends (a timed-out build, a gateway's
leftovers) are found by their environment marker, except that macOS shows no environment of a
system binary (`/bin/bash`), so such a process is found only below a marked one. *Why:* reuse
before rebuild (a maintained library for the table), and the measurement is never estimated.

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
- **A heap's staleness check** (round 7c, sheet 2.5): a session start on a project heap (a create,
  or an acquire, reused or not) first runs Isabelle's `build -n` of the heap's session
  (`ips_build_heap -n`): one JVM, no prover, about 1.2 GB at its peak for 3–4 s (measured on a
  session on HOL). It is not admitted: it runs before the create's turn, one at a time server-wide,
  so it adds at most one such JVM, and it has ended before the create's own reading. *Why:* the
  check decides whether the heap may be used at all; one at a time bounds what it adds. Before it,
  Isabelle's own session start rebuilt an outdated heap inside the gateway JVM (its `Session_Build`
  runs `Build.build` with `build_heap = true`), with no admission: measured on the code before the
  change, a session start of 8–9 s in place of 5–6 s, the image rebuilt during it. An outdated heap
  is now refused before the start, so that build runs only for a change made between the check and
  the start.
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

**What counts** (owner, 2026-11-26, decision 4: "a"): the prover's own records only. For a prover
that lives: Poly/ML's own "Run out of store" / "Failed to recover" line on the prover's stderr
since the call began (read in the JVM). For a prover found dead, the judge of §8 decides, from the
prover's whole life and Isabelle's record of its end. No message text decides it: an error whose text says "Out of memory", an
`Interrupt`, or `exception Size raised` is an ordinary failed call with Isabelle's error (`retry:
change_input`). The read of Poly/ML's record has three outcomes: a line, no line, or unreadable
(the read failed or reached its bound, or every read worker was held); unreadable is said so in the
answer's `note` (no memory word, and no "not memory" either). For a big-step build: only the
build tool's own exit by signal 9, judged by the kill rule below. A build that reaches its own heap
cap is a failed build (200, `retry: change_input`), not a memory error.

*Why the records only:* a message's text is what the client's own text can print (a goal, a
`writeln`, an `error` in ML), and an `Interrupt` has many causes; Poly/ML's out-of-store line and
Isabelle's return code are written by the runtime and the prover's host, never by the text.

**The kill rule, one for the sessions and big-step** (owner, 2026-11-26, decision 1, for a
session's prover; 2026-11-27, the big-step kill rule (a) and sheet 2.6 (a), for a build): a kill by
signal 9 is a memory error only when the container's OOM-kill count (the cgroup's
`memory.events`, `oom_kill`; `MemoryMonitor.oom_kills`) rose while the work ran. Otherwise it is a
kill whose sender the server cannot tell: `killed_by: signal_9`, `memory_cause: unknown`, and the
words "… was killed by signal 9; the kernel recorded no OOM kill in this container …, so the server
cannot tell who sent it (the kernel's OOM killer, an operator, another program)", or, where no count
can be compared, that the server has no reading to compare (`prover_judge.kill_words`). The window
is the work's own:
- *a session's prover:* from its last sighting alive to its end (§8, the judge's step 3);
- *a big-step build* (`server/app/memory/build_memory.py`): the count is read when the build's
  process starts and when it ends, and the kill is the build tool's own exit code, 137 (or −9, as
  Python reports a signal). Big-step's build tool is the component's `ips_process_theories`
  (Isabelle's `process_theories`, round 7b), which exits with its build's return code, the largest
  return code of its sessions, and a session whose prover was killed keeps 137 (checked live, before
  and after the switch to `process_theories`: a looping build whose prover was killed by hand
  answered with the build's exit by signal 9). A build killed while the
  count rose answers 503 `memory_pressure` (`state: unchanged`, `retry: unknown`, `memory_scope:
  container`); one killed while it did not rise, or with no count to compare, answers 503
  `build_killed` (`state: unchanged`, `retry: unknown`, `killed_by: signal_9`, `memory_cause:
  unknown`): no verdict on the text, and no memory error. No build log is read, neither its text
  nor Isabelle's build log database, whose record of the session's return code repeats the exit
  code (and which `process_theories` deletes with its private folder).

The known limits are the sessions' (§8): the count is container-wide, so a rise names the
container, not the build or the prover; and a native install without its own cgroup has no count,
so every kill there is told as one whose sender the server cannot tell (`build_killed` for a build).

*Why:* Kubernetes, Docker and systemd keep the exit code and the memory cause as two fields, and
set the memory cause only from a memory record; exit code 137 alone never sets it (§8, the kill
rule). One rule for both keeps a build's kill and a session's kill in the same words and fields.

**Rule** (owner, 2026-11-25, sub-decision ①: "a", which revises round 2 decision 1's server-wide
part; `server/app/memory/memory_error.py`): the failing call is undone in its own operation (a
step rolled back, a load's document reset; a dead prover's session is discarded, §8) and answers 503
`memory_pressure` with `state`, `retry: unknown`, `memory_scope` (`prover_cap`: this prover reached
its own limit while the server had room, the same text fails again; `container`: the server was
short, at critical or after the kernel's OOM killer acted; `unknown`), the prover's last heap and
RSS readings with their ages, and `check`. A gateway's end is a 404 on every route (§8); a fill
job's body also carries `memory_scope`, and there it can be `gateway` (the job's gateway ran out of
memory). **That call only:** no other session is marked, no fill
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
the reason of a failure." (Its rule that a prover killed by signal 9 is a memory error is replaced
by decision 1, the kill rule below.)

- **A prover's death** (the prover-death round, owner, 2026-11-26, decisions 0–5;
  `server/app/memory/`: `memory_hooks.py` detects, `prover_records.py` reads, `prover_judge.py`
  decides; the pool's `discard_dead`, `server/app/sessions/session_manager.py`, ends the
  session). The common procedure of supervisors and worker pools: one record per worker, decided
  once, and every path answers from it.
  - **Detection** stays right around each backend call, in the operation's thread
    (`run_with_memory_hooks`), so a death is found before any undo or reset in the route: before
    the call (the pid known and its process gone: the call is skipped), when the call raised, and
    after it (`/proc/<pid>/stat` by pid and start time, one read; while the pid is unknown,
    Isabelle's session phase).
    Every route that reaches the prover is hooked, the 13 read routes included (owner, decision 5,
    "all 13": state, subgoals, local and global facts, diagnostic, command at line, goals, hover,
    definition, `sledgehammer_at`, checkpoint save, restore, rollback): on them the check reads
    `/proc` only, with no heap read and no Py4J call while the prover lives. The sweep finds the
    deaths of sessions with no call (§11). The gateway is asked first: when its JVM process has
    exited, every session on it ended with it, and the record is the gateway's end, not the
    prover's own.
  - **The record**, read once per death and kept on the session (`ProverEndState.record`; the
    first read wins): Isabelle's record of how the prover ended first, the return code of its
    `Terminated` phase and Isabelle's words for it (the JVM waits up to 3 s for that phase); then
    Poly/ML's out-of-store lines since the prover started (a time the server stamps at its start
    and at each reset). When the code is 1, Poly/ML's own exit code, and no exit line is there
    yet, the lines are read once more after 0.5 s: Isabelle delivers the last stderr lines on its
    dispatcher thread after the phase is set (as containerd reads its OOM record again after the
    exit). And the cgroup's OOM-kill count now, against its count when the prover was last seen
    alive (at the session's start, each hooked call's start and end, each sweep). A sighting
    reads the count first, then `/proc`, and counts only a prover the kernel does not record as
    dying (`procfs.proc_running`: one read of its `stat` for the state, `PF_EXITING` and the start
    time, then `SigPnd` and `ShdPnd` of its `status`; not state `Z` or `X`, no `PF_EXITING`, no
    SIGKILL pending); only a sighting sets that baseline, so a call's start with
    the pid unknown sets none (the kernel raises the count before it queues its SIGKILL, and a
    killed prover stays listed while it exits). The judge's
    verdict for the call that found the end is kept beside the record
    (`ProverEndState.verdict`), and the discard tells the next call that verdict: one judgment
    per death.
  - **The judge** (one pure function): (1) the gateway's end: a 404 that names it (below); (2)
    Poly/ML's memory exit "Failed to recover - exiting" anywhere in the prover's life, as Poly/ML
    records it, followed by its own exit code 1 (or by an end Isabelle could not read), or an
    out-of-store line printed during the call: a memory death; (3) return code 137 (killed by
    signal 9): a memory death only when the OOM-kill count rose since the prover was last seen
    alive (scope `container`, `memory_cause: kernel_oom_kill`); else a death with
    `killed_by: signal_9`, `memory_cause: unknown` and the words "the prover was killed by signal
    9; the kernel recorded no OOM kill in this container since it was last seen alive, so the
    server cannot tell who sent it (the kernel's OOM killer, an operator, another program)" (or,
    where no count can be compared, that the server has no reading to compare); (4) the record
    unreadable: a death, and the answer says the server cannot tell whether it was memory
    (`memory_record: unreadable`); (5) any other code: a death, with Isabelle's words for it
    (`Process_Result.RC`: 1 error, 2 failure, 130 interrupt, …).
  - **The kill rule** (owner, decision 1: "Take the common procedure"). *Why:* Kubernetes, Docker
    and systemd keep the exit code and the memory cause as two fields, and set the memory cause
    only from a memory record (the cgroup's counter, the supervisor's own kill); exit code 137
    alone never sets it. The kernel's `oom_kill` count is the one such record the server can read
    (the kernel log is closed in a container). It replaces decision 2b's "a prover killed by
    signal 9 is a memory error". The count is compared with the prover's last sighting alive, not
    the call's start, since the kernel's usual victim (the `oom_score_adj` ranking, §9) is an idle
    session, killed between calls.
  - **The life window and its switch-back** (owner, decision 2: "Lets try over the prover's
    life, but if it continues to produce holes, then we have to switch back to safer approach";
    and Q1 of the fixes round, 2026-11-26: "keep stricter life window"). Poly/ML's memory exit
    "Failed to recover - exiting" anywhere in a dead prover's life makes its death a memory death
    only when it is followed by Poly/ML's own exit code 1, or by an end Isabelle could not read;
    so a kept run that died between calls is told as memory, and exit words followed by a kill
    are not. The living memory error keeps "since the call began" (§7). The life window's first
    hole, found and closed by the code-1 rule: forged Poly/ML words (permissive ML), then a kill.
    *Switch-back rule:* if a review, attack or live check finds another wrong verdict from the
    life window (a memory death the prover did not have, or a death it hides or misnames), set
    `prover_judge.DEAD_PROVER_WINDOW = "call"` (only lines since the call began), record the
    finding and tell the owner.
  - **Three answer shapes**, by kind, never by path: a memory death is 503 `memory_pressure`
    (`state: discarded`, `retry: unknown`, `memory_scope`, the facts); another death is a 200
    with `error_kind: prover_died` on the three routes that report a failed run in their result
    (step, chunk, document load), else 404 `session_gone`; both `state: discarded`,
    `retry: new_session`. Every answer of a death and the next call's 404 carry the judge's
    fields: `killed_by` (the session's own prover, from its record's return code: 137 is
    `signal_9`, also when Poly/ML's line of the call makes the death a memory death),
    `gateway_killed_by` (the gateway JVM),
    `memory_cause` (`poly_ml_out_of_store`, `kernel_oom_kill`, `gateway_out_of_memory`, or
    `unknown`: the server cannot tell whether memory caused the end, as for a kill whose sender it
    cannot tell or a reset's new prover that did not start), `memory_record` and `call_ran`
    (false when the prover had ended before the call ran: the answer says so and names no text
    of the call). A death 200 says no check of the text ran: its `used_sorry`, `oracles` and
    `failed_proofs` are null. The theory entry, the fill POST and the tip Sledgehammer answer the
    same shapes.
  - **The gateway** (owner, decision 3: "scope gateway"). A gateway JVM thread that dies of
    `OutOfMemoryError` marks the gateway dead (`ISABELLE_GATEWAY_FATAL_ON_OOM`, on by default);
    the server replaces a dead gateway and every session on it ends, leased ones included (owner,
    decision B-22). Each session's end is judged as the gateway's: its 404 says the cause the
    server saw (the JVM ran out of memory, with its own line; it did not answer the liveness
    probe; it answered false; its process exited with code N; a kill by signal 9 worded by the
    kill rule) and carries `gateway_killed_by: signal_9` for a kill. After the gateway's memory
    end (the JVM's own out-of-memory record, or its kill with the OOM-kill count risen since the
    session's last sighting) a fill job on it ends `stopped_by: memory_error`,
    `memory_scope: gateway`; any other gateway end ends it `session_lost`. A call or a fill step
    that meets the exited gateway before the sweep (its Py4J call fails) is told the gateway's end
    too. A call whose session the server had already ended while it ran (the gateway's
    replacement, or a discard by another path) answers that end, the 404 every later call gets,
    whatever branch of the hooks found it (`memory_hooks.ended`), with its own `call_ran`: a call
    that ran says `call_ran: true` and that its result was lost with the session, never "nothing
    was done" (its text may be what used the memory).
  - **A reset whose new prover did not start** (a whole-document load, the fill POST's load and
    the fill job's reloads reset first, inside the hooks, unless the backend is pristine: no call
    that may change the document reached it since its prover started, so no reset runs and its
    prover stays the one the hooks watch): the reset stopped the old prover and
    the JVM failed to start the new one, so no prover runs. It is that prover's death, judged by
    the one judge: `prover_died` (200 on a document load, else 404), "the reset's new prover did
    not start", with Isabelle's line, `memory_cause: unknown`, `state: discarded`,
    `retry: new_session`. Isabelle records return code 127 for a prover that ends before its
    start completes, not its exit, so the server cannot tell why; when the cgroup's OOM-kill count
    rose during the call the words say so, as a fact, never as a memory error. The record is built
    with no wire call (the wire still names the old, stopped prover); the gateway is asked first.
  - **The fill job.** Its own prover's death stops it (`stopped_by: memory_error` for a memory
    death, else `session_lost`), marked where the discard reads the job's record
    (`sessions/reap.py`); a helper whose prover dies in a step stops it too; a helper that dies in
    its own load is dropped, and the job goes on (`stopped_by` stays null when it ends by itself).
  The next call's 404 `session_gone` gives the same cause and fields.
- **The fill loads' facts** (owner, decision 4: "fields"). A fill load that timed out carries
  `memory_state`, `heap_mb` and `probe_age_s` as fields: the fill POST's answer (with `state` and
  `retry: larger_timeout`), `final_check`, and `split_end` (the split pass's end: its cause, its
  reason, the facts); `memory_record: "unreadable"` when Poly/ML's record could not be read.
- **A server-built theory header that failed** (the theory entry with `imports`, and a document
  load with `imports`): one answer for both (`routes/execution.header_answer`). Poly/ML's
  out-of-store line since the call began: 503 `memory_pressure` (§7); the header step's own
  timeout: 504 `header_timed_out`, `retry: larger_timeout`, with the memory facts (the step's
  `timed_out` flag decides it, never its text); else Isabelle's refusal, 422 `header_failed`,
  `retry: change_input`, and an unreadable Poly/ML record is said so. `state` is `rolled_back`
  for the entry (`unchanged` for a refusal) and `reset` for the load, which reset the document
  before its header.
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
  while its OOM-kill count rises is a memory death too (`memory_error`); a gateway that runs out
  of memory names it in the job's record; a load slowed until its budget runs out says the tier
  and the heap as fields.
- **Kept-run bound.** A run kept by an incremental `PUT …/document` that outlives
  `ISABELLE_KEEP_MAX_S` is stopped by a reset of that session's document, leased or not (owner,
  decision B-23).
- **Known limits.** This is the one list (CLAUDE.md points here). The stopping rule: a rare or
  platform-hidden case is written down here, and nothing is built for it.
  - **The wait of a reset or create whose new prover dies while it loads its theories.** Isabelle's
    `use_theories` watches no phase: it ends the wait only by its own watchdog, 600 s after the
    last status change (`headless_watchdog_timeout`). The reset then reports success with a dead
    prover, and the load's own check tells the judged death, after about 609 s. This races the
    server's budget for the reset (`ISABELLE_TIMEOUT_SESSION_CREATE` + grace, 610 s): when that
    runs out first, the call answers `session_poisoned` (`discarded`, `new_session`). A create
    waits the same way and holds the create turn meanwhile. The owner, 2026-11-26: "if it turn
    out to be not rare we can still fix it later". To see whether it is rare, look in the server
    log for `load_document finished … execution_time=6xx` followed by "prover died", or a reset or
    create that waits about 600 s. The fix would tie Isabelle's own `progress.stopped` to the
    session's end in IPS's Scala.
  - **A prover killed before its start-up handshake** (the usual case of a reset's new prover
    killed while it starts): Isabelle records "Session startup failed" with return code 127, not
    the prover's exit, and does not expose the real code. The answer is the reset's start failure
    above, `memory_cause: unknown`, with the OOM-kill count's rise said as a fact.
  - **The resets outside the memory hooks** answer their start failure as `session_poisoned`
    ("state unknown"; `state` and `retry` are right): the new lease's owed reset (before the
    hooked call), and the fill split pass's undo and strict resets. The sweep's kept-run reset
    gets the JVM's error, logs it and keeps the session (by reading, its next death scan reads
    the old prover's record).
  - **A sighting inside the kernel's kill.** A sighting whose count read falls after the kernel
    raised the OOM-kill count and whose `/proc` reads fall before the kernel queued its SIGKILL
    (two adjacent statements of the kernel's kill, microseconds) takes the risen count, and that
    death is told as a kill the kernel did not count. A prover whose leader thread is a zombie
    while its other threads run, or a `/proc` with no `SigPnd`/`ShdPnd`, gives no sighting: the
    window stays at the last sighting (wider, never narrower). A call that ends while its prover
    is dying answers as a living call, and the next call tells the death.
  - **A read-only route during the gateway's replacement.** A read in flight while the server
    replaces the gateway (its JVM still running) answers `session_poisoned` (state unknown); the
    next call's 404 names the gateway.
  - **The pid not known yet.** A session whose pid is not known (after every reset, until the
    next hooked call that is not a read, or the sweep, reads it): the snapshot reads (command at
    line, goals, hover, definition, the checkpoints, rollback) answer the dead prover's last
    snapshot (200) until the sweep finds the death through the pid Scala kept (at most one sweep
    interval); until then the state and subgoal reads answer 502 `backend_error` with Scala's
    timeout text, and the diagnostic a timed-out 200 whose `retry: larger_timeout` is false in
    that window.
  - **Poly/ML's exit cut short by a kill.** Poly/ML's memory exit words followed by a kill by
    signal 9 with no OOM-kill count rise (an operator, or a kernel whose count cannot be read) is
    no memory exit (Poly/ML's own ends with code 1): a death, `memory_cause: unknown`. The "since
    the call began" window would miss it too.
  - **Two sessions, one gateway kill.** Each session's end is judged against its own last
    sighting, so two sessions on one killed gateway can read the kill differently (one sighted
    after the count rose, one before).
  - **A create killed while it starts** holds the create turn until its wait ends (above), and the
    sweep's own kept-run reset of a dead prover stalls that sweep the same way.
  - a kept run whose prover dies between calls is answered from the lines since that prover
    started, but cannot be checked live: Isabelle hides process exit from Isabelle/ML;
  - the routes that read only the server's own records or the JVM's document model (`GET` the
    session, `source`, `history`, `stats`, `last_report`) answer them until the next call that
    reaches the prover, or the sweep (so a dead session's `source` text is not lost);
  - a gateway JVM out of memory but still running, with a call in flight: that call answers
    `session_poisoned` (state unknown) until the gateway is replaced;
  - a chunk whose prover printed Poly/ML's line, lived, and whose rollback then failed answers
    `session_poisoned`; the memory line is not named; a memory error whose undoing reset does not
    start its new prover loses Poly/ML's line the same way;
  - a step that returns between Poly/ML's "Run out of store" and its exit gets the living memory
    error (503 `rolled_back`: the prover lived when it answered), and the next call is told the
    death; both answers are true at their time;
  - who sent a signal 9 the kernel did not count: the container cannot tell, and the answer says
    so; the OOM-kill count is container-wide, so a rise names the container, not the prover;
  - the prover's start is the server's stamp, a little after the real start: a line printed in
    that gap is not part of its life (a prover is not out of store while it starts);
  - three OOM-count windows: the living memory error compares with the last facts the server
    read, a death with the prover's last sighting alive (above), a big-step build with the
    build's own start (§7);
  - a big-step build whose prover was killed while the build tool itself ended another way (by
    reading, it exits with the largest return code of its sessions, so this needs a failure of
    the tool's own) is a failed build with its own `retry`: Isabelle's build log database, which
    would record the session's 137, is not read, and `process_theories` deletes it (§7);
  - **the permissive mode's forged Poly/ML words**: a theory's own ML can print Poly/ML's words on
    its prover's stderr (where a theory can forge its verdict anyway): a line printed in the call
    reads as that call's memory error, and printed exit words read as a memory death when the
    prover then exits with code 1; followed by a kill they are no memory exit (Poly/ML's own ends
    with code 1). The strict mode refuses ML.
  A big-step build follows the same kill rule over the build's own window: exit 137 or −9 while
  the OOM-kill count rose is 503 `memory_pressure`, otherwise 503 `build_killed` (§7).

## 9. Kernel ranking

On Linux the server writes `oom_score_adj` on its own child processes, so the kernel's OOM killer
follows the same order as the relief: solvers 1000, builds 900, sessions with no lease 800, leased
idle 500, leased with a running operation 300. It never writes the server or the gateway JVM, and
only the server's descendants (psutil's parent chain from the pid reaches the server); each process
is known by its pid and start time (`/proc/<pid>/stat`), so a reused pid is a new process. The
sweep finds the gateway's provers that no session knows yet (800) and its solvers (1000) in one
walk of the process table, the solvers' sampler (§2) the same. Where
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
`ISABELLE_MEMORY_WARNING_SWEEP_INTERVAL_S` (10 s) at `warning` or `critical`, in this order: a
dead gateway first (it is replaced, every session on it told the gateway's end, and the sweep
stops there); read every session's pid, heap and RSS and discard a session whose prover died (a
sighting of each living one, §8), so a dead prover is never reaped as idle nor reset as a kept
run; close sessions idle past `ISABELLE_IDLE_TIMEOUT` (no lease) or leased but unused past
`ISABELLE_MAX_LEASE_AGE` (a fill job on such a session ends with it, `stopped_by: reap`); discard
poisoned sessions; reset runs kept past `ISABELLE_KEEP_MAX_S`; rank the processes for the kernel
(§9); read the tier; at critical, the relief (§5); stop any prover no session owns.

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
  advice; `container`: it may work once memory frees, read the memory tool first; `gateway`: every
  session on the gateway ended; `unknown`) and passes `heap_mb`, `rss_mb`, `probe_age_s` and
  `check` (the MCP's own memory tool) through.
- **A prover's death** (§8), on all three shapes (the memory 503, the 200 `prover_died`, the 404
  `session_gone`): the MCP passes the judge's fields through and words them, never the text. A
  bare kill by signal 9 gets no line that claims memory ("the server cannot tell who sent the
  signal, nor whether memory was the cause"); `kernel_oom_kill` says the count is container-wide;
  a kill after Poly/ML's line (`killed_by: signal_9`, `memory_cause: poly_ml_out_of_store`) says
  the prover printed its out-of-store record during the call that found its end;
  `call_ran: false` says the call's own text never ran, and a memory death found before the call
  ran keeps its scope's advice, said of the text the prover ran then (`prover_cap`: that text
  fails again the same way, change or split it; the usual case is a kept run of the same file).
  `memory_cause: unknown` with no kill (a reset's new prover that did not start) says the server
  cannot tell whether memory caused the end, and claims no kill and no sender. A scratch call's
  404 words the end's fields; it says "nothing ran" only when the call did not run.
- **A killed build** (§7, 503 `build_killed`): the fields pass through and are said of the build,
  which holds no session (`memory_facts.BUILD_KILLED_TEXT`, `memory_advice.BUILD_STATE_TEXT`):
  killed by signal 9, nothing verified or kept, no verdict on the text, the sender unknown, no
  memory claimed, and whether to call again is the caller's (`retry: unknown`, the MCP's own
  memory tool named). Neither MCP server sends a big-step build today; the words are there for
  an answer that reaches them.
- **The fill tools' fields** (LSP). The tool result passes every field the server sends, except a
  named set it leaves out or reshapes (`fill_advice.HIDDEN`: `current`, an index; `results`,
  whose rows lose their command index), as an HTTP intermediary forwards what it does not
  recognise (RFC 9110 §5.1); the contract test reads bodies the server builds (a finished job, a
  404, a timed-out POST). The new fields are worded: a job ended by the gateway's memory end
  (`memory_scope: gateway`), a job's `prover_cap` and `container` scopes as the job's own work
  (`fill_advice.JOB_SCOPE_TEXT`; a step on one sorry, or a load of the whole text when
  `split_end.cause` or `final_check` says so; never "this call", since a status poll ran
  nothing), a split pass whose reload timed out at critical memory
  (`split_end`), a fill POST whose load timed out (`state`, `retry: larger_timeout`, the memory
  facts): the load timed out after the tool's fixed budget (`ISABELLE_MCP_LSP_LOAD_TIMEOUT`,
  120 s), which the tool cannot raise, so the agent can shorten or split the file or ask whoever
  runs the MCP server to raise the setting (owner, 2026-11-26, D4: wording only). A status poll's
  or a cancel's 404 `session_gone` passes the 404's own fields (`contract_answer`) with one advice
  source: the job's lines, the end's fields in words with no `call_ran` words (a poll is not the
  call that ran), then one line that the session ended. The stepwise batch item passes the
  chunk's fields the same way and words a dead prover's fields. The LSP's load tools
  (`isabelle_open`, `isabelle_sync`, `isabelle_diagnostic_messages`, `isabelle_multi_attempt`,
  `isabelle_run_code`) pass every field of the load's answer the server set but `report`
  (`app.LOAD_HIDDEN`; each tool reshapes it), so the timeout facts and a dead prover's fields
  reach the agent with no list of their names; the contract test reads the server's load model.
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
  one line when `memory_state` is critical (a slow run can be memory pressure, not the text), also
  on an error answer such as the 504 `header_timed_out` (`contract_answer`); the call is not
  repeated. The fill tools' critical line offers no larger timeout: the tool cannot raise it.
- **The idle release** (`ISABELLE_MCP_IDLE_RELEASE_S`, `ISABELLE_MCP_LSP_IDLE_RELEASE_S`) is off by
  default; set, it releases a connection with no tool call for that long, as when its MCP session
  ends.
