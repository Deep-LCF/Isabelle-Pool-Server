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

---

## Table of Contents

- [Memory Management / Session Closing](#memory-management--session-closing) — the close call chain and Bugs 1–5
  - [Bug 1: Race Condition in `ThreadedBackend.close()` — RESOLVED](#bug-1-race-condition-in-threadedbackendclose--resolved)
  - [Bug 2: Join Timeout Too Short — RESOLVED](#bug-2-join-timeout-too-short--resolved)
  - [Bug 3: Leased Sessions Never Idle-Evicted — RESOLVED](#bug-3-leased-sessions-never-idle-evicted--resolved)
  - [Bug 4: TOCTOU on `in_use` Check — RESOLVED](#bug-4-toctou-on-in_use-check--resolved)
  - [Bug 5: Isabelle Processes Persist After Close — RESOLVED (not reproducible)](#bug-5-isabelle-processes-persist-after-close--resolved-not-reproducible)
- [Bug 6: Gateway OOM Under Concurrent Sledgehammer — RESOLVED](#bug-6-gateway-oom-under-concurrent-sledgehammer--resolved)
- [Bug 7: Stale `isabelle_user_data` Volume Shadows Component Registration After Image Rebuild — RESOLVED](#bug-7-stale-isabelle_user_data-volume-shadows-component-registration-after-image-rebuild--resolved)
- [Bug 8: `close()` Rejects Its Own `exit` Job — Sessions Never Torn Down — RESOLVED](#bug-8-close-rejects-its-own-exit-job--sessions-never-torn-down--resolved)
- [Bug 9: Gateway JVM `Event_Timer` Cancelled — Server Wedges, Recovery Blind — RESOLVED](#bug-9-gateway-jvm-event_timer-cancelled--server-wedges-recovery-blind--resolved)
- [Bug 10: `GET /api/v1/sessions` Leaks `lease_id`s — Destroy Authorization Bypassable — RESOLVED](#bug-10-get-apiv1sessions-leaks-lease_ids--destroy-authorization-bypassable--resolved)
- [Bug 11: `ISABELLE_SCALA_JAVA_OPTIONS` Is Dead Config — JVM Options Never Reach the Gateway — RESOLVED](#bug-11-isabelle_scala_java_options-is-dead-config--jvm-options-never-reach-the-gateway--resolved)
- [Bug 12: Unauthenticated ML Execution Through Every Text Endpoint — RESOLVED](#bug-12-unauthenticated-ml-execution-through-every-text-endpoint--resolved)
- [Bug 13: Heap-Pool Path Traversal and Unauthenticated Destructive Heap Endpoints — RESOLVED](#bug-13-heap-pool-path-traversal-and-unauthenticated-destructive-heap-endpoints--resolved)
- [Bug 14: State Probes Leaked `ML_val` Into the Document — RESOLVED (by design change)](#bug-14-state-probes-leaked-ml_val-into-the-document--resolved-by-design-change)
- [Bug 15: Unbounded Settle Waits Wedge the Session Worker — RESOLVED](#bug-15-unbounded-settle-waits-wedge-the-session-worker--resolved)
- [Bug 16: Idle-Cleanup Sweep Blocked the Event Loop — RESOLVED](#bug-16-idle-cleanup-sweep-blocked-the-event-loop--resolved)
- [Bug 17: LSP MCP Scratch-Slot Leak Hung `multi_attempt` / `run_code` for the Rest of a Run — RESOLVED](#bug-17-lsp-mcp-scratch-slot-leak-hung-multi_attempt--run_code-for-the-rest-of-a-run--resolved)
- [Bug 18: Diff-to-Edit Offsets Corrupted the Document on Incremental Sync and Checkpoint Restore — RESOLVED](#bug-18-diff-to-edit-offsets-corrupted-the-document-on-incremental-sync-and-checkpoint-restore--resolved)
- [Bug 19: A Bogus File Path Pinned a Leased Session in the LSP MCP — RESOLVED](#bug-19-a-bogus-file-path-pinned-a-leased-session-in-the-lsp-mcp--resolved)
- [Bug 20: Concurrent First Calls on One File Created Two Sessions and Released One Mid-Use — RESOLVED](#bug-20-concurrent-first-calls-on-one-file-created-two-sessions-and-released-one-mid-use--resolved)
- [Bug 21: LSP File Bindings Reused Dirty Sessions — RESOLVED](#bug-21-lsp-file-bindings-reused-dirty-sessions--resolved)
- [Bug 22: Checkpoint Restore Reported Success for Unknown or Invalidated Ids — RESOLVED](#bug-22-checkpoint-restore-reported-success-for-unknown-or-invalidated-ids--resolved)
- [Bug 23: Theory-Name Injection Through `enter_theory` and the Theory-Name Fields — RESOLVED](#bug-23-theory-name-injection-through-enter_theory-and-the-theory-name-fields--resolved)
- [Bug 24: Thirteen LSP MCP Tools Shipped With an Empty Description — RESOLVED](#bug-24-thirteen-lsp-mcp-tools-shipped-with-an-empty-description--resolved)
- [Bug 25: `enter_theory` Accepted Imports Outside the Session's Context — RESOLVED](#bug-25-enter_theory-accepted-imports-outside-the-sessions-context--resolved)
- [Bug 26: A Session Sorted Its Imports, So a Short Name Could Mean Another Constant — RESOLVED](#bug-26-a-session-sorted-its-imports-so-a-short-name-could-mean-another-constant--resolved)
- [Bug 27: The ReplBackend Protocol Missed Two Methods, and Four Call Paths Were Untyped — RESOLVED](#bug-27-the-replbackend-protocol-missed-two-methods-and-four-call-paths-were-untyped--resolved)
- [Bug 28: Provers Outlived Their Sessions — Close, Abandoned Creations, Stop Order, Process Groups — RESOLVED](#bug-28-provers-outlived-their-sessions--close-abandoned-creations-stop-order-process-groups--resolved)
- [Bug 29: Any Local Account Could Call the Py4J Gateway — RESOLVED (token half)](#bug-29-any-local-account-could-call-the-py4j-gateway--resolved-token-half)
- [Bug 30: The Server Account's Isabelle Preferences Reached Every Session and Build — RESOLVED](#bug-30-the-server-accounts-isabelle-preferences-reached-every-session-and-build--resolved)
- [Bug 31: A Chunk Was Kept While Its Report Said Error — RESOLVED](#bug-31-a-chunk-was-kept-while-its-report-said-error--resolved)
- [Bug 32: Waits Outlived Their Budgets, and a Reset Session Was Taken for Dead — RESOLVED](#bug-32-waits-outlived-their-budgets-and-a-reset-session-was-taken-for-dead--resolved)
- [Bug 33: A Warning Failed Every Later Step, and Steps Printed Other Commands' Output — RESOLVED](#bug-33-a-warning-failed-every-later-step-and-steps-printed-other-commands-output--resolved)
- [Bug 34: Sledgehammer's Own Outcome Was Discarded — RESOLVED](#bug-34-sledgehammers-own-outcome-was-discarded--resolved)
- [Bug 35: Reports and Queries Left Out What They Knew — RESOLVED](#bug-35-reports-and-queries-left-out-what-they-knew--resolved)
- [Bug 36: Document Loads Emptied the Session Before They Validated — RESOLVED](#bug-36-document-loads-emptied-the-session-before-they-validated--resolved)
- [Bug 37: Two Fill Jobs Ran on One Session — RESOLVED](#bug-37-two-fill-jobs-ran-on-one-session--resolved)
- [Bug 38: A Run Kept by an Incremental Document Load Had No Bound — RESOLVED](#bug-38-a-run-kept-by-an-incremental-document-load-had-no-bound--resolved)
- [Bug 39: Two Requests on One Session Interleaved Call by Call — RESOLVED](#bug-39-two-requests-on-one-session-interleaved-call-by-call--resolved)
- [Bug 40: The Strict Guard Missed Quoted, Escaped and Antiquoted ML — RESOLVED](#bug-40-the-strict-guard-missed-quoted-escaped-and-antiquoted-ml--resolved)
- [Bug 41: Every Prover Saw the Server's Environment — RESOLVED](#bug-41-every-prover-saw-the-servers-environment--resolved)
- [Bug 42: Big-step Verified Cheats — RESOLVED](#bug-42-big-step-verified-cheats--resolved)
- [Bug 43: Small-step Reported Sorried and Laundered Proofs as Clean — RESOLVED](#bug-43-small-step-reported-sorried-and-laundered-proofs-as-clean--resolved)
- [Bug 44: The API Reached Beyond Its Users — RESOLVED](#bug-44-the-api-reached-beyond-its-users--resolved)
- [Bug 45: A Step Claimed Commands It Did Not Add, and a Block `end` Ended the Theory — RESOLVED](#bug-45-a-step-claimed-commands-it-did-not-add-and-a-block-end-ended-the-theory--resolved)
- [Bug 46: A Failed Sledgehammer Reconstruction Counted as Proved — RESOLVED](#bug-46-a-failed-sledgehammer-reconstruction-counted-as-proved--resolved)
- [Bug 47: Waits, Locks and Discards Around a Request — RESOLVED](#bug-47-waits-locks-and-discards-around-a-request--resolved)
- [Bug 48: Big-step Verified a Theory It Never Read — RESOLVED](#bug-48-big-step-verified-a-theory-it-never-read--resolved)
- [Bug 49: Strict Mode Still Passed Unproved Claims — RESOLVED](#bug-49-strict-mode-still-passed-unproved-claims--resolved)
- [Bug 50: Poisoned Sessions and Slot Waits — RESOLVED](#bug-50-poisoned-sessions-and-slot-waits--resolved)
- [Bug 51: The Admin Page, Probe Hosts, Waits and Cost — RESOLVED](#bug-51-the-admin-page-probe-hosts-waits-and-cost--resolved)
- [Bug 52: Strict Mode Answered Wrongly After the Fix Round — RESOLVED](#bug-52-strict-mode-answered-wrongly-after-the-fix-round--resolved)
- [Bug 53: Fill, Sweep, Waits and Shutdown Edge Cases — RESOLVED](#bug-53-fill-sweep-waits-and-shutdown-edge-cases--resolved)
- [Bug 54: A Step's Borrowed Flags and a Silent Fill Reset — RESOLVED](#bug-54-a-steps-borrowed-flags-and-a-silent-fill-reset--resolved)
- [Bug 55: Answers That Did Not Tell the Caller What Happened — RESOLVED](#bug-55-answers-that-did-not-tell-the-caller-what-happened--resolved)
- [Bug 56: The Merge Gate — Fill Splits, Evaluation, Deployment, Builds and Four Answers — RESOLVED](#bug-56-the-merge-gate--fill-splits-evaluation-deployment-builds-and-four-answers--resolved)
- [Bug 57: Isolation Between Clients, and Results That Were Wrong — OPEN](#bug-57-isolation-between-clients-and-results-that-were-wrong--open)
- [[To-do]Issue 1: How Isabelle do parallel](#to-doissue-1-how-isabelle-do-parallel)
- [Open Findings Tracker](#open-findings-tracker)
- [Summary of Changes](#summary-of-changes) (Bugs 1–6)
- [Agent Work Log (dated)](#agent-work-log-dated)

---

## Memory Management / Session Closing

The full close call chain (current code) is:

```
HTTP DELETE /sessions/{id}
  → asyncio.to_thread(session_manager.close_session(...))   [session_manager.py:497]
  → session.close()                                         [session.py:562]
  → threaded_backend.close()                                [threaded_backend.py:62]
  → submit(self._backend.exit) on the worker thread         [threaded_backend.py:64]
  → ReplBackend.exit()   ← Py4J call to Scala               [repl_backend.scala:157]
  → Repl_ML_Communication.clear_channel(channel_id)
  → session_manager_instance.shutdown()                     [session_manager.scala:400]
  → remove_session_async(...) per running session  +  Server_Utils.stop_server(...)
```

**Status summary (2026-10-17):** memory awareness landed on `Impl-memory-robustness` (research gaps G1–G9 of
`claude-work/2026-10-16-research-memory-mcp-awareness/REPORT.md`): the gate now reads `/proc/meminfo` on
native hosts (it read 0 — G7), builds are memory-gated with their own concurrency knob (G3), per-session
attribution from the ML side, request-path prover-death detection, structured 503 facts + `X-Memory-State`
+ `/api/v1/memory`, budget admission with reservations, size-aware eviction of unleased sessions, and the
MCP registry/advice/reminder layer (G4, G5). Bugs 1–6 are resolved in the current code. Bug 5 (Isabelle OS processes lingering after close) was re-checked on 2026-06-04 and is **not reproducible** — clean reaping verified for normal close and close-during-sledgehammer; the accumulation-to-OOM it described is explained by the now-fixed gateway-orphan-on-shutdown (`killpg`, internal working notes) and gateway-OOM-under-concurrency (Bug 6) issues. A narrow optional hardening item remains (force-kill fallback for a genuinely wedged ML process). See the [Agent Work Log](#agent-work-log-dated) for the dated history.

---

### Bug 1: Race Condition in `ThreadedBackend.close()` — RESOLVED

**File:** `server/app/services/threaded_backend.py`
**Severity:** High
**Status:** ✅ Resolved — current code matches the recommended fix.

#### Original root cause

The old `close()` called `self._backend.exit()` directly from the calling thread, bypassing the single-worker serialisation. Because the Py4J gateway uses one socket connection and the Scala `ReplBackend` is not thread-safe, that could collide with an in-flight job on the worker thread (`Py4JNetworkError` / corrupted Scala state).

#### Verification (current code)

`exit()` is now submitted through the job queue and awaited, so it is serialised after any pending job — exactly the recommended fix:

```python
def close(self) -> None:
    logger.info("closing threaded backend worker=%s", self._name)
    exit_fut = self.submit(self._backend.exit)   # queued, not called directly
    try:
        exit_fut.result(timeout=self.EXIT_TIMEOUT)
    except Exception:
        logger.exception("backend exit raised during close worker=%s", self._name)
    finally:
        self._stop.set()
        self._t.join(timeout=self.JOIN_TIMEOUT)
        logger.info("threaded backend closed worker=%s", self._name)
```

No further action needed.

---

### Bug 2: Join Timeout Too Short — RESOLVED

**File:** `server/app/services/threaded_backend.py`
**Severity:** High
**Status:** ✅ Resolved — timeouts are now configurable and generous.

#### Original root cause

The old code used `self._t.join(timeout=2.0)`. The Scala `shutdown()` (remove sessions, join async removals, stop the Isabelle server) routinely takes 5–30 s for any non-trivial theory, so the join timed out and `close()` returned while the worker (and Isabelle subprocess) was still alive.

#### Verification (current code)

The class reads its timeouts from config (`server/app/core/config.py`), defaulting to values long enough for the Scala shutdown:

```python
class ThreadedBackend:
    EXIT_TIMEOUT: float = Repl.BACKEND_EXIT_TIMEOUT   # ISABELLE_BACKEND_EXIT_TIMEOUT, default 60.0
    JOIN_TIMEOUT: float = Repl.BACKEND_JOIN_TIMEOUT   # ISABELLE_BACKEND_JOIN_TIMEOUT, default 5.0
    QUEUE_POLL_TIMEOUT: float = Repl.BACKEND_QUEUE_POLL  # default 0.1
```

`exit_fut.result(timeout=EXIT_TIMEOUT)` waits up to 60 s for the Scala shutdown, and the subsequent join is for a loop that has already stopped. No further action needed.

> Caveat: this guarantees the *Python* call waits for `exit()` to *return*. It does not by itself guarantee the Isabelle OS process actually died — see Bug 5.

---

### Bug 3: Leased Sessions Never Idle-Evicted — RESOLVED

**File:** `server/app/services/session_manager.py`, `cleanup_idle_sessions()`
**Severity:** Medium
**Status:** ✅ Resolved — current code force-evicts abandoned leased sessions older than `self.max_lease_age` (`Server.MAX_LEASE_AGE`, env `ISABELLE_MAX_LEASE_AGE`), exactly as in the fix below.

#### Original root cause

```python
async def cleanup_idle_sessions(self) -> None:
    while True:
        await asyncio.sleep(self.cleanup_interval)
        ...
        for sid, session in list(self._lru.items()):
            if session.leased:
                continue  # never evict a leased session   <-- unconditional
```

If a client acquires a lease and then disconnects (crash, network failure, killed process), the session is never reclaimed — a steady leak for ML training loops that lease many sessions. This is a likely contributor to pool exhaustion (`PoolExhausted` / HTTP 503 on `acquire`).

#### Fix

Force-close leases that have been idle longer than `idle_timeout * 2`. The helpers used below (`session.is_idle`, `session.last_activity`, `session.lease_id`, `session.status`, `close_session(require_lease=False)`) all exist in the current code.

```python
async def cleanup_idle_sessions(self) -> None:
    max_lease_age = self.idle_timeout * 2  # abandoned leases reclaimed after this

    while True:
        await asyncio.sleep(self.cleanup_interval)
        now = time.time()
        to_close: List[uuid.UUID] = []

        with self._lock:
            for sid, session in list(self._lru.items()):
                if session.status == SessionStatus.CLOSED:
                    continue
                if session.leased:
                    if session.is_idle(max_lease_age, now=now):
                        logger.warning(
                            "force-closing abandoned leased session "
                            "session_id=%s lease_id=%s idle_for=%.0fs",
                            sid, session.lease_id, now - session.last_activity,
                        )
                        to_close.append(sid)
                    continue
                if session.is_idle(self.idle_timeout, now=now):
                    to_close.append(sid)

        for sid in to_close:
            logger.info("closing idle session session_id=%s", sid)
            try:
                self.close_session(sid, require_lease=False)
            except Exception:
                logger.exception("failed to close idle session session_id=%s", sid)
```

Optionally make `max_lease_age` configurable via `ISABELLE_MAX_LEASE_AGE_SECONDS` in `server/app/core/config.py`.

> Note: also confirm `start_cleanup_task()` is actually invoked at startup — the cleanup coroutine only runs if `start_cleanup_task()` is called (e.g. from the FastAPI lifespan). If it is never started, *no* idle eviction happens at all (leased or not).

---

### Bug 4: TOCTOU on `in_use` Check — RESOLVED

**File:** `server/app/services/session_manager.py`, `close_session()`
**Severity:** Low
**Status:** ✅ Resolved — current code re-checks `in_use` after `pop()` and restores + raises `SessionBusyError` ("became busy between in_use check and pop"), as in the fix below.

#### Original root cause

```python
with self._lock:
    session = self._lru.get(sid)
    ...
    if session.in_use:
        raise SessionBusyError(...)
    self._lru.pop(sid, None)        # no re-check after pop
    if session.leased:
        session.release_lease()
```

`in_use` reads `_active_requests` under `_active_requests_lock`, not under `_lock`, so a concurrent handler could call `_acquire_request()` between the check and the `pop()`. The window is microseconds and unlikely in a single-server deployment, but it is a logical correctness issue.

#### Fix

Re-check `in_use` after `pop()`; if a request slipped through, restore the session and raise:

```python
with self._lock:
    session = self._lru.get(sid)
    if session is None:
        raise SessionNotFound(f"Session {sid} not found")
    if session.status == SessionStatus.CLOSED:
        raise SessionNotFound(f"Session {sid} is closed")
    if require_lease:
        session.require_lease(lease_id)
    if session.in_use:
        raise SessionBusyError(f"Session {sid} is busy and cannot be closed")
    self._lru.pop(sid, None)
    if session.in_use:                       # re-check after removing from LRU
        self._lru[sid] = session             # restore
        self._lru.move_to_end(sid)
        raise SessionBusyError(
            f"Session {sid} became busy between in_use check and pop"
        )
    if session.leased:
        session.release_lease()
```

Once `pop()` succeeds, no new `get_session()` can return this session, so no new `_acquire_request()` can start; only a request already past `get_session()` but not yet at `_acquire_request()` remains a (tiny) residual risk.

---

### Bug 5: Isabelle Processes Persist After Close — RESOLVED (not reproducible)

**Files:** `repl/src/main/scala/repl/session_manager.scala` (`shutdown`, `remove_session_async`), `repl/src/main/scala/repl/server_utils.scala` (`stop_server`, `stop_session`)
**Severity:** High (operational — causes OOM over time)
**Status:** ✅ Resolved — re-checked 2026-06-04 and **not reproducible** in current code; the accumulation-to-OOM symptom is explained by two *other* issues fixed since (gateway orphan on shutdown → `killpg`, internal working notes; gateway OOM under concurrency → Bug 6). Details in the internal working notes.

#### Verification (2026-06-04, container `isabelle-gym`)

Each `ReplBackend` owns its own Scala `Session_Manager` + Isabelle server, so a close
(`session.close() → ReplBackend.exit() → session_manager_instance.shutdown() → stop_server`)
tears down that backend's whole Isabelle server and its `poly` process. Measured:

- **Normal create → work → close:** poly 2 → 4 (after create) → **2 within ~2 s** of `DELETE`, stable.
- **Close WHILE sledgehammer runs (lead #3):** (poly, provers) = (2,0) baseline → (4,3) mid-run → **(2,0) within 1 s** of `DELETE`, stable for 20 s. The forked sledgehammer thread and its ATP subprocesses (`eprover`/`z3`/`cvc5`/`vampire`) are reaped together with the session.

**Residual (separate hardening, not the OOM symptom):** a session whose ML process is
*genuinely wedged* (a non-terminating tactic that ignores interrupts) may not respond to
`Server.exit`, and there is no OS-level force-kill fallback (`kill -9` on the tracked
server PID). Tracked as an optional follow-up below.

#### Original leads (investigated; symptom no longer present)

1. **Async removals may outrace server stop.** `Session_Manager.shutdown()` forks `remove_session_async` per running session, then joins `pending_removals`, then calls `Server_Utils.stop_server`. Each backend has its **own** `Session_Manager` and therefore its **own** Isabelle server process (`Server.init` in `start_server`). Confirm every `remove_session_async` future is actually in `pending_removals` before the join (it is added synchronously today) and that `stop_session` (`Server_Commands.Session_Stop`) returns a success `return_code` rather than erroring out silently.

2. **`Server.exit(name)` may not kill the OS process.** `stop_server` calls `Server.exit(server_info.name)`, which asks the Isabelle server to shut down over its socket. If the server process (or a child `poly`/ML process) is mid-computation or wedged, it may not terminate. Verify with `ps` inside the container before/after a close that the specific server PID actually exits.

3. **A forked sledgehammer thread can hold the ML process open.** The standalone sledgehammer channel forks an `Isabelle_Thread` (see internal working notes). If a session is closed while that thread is still running a prover, the ML process may refuse to exit until the thread (or its external ATP subprocesses) finishes. Reproduce by closing a session immediately after firing sledgehammer and checking for leftover prover/`poly` processes.

4. **No OS-level reaping.** There is no fallback that force-kills a server PID if graceful `Server.exit` fails. Consider tracking the spawned server PID and `kill`-ing it (and orphaned ATP children) as a last resort during `shutdown()`.

#### Optional follow-up (hardening only)

The poly-probe check above (internal working notes) confirmed normal and
sledgehammer-interrupt closes reap cleanly. The only remaining gap is a last-resort
**force-kill fallback** in `stop_server`/`shutdown` that `kill -9`s the tracked Isabelle
server PID (and orphaned ATP children) if graceful `Server.exit` does not return within a
timeout — to cover a genuinely wedged ML process. Low priority; not the OOM symptom.

**See also (2026-11-15):** REPL-17 (a close that never runs `exit()`) and REPL-21 (provers
in their own process groups outlive a killed JVM) are present-day paths that leave provers
running; the fork's reaping (decision D8) addresses both.

---

### Bug 6: Gateway OOM Under Concurrent Sledgehammer — RESOLVED

**Files:** `server/app/core/config.py`, `server/app/services/session_manager.py`, `server/app/api/v1/router.py`
**Severity:** High (operational — bricked the whole server)
**Status:** ✅ Resolved — fixed and verified 2026-06-04 (scaling notes in the internal working notes).

#### Root cause

Found by the sledgehammer scaling harness (internal working notes). At ~16 concurrent `sledgehammer` calls, the single shared Py4J **gateway JVM** was OOM-killed by the kernel:

```
scala: line 68: 15680 Killed   ".../java" -Xmx4g ... repl_backend_gateway.scala
py4j.java_gateway: An error occurred while trying to connect to the Java server (127.0.0.1:39143)
```

Each `sledgehammer` is itself a multi-prover parallel job (balloons its `poly` heap + forks several ATP processes). A burst of them spikes memory; the OOM killer takes the gateway JVM; and because there was **no gateway recovery**, every subsequent request returned HTTP 500 — the server stayed bricked until manual restart. The Python cgroup admission gate (Bug-fix from 2026-06-03, see Work Log) did not prevent this: it gates memory at session-*create* time, but the spike is from *running* a heavy op on already-admitted idle sessions.

#### Fix (two parts)

1. **Concurrency semaphore** — bound in-flight sledgehammers server-wide.
   - `config.py`: `Server.MAX_CONCURRENT_SLEDGEHAMMER` (env `ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER`, default `~cores/8`, i.e. 4 on a 32-core box — tracks the empirical throughput knee).
   - `session_manager.py`: `self.sledgehammer_sem = asyncio.Semaphore(...)`.
   - `router.py`: the sledgehammer endpoint runs under `async with session_manager.sledgehammer_sem:`; excess requests queue (backpressure) instead of oversubscribing.
2. **Gateway health-check + auto-restart** — `session_manager.py`:
   - `gateway_alive()` (via `ReplBackendGatewayProcess.has_terminated()`).
   - `_ensure_gateway()` now detects a dead gateway and calls `_recover_gateway_locked()` — purges the now-invalid sessions and rebuilds the gateway — so the next request recovers instead of 500-ing.
   - the background cleanup loop also recovers a dead gateway proactively.
   - `GET /` reports `gateway_alive` (status `degraded` when false) and `max_concurrent_sledgehammer`.

#### Verification (2026-06-04, container `isabelle-gym`, 32 cores)

- **Semaphore:** re-running the harness at W=16 (which previously OOM-killed the gateway) now completes **32/32** with memory flat at ~3.2 GB; no 500s, isolation still PASS.
- **Auto-restart:** the gateway-recovery script (internal working notes) SIGKILLs the gateway process group → `GET /` shows `status=degraded, gateway_alive=false` → `POST /sessions` returns **200** (auto-recovered) → `GET /` shows `status=healthy, gateway_alive=true`. Previously this was 500-forever.

### Bug 7: Stale `isabelle_user_data` Volume Shadows Component Registration After Image Rebuild — RESOLVED

**Files:** `Dockerfile`, `docker-compose.yml`, `repl/Admin/init`, `repl/Admin/container_init.sh`
**Severity:** Medium (operational — server cannot start after an image rebuild when the old volume exists)
**Status:** ✅ Fixed permanently 2026-08-08 — the container entrypoint `repl/Admin/container_init.sh` re-runs the idempotent `./repl/Admin/init` on every container start (wired via `command:` in `docker-compose.yml`), so a stale volume can no longer shadow build-time registration. (Previously worked around 2026-06-10 by manually re-running `./repl/Admin/init` inside the container.) 2026-10-07: the gate in `container_init.sh` moved into `server/repl/Admin/init` itself (fast path when the volume is registered); the entrypoint calls `init` directly and `container_init.sh` is gone.

#### Symptom

After rebuilding the image (`docker compose build isabelle-gym`) and starting a fresh container, `python -m server.app.main` dies during startup with:

```
-- [E006] Not Found Error: .../repl_backend_gateway.scala:4:7
4 |import py4j.GatewayServer
  |       Not found: py4j
...
ValueError: invalid literal for int() with base 10: ''   # gateway printed no port
server.app.errors.GatewayUnavailable: ... failed to start REPL gateway
```

#### Root cause

The Dockerfile runs `./repl/Admin/init` at build time, which registers the `repl` component (and downloads `py4j`/`spliff` contribs) under `/root/.isabelle`. But docker-compose mounts the named volume `isabelle_user_data` over `/root/.isabelle`, and Docker only copies image content into a named volume **when the volume is empty**. Any pre-existing volume (from a previous image) therefore shadows the build-time registration: the new container sees the *old* volume's state, `isabelle scala` finds no `py4j`/`repl.jar` on its classpath, the gateway script fails to compile, prints no port, and the server exits.

This bites every time the image is rebuilt while the old volume survives — exactly the standard upgrade path.

#### Workaround (verified 2026-06-10)

```bash
docker compose exec isabelle-gym ./repl/Admin/init   # re-registers into the live volume
# then start the server as usual
```

#### Proposed permanent fix

Run a cheap idempotent check at container start (entrypoint or server startup): if `$ISABELLE_HOME_USER/etc/components` does not list `/app/repl`, run `repl/Admin/init` before launching the gateway. Alternatively, drop the named volume from compose (heaps would rebuild per fresh container) or version the volume name with the image.

Related hardening (2026-07-15): `repl/Admin/init` downloads the `py4j`/`spliff` component
tarballs from the Isabelle component servers, and the official site is sometimes unstable —
a rebuild on a fresh volume can fail transiently. Consider vendoring the two tarballs into the
image (or a local component repository) so builds never depend on the network; until then, the
recovery is simply re-running `docker compose exec isabelle-gym ./repl/Admin/init` once the
site is reachable (the volume caches the download afterward).

---

### Bug 8: `close()` Rejects Its Own `exit` Job — Sessions Never Torn Down — RESOLVED

**File:** `server/app/services/threaded_backend.py`
**Severity:** Critical (P0 — every session close leaked a `poly` process + in-JVM Isabelle server)
**Introduced:** commit `e6c3869` (2026-07-13, "reject new job and emit running job for ThreadedBackend")
**Status:** ✅ Resolved 2026-07-15 (`_submit_unchecked` bypass + regression tests)

#### Root cause

`e6c3869` added a `_shutting_down` guard to `submit()` so no stale jobs reach a disconnecting
Py4J gateway. But `close()` sets the flag **first** and then calls
`self.submit(self._backend.exit)` — the guard rejected the backend's own exit job (the returned
future was pre-failed with `RuntimeError("Backend … is shutting down")`, caught and only
logged). `ReplBackend.exit()` therefore never reached the JVM: no `Session_Stop`, no
`stop_server` — the session's `poly` ML process and its per-backend in-JVM Isabelle server
leaked on **every** close. Under the MCP-comparison per-problem create/close cycling, container
memory climbed monotonically until the admission gate refused new sessions (503
`PoolExhausted: memory pressure too high`). Full analysis:
internal working notes.

#### Fix

`close()` now delivers the exit job through a private `_submit_unchecked()` that bypasses the
shutdown guard (external `submit()` calls are still rejected, and the queue is still drained
first). Regression tests in `tests/test_threaded_backend.py` — verified to FAIL on the pre-fix
code (2 of 4 tests) and pass on the fixed code:

- `test_close_delivers_exit_to_backend` — the e6c3869 regression guard
- `test_submit_rejected_after_close`
- `test_pending_jobs_cancelled_but_exit_still_runs`
- `test_worker_thread_stops_after_close`

#### Residual (pre-existing, separate)

Even when delivered, `exit()` has historically blocked >60 s (`TimeoutError` at
`EXIT_TIMEOUT` in `logs/server.log`, 2026-06-10) — the Bug 5 "wedged ML process / no OS-level
force-kill fallback" hardening item still applies and is tracked in the Phase-3 plan
(internal working notes).

### Bug 9: Gateway JVM `Event_Timer` Cancelled — Server Wedges, Recovery Blind — RESOLVED

**Files:** gateway JVM lifecycle (`repl/src/python/repl_backend_gateway.py`,
`server/app/services/session_manager*.py`)
**Severity:** High (once hit, every session create/reset 500s until container restart)
**Found:** 2026-08-15, during the `mcp_lsp_server` smoke (Stage 4 work-log entry)
**Status:** ✅ **Resolved 2026-09-08, two independent layers.**

1. **Root cause fixed upstream (Isabelle2026-RC0).** In 2025-2, `Event_Timer.request`
   schedules a bare `TimerTask`; one throwing task kills the JVM-global
   `java.util.Timer` thread, and every later `schedule()` throws
   `IllegalStateException("Timer already cancelled")`. Commit `88acf2619921`
   (isabelle-release, 2026-05-17) wraps every task in try/catch, so the wedge
   class is impossible. Verified on RC0 (`isabellegym-isabelle-gym:2026rc0`,
   port 8001): 12/12 churn rounds + concurrent HOL-Analysis build with
   `gateway_alive=true`, zero `Timer already cancelled` in the server log;
   load degrades to graceful memory-gate 503s instead of 500-forever.
2. **Detection + recovery hardened server-side** (works on 2025-2 too):
   `ReplBackendGateway.alive()` (Scala) schedules a no-op on `Event_Timer` and
   returns false on `IllegalStateException`; `ReplBackendGatewayProcess.is_alive()`
   (Python, 5 s-bounded) probes it; `SessionManager._ensure_gateway` recovers on
   *any* failed probe (dead **or** wedged), and `gateway_alive()` is a functional
   probe with a 5 s cache. Tests: `tests/test_gateway_wedge.py`.

#### Symptom

Mid-smoke, under scratch-session churn + a heap build (twice), every subsequent session
create/reset started failing with HTTP 500:

```
java.lang.IllegalStateException: Timer already cancelled
  at ... Headless$Session.use_theories ← Event_Timer.request
```

`Event_Timer` is JVM-global, so one cancellation wedges the whole gateway. The gateway
liveness check (`gateway_alive` = process liveness only) does NOT detect this state, so
gateway crash recovery never fires; only a container restart unwedges the server.

#### Status / next steps

Root cause not yet isolated. Simple close→create and reset→create cycles were ruled out
(both clean). Suspected: an eviction/teardown interleave cancelling the shared
`java.util.Timer`. Two work directions: (1) find the cancellation source (audit
`Event_Timer` users on the teardown path — session stop / server stop inside
`Server_Utils` / `Session_Manager`); (2) harden detection regardless — the gateway health
check should exercise a real round-trip (e.g. a cheap `use_theories` probe or a JVM-level
"timer alive" check) so this class of wedge triggers crash recovery instead of 500-forever.

### Bug 10: `GET /api/v1/sessions` Leaks `lease_id`s — Destroy Authorization Bypassable — RESOLVED

**Files:** `server/app/services/session_manager_helpers.py` (`list_sessions`),
`server/app/api/v1/router.py`, `server/app/main.py`, `server/app/static/admin.html`,
`mcp_lsp_server/{app,pool,config}.py`
**Severity:** High (any client could destroy any tenant's session)
**Found:** 2026-09-09, handoff `isabellegym-lease-leak-issue.md` (agents in the
Putnam runs hand-rolled DELETEs after reading the listing)
**Status:** ✅ Resolved 2026-09-09.

#### Root cause

The `X-Lease-Id` token is the only ownership proof on mutation paths
(`DELETE`, release), but the pool listing returned `"lease_id"` for **every**
session with no lease required. Three curls — list, steal, delete — killed any
session (JVM + poly torn down), bypassing the lease check entirely. The
absence of a sanctioned destroy path (release frees nothing) is what pushed
agents to improvise it.

#### Fix (four parts)

1. `list_sessions` never includes `lease_id`; the full listing moved behind
   `GET /api/v1/admin/sessions`, gated by `X-Admin-Token` against
   `ISABELLE_ADMIN_TOKEN` (empty = disabled). The admin console gets the token
   injected at serve time; without it, force-close buttons render `locked`.
   (Changed 2026-11-16, round 3 review IR-26: the page no longer carries the token,
   since it is served to any caller; the console asks for it and keeps it in the tab's
   sessionStorage.)
2. Audit: every DELETE logs a `warning` (session id, lease prefix, request id)
   and increments `isabellegym_sessions_force_closed_total` (alertable).
3. Sanctioned destroy in the LSP MCP: `isabelle_close(file_path, destroy?)` +
   `ISABELLE_MCP_LSP_CLOSE_DESTROYS` — teardown via the binding's own lease,
   rebind-on-404 recovers afterwards (tested: recovery happens in
   `pool.call`'s 404 wrapper; `sync` short-circuits on unchanged text).
4. Tests: `tests/test_lease_security.py` (listing split, admin gate, destroy
   paths, rebind-after-destroy). Rejected as non-solutions, documented:
   task-group scoping without credentials (theater), rotating leases (breaks
   long-lived flows).

#### Verification

Live on the RC0 track: public listing clean with a live session; admin
endpoint 403/403/200 (no/wrong/correct token); bogus-lease DELETE → 403;
owner-lease DELETE → 200 and the session is gone; 8/8 in-container tests.

---

### Bug 11: `ISABELLE_SCALA_JAVA_OPTIONS` Is Dead Config — JVM Options Never Reach the Gateway — RESOLVED

**Files:** `.env` / `.env.example` (false claim), `repl/src/python/repl_backend_gateway.py`,
`repl/Admin/container_entrypoint.sh`
**Severity:** Medium (silent: a documented memory mitigation never took effect; GC behavior
invisible during the 2026-09-10 incident)
**Found:** 2026-09-13, while deploying JVM GC logging (issue 5 rec 1)
**Status:** ✅ Resolved 2026-09-13 (GC logging now wired via the user settings file).

#### Root cause

`.env` carries `ISABELLE_SCALA_JAVA_OPTIONS="-Dpolybank.heap.percent=20
-XX:MaxHeapFreeRatio=30 ..."` with a comment claiming it lets the gateway JVM
shrink its heap. **Nothing consumes this variable** — not the `isabelle scala`
toolchain, not the Scala REPL sources. The gateway JVM always ran with the
scala-launcher defaults (`-Xmx4g`, ZGC), so the heap-shrinking mitigation
never existed. Two other injection channels were verified dead at the same
time: `JAVA_TOOL_OPTIONS` is filtered out by Isabelle's environment handling,
and `ISABELLE_TOOL_JAVA_OPTIONS` set in the process env is **clobbered** by
the settings evaluation (same trap as `ML_OPTIONS`, cf. the heap-cap work).

**The only reliable channel for JVM/ML options is the user settings file**
(`$ISABELLE_HOME_USER/etc/settings`, evaluated last): `ML_OPTIONS` for poly
processes, `ISABELLE_TOOL_JAVA_OPTIONS` for Isabelle-launched JVMs.

#### Consequence discovered at the same time

The gateway JVM runs **ZGC with `-Xmx4g`** (launcher defaults). With two
heavy Analysis-scale sessions in one 4 GB heap, ZGC allocation stalls are the
prime suspect for the 2026-09-10 64-second accept freeze and the 95-minute
4–5× slowdown window (issue 5). Next occurrence will be directly visible in
the GC log instead of guesswork.

#### Fix

- `container_entrypoint.sh` appends
  `ISABELLE_TOOL_JAVA_OPTIONS="$ISABELLE_TOOL_JAVA_OPTIONS -Xlog:gc*:file=/app/logs/isabelle-jvm-gc-%p.log:...:filecount=3,filesize=10M"`
  to the user settings (idempotent), so every Isabelle-launched JVM writes a
  rotated, per-PID GC log. Verified live: `isabelle-jvm-gc-<pid>.log` written
  from gateway start.
- JVM stdout/stderr are also durably captured (`logs/gateway-jvm.log`) —
  previously the stdout pipe was closed after the port line and stderr went
  to the ephemeral server stdout, which is why 06:21 was undiagnosable.
- `.env.example` corrected: the `ISABELLE_SCALA_JAVA_OPTIONS` block is
  labelled known-dead instead of claiming it shrinks the gateway heap.

---

### Bug 12: Unauthenticated ML Execution Through Every Text Endpoint — RESOLVED

**Files:** `server/app/core/input_guards.py` (new), `server/app/api/v1/schemas/API_models.py`,
`server/app/services/heap_pool.py`, `server/app/core/config.py`
**Severity:** Critical (remote code execution in the container by any client)
**Found:** 2026-09-21 code audit (internal working notes, finding SEC-2)
**Status:** ✅ Resolved 2026-09-22.

#### Root cause

`diagnostic_guard.py` protected only `POST /diagnostic`. `POST /sessions/{id}/commands`,
`.../verify_chunk`, `PUT .../document` and the **lease-free** `POST /api/v1/sessions/bigstep`
accepted arbitrary Isar including `ML ‹OS.Process.system "…"›`; bigstep's only filter was a
regex stripping `ML_val` lines (a build-compat hack). The heap pool ran `isabelle build -d
<caller-chosen dir>`, executing whatever theories were there. The MCP tools
`isabelle_run_code` / `isabelle_sync` / `isabelle_multi_attempt` reach the same endpoints.
Additionally `_build_theory_header` quoted import names without escaping, so an import
name containing `"` could break out of the header and inject commands.

#### Fix

- `input_guards.reject_code_execution(text)`: reduce the text to its *command skeleton*
  (nested comments removed, string/cartouche/alt-string bodies blanked) and scan for the
  denylist shared with `diagnostic_guard._DANGEROUS_RE` at token boundaries. Wired as
  Pydantic validators on `CommandRequest.command`, `ChunkVerifyRequest.chunk`,
  `DocumentLoadRequest.text`, `BigStepTheoryRequest.theory` and, since 2026-10-27,
  `FillSorriesRequest.text` → HTTP 422 naming the keyword.
  `HeapPool._scan_for_code_execution` applies it recursively to project `.thy` files before
  `isabelle build`. Policy switch `ISABELLE_ALLOW_ML_COMMANDS` (default false until round 3's
  U15; since then true, the permissive mode, with false the strict mode for training and
  evaluation: owner MD0, SRV-32).
- `validate_import_names` on `theories` / `imports` / `dependencies` fields (no quotes,
  whitespace or control characters).
- Tests: `tests/test_input_guards.py` (detection matrix, literal/comment false-positive
  matrix, every model → 422, policy switch, header injection).

Server-side probe `ML_val` inserts (`Backend_Probes`) never pass through the request models
and are unaffected. Legacy documents carrying a leaked probe `ML_val` (REPL-1 in the audit)
will now be rejected by bigstep instead of silently stripped — fix REPL-1 to stop the leak.

#### Correction (2026-11-15, SRV-24)

"Resolved" covered ML *commands* only. A live probe and then a census of Isabelle2026
found four more routes from submitted text into ML, all open on every text endpoint
(each confirmed live with a harmless marker):
- the proof methods `tactic` and `raw_tactic`, whose argument is ML text;
- `code_printing`, whose target text `value [code]` (or `eval`, `quickcheck`,
  `code_reflect`) compiles and runs;
- ML-evaluating document antiquotations (`@{ML …}`, `@{ML_type …}`, `@{define_ML …}`,
  `\<^ML>‹…›`, …) inside `text` and formal comments, in small-step and in big-step builds;
  Isabelle also accepts the name quoted, with decimal escapes, after a comment, and `@{`
  written as `\064{` in `text "…"`;
- a command hidden from the guard itself: comments were stripped in a pass before
  literals, so a `"(*"` string swallowed a real `ML` command up to a later `"*)"`.

Fixed by SRV-24 (2026-11-15 plan S3e): the three keywords join the denylist, comments
and literals are read in one pass, and `diagnostic_guard.find_ml_antiquotation` scans the
raw text (escapes decoded, non-identifier antiquotation names refused); `/diagnostic`
applies it too. Census table: `tests/test_ml_guard_census.py`; live:
`tests/live/test_ml_guard_live.py`.

#### Correction (2026-11-16, SRV-24 reopened; ML ban decision C)

The 2026-11-15 implementation review found four more routes, all live: a quoted method name,
`@{ML_def …}` and its 14 siblings, a back-quote escape the guard lexes differently from
Isabelle, and `@{lemma … by (tactic …)}` inside `text`. Fix: round 3 plan U1.

The owner's ML-ban decision (C, 2026-11-15; default amended 2026-11-16) also changes what
this guard is for. It is a **verdict-integrity filter for the strict mode**
(`ISABELLE_ALLOW_ML_COMMANDS=false`, used for training and evaluation), not a security
boundary: a denylist over Isabelle's open syntax cannot be one. Security comes from
isolation in both modes: no secrets in a prover's environment (REPL-34) and an API limited to
its users (SRV-32). The permissive mode, the default from round 3's U15 on, allows ML as
Isabelle does.

### Bug 13: Heap-Pool Path Traversal and Unauthenticated Destructive Heap Endpoints — RESOLVED

**Files:** `server/app/services/heap_pool.py`, `server/app/api/v1/router.py`,
`server/app/api/v1/schemas/API_models.py`, `server/app/core/config.py`
**Severity:** Critical (arbitrary file write/delete as the container user)
**Found:** 2026-09-21 code audit (FINDINGS SEC-3)
**Status:** ✅ Resolved 2026-09-22.

#### Root cause

`task_group` from the request body was used unvalidated as a directory component for the
manifest write (`state_dir / task_group / …` + `mkdir(parents=True)`); `DELETE
/api/v1/heaps/images/{session}?platform=` globbed raw `platform`/`session` into
`shutil.rmtree`/`unlink`; `project` was any absolute path handed to `isabelle build -d`;
none of the "Admin:" heap deletes checked a token.

#### Fix

- `validate_safe_name` (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`, fullmatch) on `task_group`,
  `session_name`, `heap_session`, image `session`/`platform` — request models and path
  parameters (422). `validate_project_path`: absolute and resolved under
  `ISABELLE_HEAP_ALLOWED_ROOTS` (default `/app:/root/.isabelle`; `HeapPool(allowed_roots=…)`
  for tests). `assert_within` containment on manifest paths and image paths before any
  write/delete; `HeapRejected` (422) error class.
- Owner decision: `DELETE heap`, `DELETE heap image`, `DELETE heap group` require
  `X-Admin-Token` (`router._require_admin_token`, mismatches logged); `POST /heaps/build`
  stays open (the LSP MCP's `isabelle_build_heap` keeps working) but is path-restricted.
- Tests: `tests/test_input_guards.py` (traversal payloads for every input, containment,
  admin gate 403/422, build stays open); `tests/test_heap_pool.py` adjusted to pass
  `allowed_roots=[tmp_path]` and an allowed project path.

#### Deferred (owner decision 2026-09-22)

FINDINGS SEC-1 — `GET /admin` inlines the admin token into an unauthenticated page — is
**not** fixed: a real admin login is future work; keep the port firewalled.

### Bug 14: State Probes Leaked `ML_val` Into the Document — RESOLVED (by design change)

**Severity:** High (audit REPL-1; also the reason `build_verify.py` had to scrub `ML_val` lines)
**Status:** ✅ Resolved 2026-09-30 — the state queries no longer edit the document at all.

**Symptom:** `open_subgoals` / `in_proof` / `local_facts` / `global_facts` / `sledgehammer`
were `ML_val ‹Repl.send_*_tagged …›` commands appended at the document tip, answered
through per-backend `Scala.Fun_Strings` channel queues, then removed with `discard_last_edit`.
`ReplBackend.with_probe_settle` retried the probe on ANY exception (a channel timeout
included) WITHOUT discarding the first insert, and the callers discarded once — so every
timed-out probe left one `ML_val` in the script and the rollback chain permanently. Four of
the five callers also had no `finally`, so a double failure left both.

**Root cause:** the mechanism itself — a read-only question implemented as a document
mutation that must be undone, with the undo bookkeeping spread over three files.

**Fix (design change, DESIGN_CHOICES 1.14):** every state query is now a PIDE **overlay
query**: a `Query_Operation` registered in `REPL.ML` is attached as a temporary overlay to
the document's last command (`Document_Utils.current_state_host`), runs against that
command's result state (the current toplevel state), and its instance-tagged results are
read from the host's `command_results` (`Document_Utils.overlay_query`, the machinery the
LSP-like `sledgehammer_at` already used). Nothing is inserted, so nothing can leak; the wait
is bounded by a per-query budget (`ISABELLE_REPL_*_TIMEOUT`, unchanged names) and the
overlay is always removed. Deleted: `with_probe_settle`, `send_ml_command`, `channel_id`,
`repl_ml_communication.scala` (the channel queues + `Scala_Functions` service), the ML
`send_*_tagged` senders. `probe_transient` (POST /diagnostic) remains the one insertion-based
probe (an arbitrary Isar command cannot run as a print function). Also fixed on the way:
`node_ends_with_end` (the guard every state query runs first) waited for full consolidation,
which blocked every query behind a still-running command for that command's whole runtime.

**Verified (in-container, RC2 image, internal working notes):**
27/27 checks of the live smoke (all probes in proof / after qed / after `end`, verify_chunk's
internal probes, LSP `sledgehammer_at` on the shared operation, `ML_val` absent from the
source after every step, source byte-identical after post-`end` probes); bounded-wait smoke:
a query issued while a 45 s command runs fails at the 20 s budget with a clear error, leaves
no residue, and works again once the command finishes. Unit suite 280 passed / 1 skipped
(`test_mcp_comparison_fixes.py` skipped: needs `openai`, absent from the RC2 image).

---

### Bug 15: Unbounded Settle Waits Wedge the Session Worker — RESOLVED

**Severity:** High (audit REPL-2)
**Status:** ✅ Resolved 2026-09-30 (owner decision: Option A — roll back on timeout).

**Symptom:** `Document_Utils.stable_node_snapshot` looped until EVERY command in the node
was consolidated, with no deadline, and eight helpers used it — including `output_node_results`
behind `POST /commands` (`step`), `rollback`, `probe_transient`, and the purely syntactic
`last_end_offset` / `header_end_offset` / `command_containing_line` / hover / definition. A
looping `by metis` sent through small-step, or a runaway deliberately left in place by a
timed-out `sync_document`, blocked the session's single worker thread for the command's whole
runtime: the Python future timed out, the JVM thread never returned, every later request
queued behind it, and the session was dead until the reaper closed it.

**Fix:**
- `document_utils.scala`: `node_snapshot` (waits only for a stable session, never for
  evaluation) for every syntactic / read-what-is-there query; `settled_node_snapshot(budget_ms)`
  returning `(snapshot, settled)` for the printing helpers (`output_node_results`,
  `output_command_at_offset`). `await_all_processed` deleted.
- `step(isar, wall_budget_ms)` and `probe_transient(isar, wall_budget_ms)` take the request's
  timeout (Py4J protocol change; Python passes `int(timeout*1000)` and keeps its own future
  timeout a grace period ABOVE the budget — `ISABELLE_TIMEOUT_BACKEND_GRACE`, 10 s — so the
  backend's answer always arrives first). On expiry `step` DISCARDS the command it inserted
  (removing the edit is the only cancellation primitive and frees the worker; same rule as
  `verify_chunk`) and returns `success=false` with `Command timed out after N ms (still
  running) — rolled back …`. `rollback` / `vector_step` use `ISABELLE_REPL_SETTLE_TIMEOUT`
  (default 60 s) and report a still-running node instead of waiting.
- Contract change for the small-step API: a command exceeding its timeout no longer keeps
  running in the background — it is rolled back and can be retried with a larger timeout.
  `sync_document` keeps its documented "leave it running" semantics, but nothing blocks
  behind the runaway any more (the LSP reads return what exists; `isabelle_sync` is the barrier).
  This is the one named exception, and since 2026-11-15 it is bounded (SRV-23, B-23): the
  session shows the kept run as `background_since`, and past `ISABELLE_KEEP_MAX_S` (default
  the request cap) the sweep resets that session's document, leased or not.

**Verified (in-container, RC2 image):** `smoke_step_timeout.py` 12/12 — a 40 s spinning ML
command with `timeout: 3` returns at 3.2 s, rolled back, document unchanged, next command
runs in 0.2 s, diagnostic bounded on both paths; the Bug 14 smokes re-run green (27/27 +
bounded-wait); unit suite 281 passed / 1 skipped. Remaining related items: REPL-3 (no
cancellation beyond edit removal), SRV-3 (timeout clock starts at enqueue), REPL-24
(the wall budgets are soft: snapshot waits and mailbox round trips inside the budgeted loops; 2026-11-15).

---

### Bug 16: Idle-Cleanup Sweep Blocked the Event Loop — RESOLVED

**Severity:** High (audit SRV-1)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** `cleanup_idle_sessions` (a coroutine, every `ISABELLE_CLEANUP_INTERVAL`) called
four blocking things directly on the event loop: `close_session` per idle/abandoned session
(blocks up to the backend exit/join timeouts, ~60 s each), `_relieve_memory_pressure` (closes
sessions in a loop with `time.sleep` settles), the Py4J liveness probe (up to 5 s when its
5 s cache is stale) and `_ensure_gateway` (spawns a JVM). With a pool's worth of sessions
expiring together the loop froze for minutes and every endpoint — `/healthz` included —
stopped answering. `/readyz` and `GET /` (via `get_lru_info`) also ran the probe inline.
Not affected: `/metrics` — the instrumentator's endpoint is a sync `def`, so FastAPI already
runs it (and the pool collector) in the threadpool.

**Fix:** the sweep body is now `SessionManager.cleanup_once()` (one iteration, testable;
`cleanup_idle_sessions` loops it and logs instead of dying on an exception). Every blocking
step runs via `asyncio.to_thread`; the manager's own `threading.Lock` already makes these
methods thread-safe (every other caller runs in worker threads). `/` awaits `get_lru_info`
and `/readyz` awaits `gateway_alive` through `to_thread`. No client-visible behaviour change.

**Verified:** `tests/test_cleanup_offloop.py` — a ticker task measures loop gaps while three
0.3 s closes run (max gap < 0.15 s; inline they would be ~0.3 s each), a failing close does
not kill the sweep, memory relief and the probe run on non-main threads. Live in the RC2
container with `ISABELLE_IDLE_TIMEOUT=5 ISABELLE_CLEANUP_INTERVAL=5`: two released sessions
swept while `/healthz` was polled every 100 ms — 245 samples, worst latency 4 ms, pool empty
afterwards. Unit suite 284 passed / 1 skipped. Related open item: SRV-2 (gateway recovery and
create hold the global lock for minutes) — now off the loop but still serial under the lock.

---

### Bug 17: LSP MCP Scratch-Slot Leak Hung `multi_attempt` / `run_code` for the Rest of a Run — RESOLVED

**Severity:** High (audit MCP-1)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** `LspPool.acquire_scratch` counts scratch sessions per context key and, at
`SCRATCH_POOL_SIZE`, did `await queue.get()` with no timeout. `isabelle_multi_attempt` and
`isabelle_run_code` returned the slot on the success path and in an `except Exception` — never
in a `finally` — so a `CancelledError` (a `BaseException`: the MCP client disconnecting or
timing out mid-verification, routine with a 180 s attempt budget) skipped both. With the
humanize harness's `SCRATCH_POOL_SIZE=1`, one lost slot meant every later call waited forever,
silently, for the rest of the run.

**Fix (`mcp_servers/lsp/pool.py`, `app.py`, `config.py`):**
- `LspPool.scratch_session(key)` — an async context manager that ALWAYS gives the slot back:
  normal exit / ordinary exception → release (warm); 404 → drop; cancellation or any other
  `BaseException` → drop (a load may still be in flight, so the next caller would get "busy").
  Both tools now use it; their duplicated release/drop code is gone.
- `acquire_scratch` waits with `asyncio.wait_for` (`ISABELLE_MCP_LSP_SCRATCH_WAIT_TIMEOUT`,
  default attempt timeout + 60 s) and raises `scratch pool exhausted …` naming the knobs.
- `drop_scratch`: a session whose load is still running cannot be closed OR released (the
  server answers 409 busy for both), so a background `_retire_later` task retries the close
  every 5 s for the attempt budget + grace, instead of leaving a leased-idle session blocking
  a server pool slot until the abandoned-lease reaper.

**Verified:** `tests/test_mcp_lsp_server.py` (+3): a cancelled holder's slot is dropped and the
next acquire gets a fresh session; 404 drops / other exceptions release; the wait is bounded.
Live (RC2 container, server `ISABELLE_POOL_SIZE=4`, MCP tools driven in-process with
`SCRATCH_POOL_SIZE=1`): a `multi_attempt` cancelled while its candidate was loading, then a
second `multi_attempt` with two candidates completed in 7.2 s (`by (induct xs) auto` proved,
`by simp` failed as expected) and `run_code` succeeded — before the fix the second call hung.
Unit suite 287 passed / 1 skipped. First live attempt against the default 2-slot dev server
showed the residual limit: the cancelled load keeps its server session busy until it finishes,
so a tiny server pool can still answer 503 for a few seconds — that is server capacity, not
the MCP leak (REPL-3: no cancellation primitive).

---

### Bug 18: Diff-to-Edit Offsets Corrupted the Document on Incremental Sync and Checkpoint Restore — RESOLVED

**Severity:** Critical (tracker SYNC-1; found 2026-09-30 while verifying Bug 17)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** the 2nd+ `load_document` on a session (sync path: spliff diff → PIDE replace
edits, Phase B1) left the node text CORRUPTED whenever the diff had an insert next to a
deletion: `by (induct xs) auto` → `by simp` produced `imp  by s` ("Undefined method: s"),
`by (simp)` → `by auto` produced `  byaut o` (lemma fails to parse). Every REUSED scratch
session in the LSP MCP's `multi_attempt` was therefore verifying garbage (candidates judged
wrong for the wrong reason), and LSP `isabelle_sync` re-syncs and checkpoint restores across
multi-hunk diffs were exposed to the same corruption. Fresh sessions (reset path) were fine.

**Root cause:** `Edit_Utils.text_diff_edits` and `Thy_Status.difference_edits` (two copies)
turned spliff's `delInsOpsSorted` into PIDE edits with a cumulative offset shift updated by
every op. PIDE applies an edit list SEQUENTIALLY (each edit against the text as left by the
previous ones), but spliff's ops are a SIMULTANEOUS script in base coordinates in which an
`Insert(b)` may sit INSIDE or at the end of a preceding `Delete` range — meaning "at the start
of that removed range" (`(simp)`→`auto` = `Delete(69,6) Insert(74,…,3) Insert(75,…,1)`). The
cumulative shift placed such inserts one deletion-width too early.

**Fix:** one shared `Edit_Utils.diff_edits(base, target, origin)` maps each op to its position
in the evolving text: `b + delta` past all processed ops; a position inside/at the end of the
last deleted range collapses to that range's start, and successive collapsed inserts chain
after one another. `text_diff_edits` and `difference_edits` both delegate to it.

**Verified:** Scala round-trip property check — 10,003 cases (the two corrupting texts,
"hello world"→"hallo welt", 5,000 random string pairs with and without an origin offset),
applying the produced edits sequentially reproduces the target exactly (the old code failed
3 of the fixed cases). Live: `repro_sync_diff_corruption.py` — five successive loads on one
session, all `success=True`, source identical to the loaded text every time;
`smoke_checkpoint_restore.py` — restore across a 3-lemma multi-hunk diff gives back the
checkpoint-time source byte-for-byte, back-and-forth between two checkpoints, and the session
keeps working. Bug 14/15 smokes re-run green on the new jar.

---

### Bug 19: A Bogus File Path Pinned a Leased Session in the LSP MCP — RESOLVED

**Severity:** High (audit MCP-2)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** every file-scoped LSP tool runs `get_binding` then `sync`. `_create_binding`
acquired a leased server session and registered the binding for ANY path; only `sync`, one
step later, checked `os.path.isfile` and raised. A typo or a not-yet-written file therefore
cost one leased session, parked under the bogus path until `isabelle_close` or the
abandoned-lease reaper — a few typos exhausted a small pool. The old test
`test_binding_missing_file_falls_back_to_no_theories` enshrined the order.

**Fix (`mcp_servers/lsp/pool.py`):** `_create_binding` checks the path first and raises the
same `FileNotFoundError` before any acquire; nothing is registered. The rebind-on-404 paths go
through the same function, so a file deleted mid-session now yields a clean error instead of a
fresh orphan. Test rewritten as `test_binding_missing_file_acquires_nothing` (no acquire, no
binding; the file appearing later binds normally).

**Verified:** LSP module 18/18, suite 287 passed / 1 skipped; live against the dev server:
`isabelle_open` / `isabelle_goal` / `isabelle_sync` on a nonexistent path all raise, the
server session list and leased count are unchanged, no binding exists, and a real file still
opens with `success=true`.

---

### Bug 20: Concurrent First Calls on One File Created Two Sessions and Released One Mid-Use — RESOLVED

**Severity:** High (audit MCP-3)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** `LspPool.get_binding` read `_bindings` with an unlocked `dict.get`; when two
tool calls on the same not-yet-bound file ran concurrently (a harness firing `isabelle_goal`
and `isabelle_diagnostic_messages` together right after writing the file), both missed, both
acquired a session, and the second `_create_binding` popped the first binding and RELEASED
its session while the first caller was still using it.

**Fix (`mcp_servers/lsp/pool.py`):** the lookup runs under `_bindings_lock`; a missing
binding is created SINGLE-FLIGHT per path — the first caller owns an `asyncio.Future` in
`_creating`, concurrent callers `await` it (shielded) and get the same binding or the same
error; the entry is removed in `finally`, so a failed creation is never cached and a later
call retries cleanly. The rebind-on-404 paths are unchanged.

**Verified:** `tests/test_mcp_lsp_server.py` (+2): three concurrent first calls with a slow
fake acquire → one acquire, one shared binding object, nothing released; a failing acquire
is seen by both waiters and the next call succeeds with `_creating` empty. Live: three tools
fired concurrently on a fresh file → leased count +1, one binding, no errors. Suite 289 passed
/ 1 skipped.

---

### Bug 21: LSP File Bindings Reused Dirty Sessions — RESOLVED

**Severity:** Medium (audit MCP-4)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** `LspPool._create_binding` acquired with the client default `reuse_dirty=True`,
while the chunk-centric pool has used `reuse_dirty=False` since the proof-leak incident
(DESIGN_CHOICES 1.5 / 2.2). A released binding's session still holds the previous file's
document (and `load_document` records command history, so the server counts it dirty); the
next file with the same dependency key inherited it — another attempt's proof visible between
acquire and the first sync, and that first sync then paid a full backend reset anyway, no
cheaper than a fresh session.

**Fix (`mcp_servers/lsp/pool.py`):** `acquire_session(..., reuse_dirty=False)`. Test fake now
honours the server rule (a session that loaded a document is dirty); `test_auto_open_defaults`
asserts the flag; `test_binding_warm_reuse_after_release` became `test_binding_reuse_is_clean_only`
(dirty released session skipped, clean released session reused warm).

**Verified:** LSP module 20/20, suite 289 passed / 1 skipped; live: open+sync A, close A,
open B → different session, A's old session listed idle/unleased with `commands_executed=1`,
B's source contains only B.

---

### Bug 22: Checkpoint Restore Reported Success for Unknown or Invalidated Ids — RESOLVED

**Severity:** High (audit REPL-4)
**Status:** ✅ Resolved 2026-09-30 (bookkeeping fix; no design-choice entry).

**Symptom:** `StateIDManager.valid` accepted `state_id <= count`, i.e. the next, never-issued
id; `Thy_Info.restore_state` returned an empty edit list for an id it did not hold (never
saved there, or wiped by `reset_to_fresh_base` after an incremental document replace), so
`Repl_Session.restore_state` applied nothing and returned true; and Python's
`restore_checkpoint` discarded the backend's boolean and returned true unconditionally. A
client could be told "State restored successfully" while the document was untouched.

**Fix:** Scala — `valid` is `< count`; `Thy_Info.restore_state` returns `Option` (None =
unknown) plus `has_saved_state`; `Repl_Session.restore_state` is all-or-nothing (false, no
edits, unless every entered theory holds the id). Python — `restore_state` returns the
boolean; `restore_checkpoint` drops a rejected id and returns `SessionExecutionError('unknown
to the backend (invalidated by a document replace or reset); nothing restored')`; the route
puts that reason in `message` instead of the generic string. Rollback / `verify_chunk` discards
were already sound (parent chain; restore works in both directions), so no chunk-path
invalidation was added.

**Verified:** `tests/test_checkpoint_restore.py` (3: known id restores; unknown id refused
before the backend; backend rejection → error, id dropped, no second backend call). Live:
never-issued id refused; valid restore byte-exact; checkpoints before an incremental replace
refused; earlier back-and-forth checkpoint smoke green. Suite 292 passed / 1 skipped;
`session.py` trimmed back to 897 lines (ratchet 899).

---

### Bug 23: Theory-Name Injection Through `enter_theory` and the Theory-Name Fields — RESOLVED

**Severity:** High (security; found by the TEST-1 security-input suite)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** `POST /sessions/{id}/enter_theory/{theory_name}` spliced the path parameter
unvalidated into the generated `theory <name> imports … begin` header
(`session.py::_build_theory_header`), and `DocumentLoadRequest.thy_name` /
`BigStepTheoryRequest.theory_name` had no validator either. A name such as
`T" imports Main begin ML ‹…› end` closed the quote and injected further Isar past the
code-execution guard (Bug 12 covered the text bodies and import lists, not these names).

**Fix:** the route validates the segment with `validate_import_name` (422); the two models
gained `_opt_theory_name` validators (same character policy as import names — quotes,
whitespace, `;` refused; path-like names stay legal by design).

**Verified:** `tests/test_security_inputs.py` — 3 payloads on each of the three entry points
answer 422, never reaching the (stub) session.

---

### Bug 24: Thirteen LSP MCP Tools Shipped With an Empty Description — RESOLVED

**Severity:** Medium (agent-facing; DESIGN_CHOICES 2.8 says the docstrings ARE the prompt)
**Status:** ✅ Resolved 2026-09-30.

**Symptom:** every file-scoped LSP tool wrote its docstring as `"""…""" + _SYNC_NOTE`. A
concatenation is an expression, not a docstring: `__doc__` was None and `list_tools()`
advertised those 13 tools with no description at all — agents saw bare names for
`isabelle_goal`, `isabelle_sledgehammer`, `isabelle_multi_attempt`, …

**Fix (`mcp_servers/lsp/app.py`):** real docstrings plus a `synced_tool()` decorator that
appends the sync note to `__doc__` before registering with FastMCP.

**Verified:** `tests/test_mcp_tools_smoke.py` asserts a non-empty description and an object
input schema for every tool of both servers, the exact tool-name sets (11 / 23), the
`prove_theorem` prompt, and the `success ≠ proved` wording in `verify_chunk`. (The shim
re-export assertion was dropped with the shim packages on 2026-10-05.)

---

### Bug 25: `enter_theory` Accepted Imports Outside the Session's Context — RESOLVED

**Severity:** High (silent wrong verdicts; found by the training-metrics review of afd3de9)
**Status:** ✅ Resolved 2026-10-22 (owner decision D7, training-metrics plan v1.5; commits 83baa0a and its fix).

**Symptom:** a session's theory context is fixed when it is acquired: a node's context
comes from the session's wrapper theory, which imports the acquisition-time theories, and
`Edit_Utils.get_thy_header_edits` applies the node's own header first and then the
wrapper's, which replaces it. The imports given to `enter_theory` therefore only gate
loading. A request for imports the session did not hold answered 200, and the theory was
then checked without them. Observed: the training-metrics replay on `Main` sessions (review
afd3de9; first error `Undefined type name: "real"`), and on the first version of this fix a
`Main` session entered with `HOL.Complex_Main`, and a session acquired as `HOL.Main` entered
with `HOL.Real` or `Complex_Main` (review 83baa0a): `typ real` failed in each.
The July HOL-Analysis small-step run (`evaluation/results/benchmark_runs.json`, 8 workers)
is no evidence for this bug: it recorded 2 successes and 91 failures in 93 files, and 81 of
the failures were HTTP 500s at session acquisition, 2 at `enter_theory`.

**Fix:** `enter_theory` asks the backend which requested imports lie outside the session's
context and refuses a non-empty answer with **409** `{"error": "imports_not_covered",
"uncovered": [...], "session_theories": [...]}` (acquire a session with those imports).
`Repl_Session.uncovered_imports` computes the context as the wrapper theory's ancestry: it
walks the document nodes' resolved imports (theories loaded at acquisition outside the heap)
down to the heap base's import graph (`current_background.base.loaded_theories`,
`all_preds`). Every name is resolved as Isabelle resolves an import
(`Resources.import_name`), and a session-qualified global theory is identified with its
global name (`HOL.Complex_Main` is `Complex_Main`). A requested name is judged when it
resolves into the heap graph or is qualified by a known session (`HOL-Library.Infinite_Set`
on a HOL heap); an unqualified unknown name (a project theory) is not judged, and nothing is
judged when the ancestry cannot be completed: the backend then says why (`?unjudged: ...`) and
the server logs a warning "import coverage not judged" with the session's theories, so a pass
through the old behaviour can be found in the log (review 5a4ff3a S1). Python side: `services/import_coverage.py`
(one backend call, 30 s), `ImportsNotCovered` in `errors.py`, the handler in `main.py`. The
stepwise MCP and the file MCP acquire sessions with the imports they then use, so they are
not affected.

**Related (review 83baa0a S1):** a header Isabelle rejects (an import it cannot load, a
malformed name) used to answer 500; it now answers **422** `{"error": "header_failed",
"message": ...}`. A timeout or a memory failure while loading keeps its old handling.

**Not covered:** `load_document` takes header imports the same way; it is not checked yet
(the file MCP acquires with the file's header imports, so only a direct API client can
meet it).

**Verified:** `tests/test_import_coverage.py` (7: the service call, the 409 body, covered and
empty imports, the header-failure mapping and its 422, the logged unjudged answer);
`tests/test_import_coverage_live.py`, opt-in with `ISABELLE_LIVE_TESTS=1`, holds the live
matrix below as the regression test for the Scala side (review 5a4ff3a S2). Live on the container's HOL heap, 19
cases over six sessions (`Main`, `Complex_Main`, `HOL.Main`, `HOL.Real`, `HOL.Transcendental`,
`HOL-Library.Infinite_Set`): every uncovered spelling 409, every covered one 200, `Main` +
`Some_Project_Theory` 422.

---

### Bug 26: A Session Sorted Its Imports, So a Short Name Could Mean Another Constant — RESOLVED

**Severity:** High (correct theories fail; found by the training-metrics census on the server, 2026-10-25)
**Status:** ✅ Resolved 2026-10-25 (owner decision D15, training-metrics).

**Symptom:** the census replay of `HOL-Analysis.Cartesian_Space` proved 116 of 144 blocks. The
first failures read `Type unification failed: Clash of types "_ ⇒ _" and "(_, _) vec"` with the
operand `Transposition.transpose`: `transpose` meant the swap function of
`HOL-Combinatorics.Transposition`, not the matrix transpose of `Finite_Cartesian_Product`. The
later blocks failed on facts of the failed ones.

**Cause:** `SessionManagerHelpersMixin._normalize_theories` returned `sorted(set(theories))`,
and the wrapper theory imports the session's theories in that order. The wrapper is the
node's only visible parent (Bug 25), and in Isabelle the later import wins a short name that
two parents declare. Cartesian_Space imports Transposition first; sorted, it came last.
`routes/sessions.py` sorted the heap-session theories the same way. 44 of the 94
HOL-Analysis theories have imports that sorting reorders.

**Fix:** both places drop duplicates and keep the caller's order. The dependency key and the
wrapper name follow the order, so the same imports in another order get another session.
`isabelle build` (big-step) is not affected: it checks the text's own header, and its sorted
list is only a cache key. The training-metrics corpus splitter (`theory_splitter.extract_imports`)
keeps the header order too.

**Verified:** `tests/test_import_order.py` (5). Live on the container's HOL heap
(claude-work/2026-10-25-import-order): theories `A` and `B` both declare `foo`; with imports
`[B, A]` the old server read `foo` as `B.foo`, the fixed one as `A.foo` (with `[A, B]` both read
`B.foo`); a plain `isabelle build` of the same theories agrees with the fixed server.

---

### Bug 27: The ReplBackend Protocol Missed Two Methods, and Four Call Paths Were Untyped — RESOLVED

**Severity:** Low (no runtime failure; the type check meant to catch drift saw none of it)
**Status:** ✅ Resolved 2026-11-13 (tracker REPL-12, owner decision D3), commit `b316ad7`.
**Reviewed:** 2026-11-13, `REVIEW_PHASE1.md` (the six Phase 1 commits `3af6833` to `c2e4154`): nothing blocks a merge.

**Symptom:** none at run time. Py4J calls Scala methods by name, so a method missing from the
Python `ReplBackend` Protocol (`server/repl/src/python/repl_backend_gateway.py`) still works;
what is lost is the one thing the Protocol is for — mypy checking the call sites against the
Scala surface (DESIGN_CHOICES 1.2, "cost accepted").

**Cause:** the staged fill (`b91fb04`) added `sledgehammer_at_command_isar` and
`fill_probe_at_command` to the Scala backend without Protocol entries. Independently, four
paths reached the backend with its type erased, so mypy checked none of their calls even
for methods that had entries: `backend: Any` in `SessionMemoryMixin` and `SessionFillMixin`
(`mem_stats`, `session_phase`, the fill calls), an untyped `session` in
`import_coverage.uncovered_imports`, and `factory(*args)` returning `Any` in `_poll_gateway`.
The server's own factory call, `_create_backend` in `session_manager.py`, had no return
annotation, so the backend it created was `Any` as well.

**Fix:** the two Protocol entries; `backend: ThreadedBackend` in both mixins; a read-only
Protocol with a typed `backend` for `uncovered_imports` (test fakes still pass);
`cast(ReplBackend, …)` in `_poll_gateway`; `_create_backend() -> ReplBackend`. New
`tests/test_backend_protocol_drift.py` reads the Scala sources and the Protocol and compares,
in both directions, the public methods of `ReplBackend` and its four `Backend_*` traits —
names, parameter count, each parameter type and the return type through an explicit mapping
table (an unmapped Scala type fails by name) — and pins the set of mixed-in traits.

**Verified:** against the `4b1af9c` Protocol the comparison reports exactly the two missing
methods, against the new one nothing; negative fixtures (missing entry, wrong count, wrong and
unmapped types) are reported. Renaming one Protocol method per path makes mypy flag
`import_coverage.py:49`, `session_memory.py:144` and `:309`, and `reveal_type` shows the created
backend as `ReplBackend`. Suite 878 → 884 passed (8 skipped); `mypy -p server` 397 → 395 errors,
nothing new (internal notes, 2026-11-13 impl).

---

### Bug 28: Provers Outlived Their Sessions — Close, Abandoned Creations, Stop Order, Process Groups — RESOLVED

**Severity:** High (each path leaves a Poly/ML process running with no owner)
**Status:** ✅ Resolved 2026-11-15 (tracker REPL-17, REPL-18, REPL-19, REPL-20, REPL-21,
SRV-14; owner decision D8 (b)). Commits `e27159d` (fork PR #5 with #6, picked from the
ZhichengHui fork as `f9b8bd4`, author Zhicheng Hui) and `c37ad09` (REPL-18 (c)). The fork's
parallel session creation (its #1) was not picked: sessions start one at a time, the factory
call holding the gateway lock; whether to take it is a merge decision (moved here from
`sessions/gateway_life.py` on 2026-11-27).
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** provers kept running after their session was gone (live: leaked provers after a
failed creation), and while a blocking close ran on the event loop the whole server stopped
answering for up to 65 s. See Bug 5, whose residual "no OS-level reaping" this closes.

**Cause:** six paths. (i) `ThreadedBackend.close` queued `exit()` behind the running call,
waited 60 s and stopped the worker without running it (REPL-17). (ii) Creation registered and
started the session, then called `use_theories`; a throw left the prover with no owner, and a
load that returned `ok = false` was never checked (REPL-18). (iii) A creation abandoned by
`wait_for` after 600 s was never stopped (REPL-19). (iv) `stop_session` unregistered before it
stopped, so a session whose manager thread had died could not be reached (REPL-20). (v)
Provers run in their own process groups (`setsid`) and outlive a killed JVM (REPL-21). (vi)
`_create_session` ran blocking closes on the event loop (SRV-14).

**Fix:** `exit()` runs on its own thread (`threaded_backend._run_exit`); tagged backends and a
reaper (`backend_reaper.py`); `Session_Stop` before `remove_session` (`session_teardown.scala`);
marker-based reaping of every child of the gateway (`process_tree.py`, `GATEWAY_MARK_KEY` in
each child's environment); blocking closes leave the event loop. S3a: `use_theories` returning
`ok = false` fails the creation with the theory and its first error.

**Verified:** the fork's `tests/test_prover_reaping.py` in the container (22 passed); a live
leak probe over six scenarios (`stop_fail`, `prover_killed`, `abandon`, …) leaves no poly; an
abandoned creation returns 2.75 s later and leaves no poly; live
`tests/live/test_seeds_main_server.py::test_repl18_failed_creation_leaves_no_prover` and
`tests/live/test_creation_load_live.py` (a failing proof in the initial theory: the creation
fails, no poly left).

---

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

### Bug 30: The Server Account's Isabelle Preferences Reached Every Session and Build — RESOLVED

**Severity:** Medium on a native host (where someone may have run jEdit as the server
account); Low in the container
**Status:** ✅ Resolved 2026-11-15 (tracker REPL-33), commits `31e01c3` (sessions) and
`f46ca79` (builds).
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** a `skip_proofs`, `quick_and_dirty` or auto-tool setting in
`$ISABELLE_HOME_USER/etc/preferences` changed verdicts and output in every session and every
`isabelle build` the server ran, and made heap-pool images disagree with session starts.

**Cause:** sessions started with the account's preferences (`server_utils.scala:64-65`), and
big-step and the heap pool ran Isabelle's `build`, which reads the same file.

**Fix:** sessions start with `Session_Build.Args(preferences = "")`; the server's own builds
run `isabelle ips_build`, our component tool that is Isabelle's `build` with `prefs = ""`
(`Heap.BUILD_TOOL`).

**Verified:** live `tests/live/test_preferences_live.py` (with `skip_proofs = "true"` in the
file the false lemma still fails, and no image changes) and `tests/live/test_ips_build_live.py`
(with `quick_and_dirty = "true"` in the file big-step still refuses `sorry`; an image built
with the file present is current for `ips_build -n`; the option lists of `build -?` and
`ips_build -?` match). A deliberate run-time option is planned after the round.

---

### Bug 31: A Chunk Was Kept While Its Report Said Error — RESOLVED

**Severity:** Medium
**Status:** ✅ Resolved 2026-11-15 (tracker REPL-11 with D1 and D12, REPL-30, REPL-31),
commits `00f19f2`, `e4cff38` (D12 widened), `a69f508` (REPL-30), `5047afb` (REPL-31). REPL-31
stays at `fixed`: its exception paths have no live trigger.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** `verify_chunk` could keep a chunk in the document and still answer with an
error, so the retry failed with "Duplicate fact declaration". The document reports lost their
report the same way. After a trailing `end`, `step` inserted the command anyway; it failed with
"missing theory context" and stayed in the document.

**Cause:** after a successful report, `verify_chunk`, `step_chunk_report` and `sync_document`
ran `in_proof` (and `open_subgoals` when a proof was open) with no guard, and Python waited
`timeout + 30 s` while the JVM's probes could take 20 s + 20 s. A probe that raised, or a
Python wait that ended first, gave an error while the chunk stayed (REPL-11). `step` had no
check for a theory that had ended (REPL-30), and the insert-then-discard of `probe_transient`
and `verify_chunk` had no `finally` (REPL-31).

**Fix:** one Scala helper runs the post-report probes on a budget Python passes
(`probe_budget_ms`); `verify_chunk` rolls the chunk back and fails with `error_kind`
`probe_failed`, and a failed rollback discards the session (`session_poisoned`); the document
reports keep the report with `proof_open: null`. Python's waits follow one rule
(`backend_waits.py`: each call's JVM budget, two probes and a grace); a job whose wait expires
before it starts is cancelled and never runs. `step` and `verify_chunk` answer "theory
already ended" at once; the transient inserts are removed in a `finally`.

**Verified:** live `tests/live/test_seeds_second_server.py::test_repl11_budget0_verify_chunk_discards_the_chunk`,
`tests/live/test_report_probes_live.py`, `tests/live/test_backend_waits_live.py` and
`tests/live/test_after_end_live.py` (both calls answer within 3 s, the source is unchanged).

---

### Bug 32: Waits Outlived Their Budgets, and a Reset Session Was Taken for Dead — RESOLVED

**Severity:** High
**Status:** ✅ Resolved 2026-11-15 (tracker REPL-23 with D11 and A4, REPL-24 with A-14,
REPL-22), commits `25ae633`, `6fb9488`, `a240c4a`.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** a Py4J read timeout (900 s, while request timeouts had no cap) freed the session's
worker while the JVM call went on, so the next call ran beside it. Budgeted waits could
overrun their budget. A healthy session was discarded as "prover died" after a reset-path
load whose header failed.

**Cause:** the read timeout was a fixed 900 s, below the largest request budget (REPL-23).
`await_stable_snapshot` looped with no deadline, and status reads paired one snapshot's
version with a later `get_state()` (REPL-24, A-14). The cached ML pid survived `reset()`
(REPL-22).

**Fix:** a Py4J network error poisons the session: it is refused, discarded with `error_kind`
`session_poisoned`, and the next call is a 404. Request timeouts are capped at
`ISABELLE_REQUEST_TIMEOUT_CAP` (3600 s), and the read timeout is derived from the configured
budgets (about 4250 s); a lower setting is raised with a warning. Budgeted waits poll
`snapshot.is_outdated` against their deadline and check `session.is_ready` on every poll;
status comes from `snapshot.state`. `reset()` forgets the cached pid. The residual is stated in
the Scaladoc: a mailbox round trip stays unbounded while the manager thread is wedged, with
B-22 and D11 as the backstops.

**Verified:** live `tests/live/test_repl23_live.py` (with a 5 s read timeout configured, the
setting is raised and a 15 s call keeps its session; before, it answered 500 at 5 s and a second
call ran beside it), `tests/live/test_repl24_live.py` (a killed prover ends a 60 s step after
5 s; the session is discarded), and the seed `test_a4_reset_path_keeps_the_session`; unit
`tests/test_repl23_poison_and_cap.py`.

---

### Bug 33: A Warning Failed Every Later Step, and Steps Printed Other Commands' Output — RESOLVED

**Severity:** High (a correct proof was reported as failed)
**Status:** ✅ Resolved 2026-11-15 (tracker REPL-25 with D9, D9-empty and I-4 (d); REPL-27
with D10 (a)), commits `057379c`, `dbffe7b`.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** after a command that warned, every later step failed (live). Every step
re-printed every command's messages, and auto-tool text appeared in later step output.

**Cause:** warnings went into the error buffer, and Python recognised a warning only by a
leading phrase; `output_node_results` printed the whole node (REPL-25). `overlay_query` sent
`Text.Perspective.full`, which made every command visible, so the auto tools ran on every
lemma (REPL-27).

**Fix:** `Repl_Result` keeps warnings out of the error buffer and carries each message's
severity and each own command's PIDE status; a step prints only its own commands; the
verdict is no error message and no `failed` own command; the response has `messages`; a blank
command is a 422. Overlay queries send an empty perspective. What (a) leaves, by Isabelle's
design: a query hosted on a `lemma` runs the enabled auto tools on that lemma only.

**Verified:** live `tests/live/test_repl25_live.py` (a warning then an error fails; a
diagnostic after a warning succeeds), the A-6 seed and the D10 phase B seed (3 of 3); every
query operation answers (M3); the drift test covers `Repl_Result`.

---

### Bug 34: Sledgehammer's Own Outcome Was Discarded — RESOLVED

**Severity:** Medium
**Status:** ✅ Resolved 2026-11-15 (tracker REPL-29, I-4 part b), commit `c1c2ec4`.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** when preplay timed out, the answer was `proved` with method text ending
"(> 1.0 s, timed out)", which does not paste as a proof.

**Cause:** `REPL.ML` dropped what `run_sledgehammer` returns, and the classifier read the
printed line, which it did not strip of the preplay suffix.

**Fix:** `REPL.ML` appends Sledgehammer's own `outcome=`, the first `method=` (its sendback
text, read before cleaning, so never with a preplay suffix) and `preplay=timed_out`;
`classify_sledgehammer` reads them, with the regex as a fallback; both responses carry
`preplay`. A preplay-timed-out proof counts as found, and its clean method is patchable (owner
O4).

**Verified:** unit `tests/test_repl29_sledgehammer_outcome.py`; live
`tests/live/test_repl29_live.py` (a found proof's method pastes; no proof gives `none`). A live
preplay timeout was not produced.

---

### Bug 35: Reports and Queries Left Out What They Knew — RESOLVED

**Severity:** Medium
**Status:** ✅ Resolved 2026-11-15 (tracker REPL-5 with D4a, REPL-26, REPL-32 with A-17),
commits `76c97a4` (a port of the `replace_document` hunk of fork `1532f42`), `0e23b26`,
`a7cabd2`.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** an incremental sync reported only the re-processed tail, so the LSP MCP lost the
diagnostics above an edit and a fill job missed a `sorry` above it (REPL-5, also A-15). A
theory-name mismatch on the report paths answered `success=false` with no error and no
commands (REPL-26). `global_facts` returned an arbitrary subset of ancestor facts (REPL-32).

**Cause:** the sync report started at the edit; a report that ended before any command
dropped the header's errors; `global_facts` did not separate the theory's own facts from its
parents'.

**Fix:** the sync report covers the whole node (`since_line = 1`), so `success` and
`used_sorry` cover the whole file; a report with no commands carries the header-processing
errors, and the mismatch error names both theories; `global_facts` lists the theory's own facts
first (`Facts.dest_static` against the parents' tables), then ancestors up to the limit.

**Verified:** live the D4a part A seed and
`test_d4a_a_fill_job_finds_a_sorry_above_an_edit`; the seed
`test_a7_name_mismatch_carries_an_error` and unit `tests/test_repl26_header_error.py`;
`tests/live/test_global_facts_live.py` (limit 5: before `exE, exI, ext, mp, sym`, after
`my_fact` first).

---

### Bug 36: Document Loads Emptied the Session Before They Validated — RESOLVED

**Severity:** Low–Medium (the caller's theory was emptied with no warning)
**Status:** ✅ Resolved 2026-11-15 (tracker SRV-13 with D6, SRV-22, FILL-1 with D5 and B-23
C3), commits `dc06efe`, `7b1e341`, `d4ec9c2` and `bd53a51`.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** a `PUT …/document` with no theory header and no `thy_name`, or with
`"timeout": null`, emptied the session and then failed (the second with a 500). The fill job's
chunk mode started on a chunk `verify_chunk` had discarded, and its split pass reloaded the
chunk through `load_document`, which emptied the caller's primary session.

**Cause:** `load_document` reset the backend before it derived the theory name or resolved the
timeout; fill chunk mode had no document of its own to load.

**Fix:** one helper derives the theory name (from `thy_name`, else the header by the canonical
parse) before any backend call, and a null timeout means the default; fill chunk mode is
removed (`mode` is `Literal["document"]`, "chunk" is a 422), and a timed-out load starts no
job.

**Verified:** unit `tests/test_load_document_name.py` (no reset, the previous document intact;
the null timeout) and `tests/test_fill_d5.py`.

---

### Bug 37: Two Fill Jobs Ran on One Session — RESOLVED

**Severity:** Medium (a false lemma was patched with another text's proof)
**Status:** ✅ Resolved 2026-11-15 (tracker FILL-3), commits `2d3539d` and `3d72070`.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** two `fill_sorries` POSTs on one session both started; the first job reported the
second text's goal as `proved` and patched it into its own false lemma (live, second
isabelle-pide-ai audit K-3).

**Cause:** the route checked for a job, awaited the document load, and registered the job only
afterwards.

**Fix:** the route marks the session as loading in the same event-loop step as the job check,
refuses a second POST with 409 `fill_in_flight` before its load, and clears the mark in a
`finally`.

**Verified:** unit `tests/test_fill3_guard.py`; live, the R4 race: the second POST is refused in
0.02 s with no load, and the first job's row is `false` (genuine nitpick) on its own goal. A
`PUT …/document` during the load remains FILL-2.

---

### Bug 38: A Run Kept by an Incremental Document Load Had No Bound — RESOLVED

**Severity:** Medium (one core per kept run, on the shared server taken from every user)
**Status:** ✅ Resolved 2026-11-15 (tracker SRV-23, owner decision B-23 (B), C2 and C4),
commit `a4e369b`.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** after a timed-out incremental `PUT …/document`, the kept command went on using a
core after the request returned, and nothing showed it (live). It stopped only when its line
was edited, the file was reset or closed, or the session was reaped. Any client reaches this
with two calls.

**Cause:** the sync path keeps a timed-out command by design (Bug 15's named exception: a
replace has no single insert to discard), and nothing bounded or recorded it.

**Fix:** the session records `background_since` after a timed-out sync (cleared by the next
settled load; shown in `GET /sessions`, `GET /sessions/{id}` and `GET /memory`). The cleanup
sweep resets the document of a session whose kept run is older than `ISABELLE_KEEP_MAX_S`
(default the request cap) and that has no call in flight, leased or not; the session stays,
and its next load says why it starts fresh. This is B-23's exception to "leased sessions are
never evicted". Left open (PENDING): a request that arrives during that reset runs beside it.

**Verified:** live `tests/live/test_seeds_second_server.py::test_srv23_a_kept_run_is_stopped_by_the_bound`
(a 20 s bound: the looping run gains no CPU over 4 s after it, the field clears, the next load
names the bound); unit `tests/test_kept_runs.py` (8).

---

### Bug 39: Two Requests on One Session Interleaved Call by Call — RESOLVED

**Severity:** Medium (wrong results on correct input; no verdict was forged)
**Status:** ✅ Resolved 2026-11-15 (tracker SRV-26, owner decisions L1–L4 (a)), step S18.
**Reviewed:** 2026-11-15, `REVIEW_IMPL_ROUND2.md` (the 38 commits `d087c48` to `898d42e`, plan steps S0–S18); its findings went into round 3 (Bugs 40–47).

**Symptom:** live, 21 trials each, on one session: a `POST …/commands` sent while a reset-path
`PUT …/document` ran failed with "Cannot make edits without entering theory" in 19 trials; a
lemma statement and a `by simp` sent together both succeeded while the lemma reported no
subgoal in 17.

**Cause:** a session runs each backend call on one worker thread, so single JVM calls never
overlap, but operations of several calls did: `load_document`'s reset, `enter_thy` and step;
`execute_command`'s step and subgoal read; `enter_thy`'s header; the checkpoints; S16's sweep
reset. Nothing in Python kept a second request out of them, both wrote the bookkeeping, and the
read routes did not mark the session busy (REPL-17's read-route path).

**Fix:** `server/app/services/session_ops.py`: one `asyncio.Lock` per session. `run_op` (the
routes, the fill probe and loads, the sweep) and `start_op` (the fill job's sledgehammer step,
which shields its future) take it with the call's own wait budget, claim `in_use`, run the
operation in a thread and release both in the future's done-callback, so the lock follows the
thread, not the awaiting coroutine. A wait that expires answers 409 `error: "session_busy"`
with `Retry-After: 5`. The sweep skips a busy session. The memory probe and the death check
stay outside the lock.

**Verified:** live `claude-work/2026-11-15-impl-session-op-lock/race_probe.py`: after the fix 0
of 21 in both scenarios (on a second server with the sweep pushed out; see below);
`tests/live/test_op_lock_live.py`; unit `tests/test_session_ops.py` (order, a busy 409 that
runs nothing, `in_use`, a cancelled request keeps the lock until its thread ends, two sessions
independent, and an AST gate over the routes and the fill job that flagged all 23 pre-fix call
sites). **Not fixed here:** the sweep's dead-pid check discarded a healthy session twice in
7 minutes of reset-heavy load on the second server (the old pid vanishes during a reset):
REPL-22's Python half, scheduled with fork #3 at the merge.

---

### Bug 40: The Strict Guard Missed Quoted, Escaped and Antiquoted ML — RESOLVED

**Severity:** High (in the strict mode a submitted text could run ML and forge its verdict)
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-24, reopened by the implementation review
IR-1 to IR-3 and IR-15), round 3 step U1, commit `2d11ff9`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51. Step U1 itself was audited by no reviewer (the review agent for U1–U3 stopped before it read any code): it rests on the builder's evidence, and the owner read the patch and accepted it (O20, 2026-11-16).

**Symptom:** live, with a harmless marker, nine texts ran ML through `verify_chunk` past the
2026-11-15 guard: a method name given as a string (`("tactic" ‹…›)`, `"\116actic"`,
`"Pure.raw_tactic"`), `@{ML_def …}` and fourteen sibling antiquotations, a back-quote escape
that ended the guard's alt-string early, and `@{lemma … by (tactic …)}` inside `text`.

**Cause:** the guard's lexer did not follow Isabelle's escapes inside strings and
alt-strings, compared method names only as bare identifiers, and listed ML antiquotations by
name.

**Fix:** one lexer for literals (`input_guards._lex_literals`) with Isabelle's escapes; a
string whose whole decoded content names `tactic` or `raw_tactic` is refused; every `ML*` /
`define_ML*` antiquotation by pattern (`ML_text` excepted) and `@{lemma}` are refused. The
guard is a verdict filter for the strict mode, not a security boundary (Bug 12's correction).

**Verified:** live `tests/live/test_guard_round3_live.py` (before: nine routes 200; after:
422 on `verify_chunk`, `commands`, `document` and big-step); the guard's literal and comment
boundaries equal Isabelle's `Token.explode` on the unit tables and 200 corpus theories
(`tests/live/test_guard_lexer_differential_live.py`); unit `tests/test_guard_round3.py`.

---

### Bug 41: Every Prover Saw the Server's Environment — RESOLVED

**Severity:** High (any client read the gateway's Py4J token and any variable of the server
account, with no ML)
**Status:** ✅ Resolved 2026-11-16 (tracker REPL-34, IR-4, IR-16; owner V1), step U2, commit
`825f8ef`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51. Step U2 itself was audited by no reviewer (the review agent for U1–U3 stopped before it read any code): it rests on the builder's evidence, and the owner read the patch and accepted it (O20, 2026-11-16).

**Symptom:** live, `@{file "$IPS_GATEWAY_TOKEN/x"}` printed the token in an error, and
lease-free big-step expanded `$ISABELLE_POOL_SIZE` in a path.

**Cause:** every `isabelle` process the server started (gateway, big-step, heap-pool builds)
inherited the server's whole environment, and Isabelle expands `$VAR` in paths.

**Fix:** every `isabelle` child gets only `HOME`, `PATH` and `USER`/`LOGNAME`
(`server/app/core/isabelle_env.py`); Isabelle's launcher rebuilds its settings from files.
The Py4J token and the `ISABELLE_*` settings reach the gateway as one JSON line on its stdin;
Scala reads them through one object, `Repl_Settings`. Big-step finds `isabelle` through
`$ISABELLE_HOME`, as the gateway and the heap pool already did.

**Verified:** live `tests/live/test_isabelle_env_live.py` (no expansion on small-step and
big-step of an `ISABELLE_*` setting, a plain variable and the admin token; `threads=8` still
gives at least 18 prover threads) and `tests/live/test_gateway_token_live.py` (three malformed
stdin messages refused).

---

### Bug 42: Big-step Verified Cheats — RESOLVED

**Severity:** High (a theory proving `False` was reported verified)
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-27, SRV-25; owner S3f-D1 to D4), steps U3 and
U14, commits `ad4e278`, `c81b9cd`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51. Step U3 was audited by no reviewer (the owner read the patch and accepted it, O20); U14 was reviewed, and U3's reopening (IR-20) is Bug 48, reviewed.

**Symptom:** live, two crafted `field` values made the build accept `lemma "False"` (an
injected `quick_and_dirty` or `skip_proofs` in the ROOT), and `../escaped_probe` as
`theory_name` wrote outside the build directory. A theory that switched on `quick_and_dirty`
itself had its `sorry` accepted; `code_pred [skip_proof]`, `[[smt_oracle]]`, `eval` over an
unsound setup and unnamed theorems passed as well.

**Cause:** big-step wrote the request's `field` into the ROOT unvalidated, and trusted the
build's own verdict, which accepts every oracle.

**Fix:** `field` must be a session name and `theory_name` a short identifier (422 otherwise;
`write_root` refuses quotes). In the strict mode the build also runs a server-written check
theory with a per-build nonce (`services/strict_check.py`), which embeds
`server/repl/src/ml/IPS_Strict.ML`: Isabelle's lexer refuses `sorry`, `\<proof>` and the
words `quick_and_dirty`, `skip_proof`, `smt_oracle`, `eval`, `normalization`, `inductify` in
every spelling, and unnamed top-level goals; a walk over every stored fact refuses any
oracle, quickcheck's generator equations excepted. In the permissive mode big-step is a plain
build (S3f-D6).

**Verified:** live `tests/live/test_bigstep_inputs_live.py`;
`tests/live/test_s3f_strict_bigstep_live.py` (13 cheat routes refused with the check's
message, the honest constructs verified); unit `tests/test_s3f_check_theory.py`.

---

### Bug 43: Small-step Reported Sorried and Laundered Proofs as Clean — RESOLVED

**Severity:** High (a training pipeline could learn the shortcut)
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-33; owner O9 (a), O10 (a), O13 (a), the door
with Isabelle's lexer), step U16, commit `2512255`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51.

**Symptom:** live, a `sorry` step answered `success: true` with no flag (case s1). A lemma
`g: "(2::nat) = 3"` proved from an earlier chunk's `lemma h: "False" sorry` met the "genuinely
proved" contract: `success`, no open proof, `used_sorry: false` (case s2, both modes). The
in-text cheats of Bug 42 passed small-step too.

**Cause:** `used_sorry` read only the chunk's own commands, a step carried no flag at all, and
nothing looked at what the stored facts rest on.

**Fix:** every session loads `IPS_Strict.ML` with its wrapper theory. Around each step, chunk
or document (`services/strict_steps.py`), REPL.ML's `strict_before` runs on the command before
it (the strict door findings, the theory's own fact names) and `strict_after` on its last
command (the facts it added that rest on an oracle). Strict mode: a cheat word or an unnamed
goal is 422 `strict_refused` before anything runs (a document: after its load, then reset);
`sorry` stays a flagged placeholder; any other oracle fails the step, which is rolled back
(`error_kind: "oracle"`). Both modes: `used_sorry` and `oracles` on step, chunk and document
results, following dependencies. Permissive: an unnamed result reads the theory's `sorry`
state (O13).

**Verified:** live `tests/live/test_u16_small_step_strict_live.py` (14 cases: the door on
three routes, s1, s2, honest controls, instances, interpretations, contexts and locales, a
strict document, `fill_sorries` in the strict mode, permissive O10 and O13); unit
`tests/test_srv33_strict_steps.py`. A strict failure on a non-`sorry` oracle is unit-tested
only: every route to one that is known is a door word or the ML guard.

---

### Bug 44: The API Reached Beyond Its Users — RESOLVED

**Severity:** High under the permissive default (a web page, the network or a Docker client
could run ML)
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-32, IR-17; owner O7 (b), O8 (c), O11 (a),
O12 (a), MD0 to MD2), step U15, commits `d2bbae4`, `4f354ff`, `4fe490d`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51.

**Symptom:** CORS echoed any origin with credentials (live preflight), TCP bound `0.0.0.0` by
default, compose published four ports on every interface and mounted the checkout read-write
for a root container.

**Fix:** CORS admits only `ISABELLE_CORS_ORIGINS` (none by default); TCP binds `127.0.0.1` by
default; compose publishes on `127.0.0.1` and mounts the checkout read-only, with writable
binds for what the container writes. `ISABELLE_SERVER_UDS` serves the API on a Unix socket
whose directory admits only its group (`server/app/core/uds.py`: the directory checked with
`lstat`, a stale socket replaced, a live one refused); the client, both MCPs and the
evaluation scripts connect through it. `docs/INSTALL_MANUAL.md` B9 gives the steps for an
account of its own (written, not tested here). Then the default became permissive, the
server reports `ml_mode`, and the evaluation scripts stop on a permissive server unless given
`--allow-permissive`.

**Verified:** the full live layer under the read-only mount; live `tests/live/test_uds_live.py`
(a second server on a socket serves the client and both MCPs, holds no TCP port, refuses
`nobody` at the directory and admits `nobody` in the group); unit
`tests/test_srv32_exposure.py`, `tests/test_srv32_uds.py`, `tests/test_srv32_mode.py`.

---

### Bug 45: A Step Claimed Commands It Did Not Add, and a Block `end` Ended the Theory — RESOLVED

**Severity:** High (wrong verdicts on ordinary input)
**Status:** ✅ Resolved 2026-11-16 (tracker REPL-35, REPL-36), steps U4 and U5, commits
`8f80bd8`, `3bbf47e`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51.

**Symptom:** live, `xyz` sent after `lemma a: "True" by simp` answered `success: true` with no
message (it joined the previous command, which Isabelle re-parsed). After `context begin end`
every later step and chunk was refused as "theory already ended".

**Cause:** a step counted only commands that start at its own line; "theory ended" was "the
last command is `end`", which a block `end` also matches.

**Fix:** a command is the step's own when its span has a proper token at or after the
insertion offset (`Document_Utils.own_command`); "theory ended" means the node holds the
theory's own `end`, found by block depth from Isabelle's span predicates
(`theory_end_offset`, `node_theory_ended`).

**Verified:** live `tests/live/test_own_commands_live.py`, `tests/live/test_theory_end_live.py`.

---

### Bug 46: A Failed Sledgehammer Reconstruction Counted as Proved — RESOLVED

**Severity:** High for the fill job (its Isar retry never ran); Medium for `/sledgehammer`
**Status:** ✅ Resolved 2026-11-16 (tracker REPL-37), step U6, commit `3a5a0af`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51.

**Cause and fix:** `outcome=some` with no method (a one-liner whose reconstruction failed) was
classified `proved`; it is now `none`, so `/sledgehammer` answers no success and the fill job
retries with Isar proofs. REPL.ML reads the preplay flag from the reported method's own line.
No live trigger was found; the fix rests on the code and unit tests.

---

### Bug 47: Waits, Locks and Discards Around a Request — RESOLVED

**Severity:** Medium to Low (wrong state reports, pinned workers, a discarded healthy session)
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-28, SRV-29, REPL-38, SRV-30, FILL-4, SRV-31,
REPL-39, SRV-34), steps U7 to U12 and the owner's 6b fix, commits `18768f5`, `9b751b2`,
`0e80273`, `9ce993b`, `d2e21a0`, `d0fea8c`, `5d8ccc0`, `378eca7`.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3.md` (`898d42e` to `878b8c5`, steps U0–U16 and SRV-34); its findings are Bugs 48–51.

**What was wrong and what changed:**
- a poisoned session stayed in the pool on routes without the memory hooks: one handler now
  discards it and answers 404 `session_poisoned` (SRV-28);
- the kept-run sweep reset a document whose run had already finished: it asks the node first
  (`node_settled`; SRV-29);
- an outdated snapshot counted as settled at the deadline: it no longer does, and
  `replace_document` refuses one (REPL-38);
- the derived Py4J read timeout missed several waits: every row of `WAITS` maps to a budget
  (SRV-30);
- a fill step and `/sledgehammer` took the global slot before the session lock: the lock comes
  first (FILL-4);
- phase reads were never cancelled, reports were read after the lock was released, and read
  getters had no wait: all three bounded (SRV-31); `post_report_probes` treats every non-fatal
  exception as a probe failure (REPL-39);
- the memory sweep took a session mid-reset for dead (its old pid was gone) and closed it
  under the request, which answered 404 or hung: the sweep skips a session in use (SRV-34;
  PENDING §2 6b, which had hit four of five full live runs).

**Verified:** live `tests/live/test_kept_run_finished_live.py`,
`tests/live/test_srv34_sweep_live.py` (before: a load got 404 after 22 s; after: passed
twice), the full live layer (108 passed); unit tests per row.

**Correction (2026-11-16, round 3 review IR-23, IR-29):** SRV-28 was not fully resolved here:
a poisoned post-step read on `POST …/commands` still answered 500 and kept the session, and a
poisoned session could be leased again. See Bug 50.

---

### Bug 48: Big-step Verified a Theory It Never Read — RESOLVED

**Severity:** High (a forged verdict, both modes)
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-27, reopened), fix round V1, commit `ebc60cc`;
found by the round 3 review (IR-20).
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3_ROUND2.md` (`878b8c5` to `af9fa51`, fix round V1–V11); its findings are Bugs 52–53.

**What was wrong:** a `theory_name` that Isabelle declares global (`Main`, `Complex_Main`,
`Pure`) made the build session's `theories "Main"` resolve to the library's theory. The
submitted file was never read, the build succeeded, and big-step answered
`theory_verified: true` for `lemma bad: "False" by simp`, in both modes.

**What changed:** big-step refuses those names with 422 `theory_name_refused` before writing
anything. The names come from Isabelle's own table (`Sessions.Structure.global_theories`)
through the component's tool `isabelle ips_global_theories`, read once per server process.
The strict check imports the theory session-qualified and fails unless its long name is the
build session's. A theory named like a library theory it imports (`List`) cannot be imported
by any theory (Isabelle allows one theory of a base name per ancestry, `Pure/context.ML`), so
strict mode cannot check it; the answer now says so, and permissive mode builds it.

**Verified:** live `tests/live/test_ir20_global_theory_live.py` (before: six global names
verified; after: 422 in both modes); the big-step live suites; unit
`tests/test_ir20_global_theories.py`.

---

### Bug 49: Strict Mode Still Passed Unproved Claims — RESOLVED

**Severity:** High (verdicts for training and evaluation)
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-33, REPL-35, SRV-23), fix round V2 to V6,
commits `efc775e`, `5f576a6`, `696ee91`, `0d5add4`, `a10b639`; found by the round 3 review
(IR-18, IR-19, IR-21, IR-22, IR-24, IR-36 to IR-39); owner O15 (a) and Q1.
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3_ROUND2.md` (`878b8c5` to `af9fa51`, fix round V1–V11); its findings are Bugs 52–53.

**What was wrong:**
- `lemma "":` (also `shows "":`, `"" [simp]:`) passed the unnamed-goal door: a claim resting on
  `sorry` read as genuinely proved on every route and in big-step, and O13 missed it;
- a malformed step stayed in the document, and the door lexed the next step alone while PIDE
  lexed it after the open comment, so a hidden unnamed claim passed;
- a failed proof made the oracle walk raise: the door's findings were lost (a strict
  document kept `by eval`), an honest failure read as `probe_failed` with a Java trace
  (strict) or `used_sorry: true` (permissive), and a timed-out strict load ran unchecked;
- a step that closed a string an earlier failed step left open answered success.

**What changed:**
- unnamedness is read with Isabelle's own theorem grammar over the keyword kind
  `thy_goal_stmt`, and a binding Isabelle reads as empty is unnamed (V2);
- a failed proof is a `failed` row of the walk (V3);
- in strict mode a failed step is rolled back in the same call, the door also reads the step
  as PIDE parsed it, and a straddling token counts as the step's own (V4);
- a strict document keeps Isabelle's errors and is reset on a door finding, an oracle, a
  check that could not run or a timeout; the fill input is refused (V5);
- the fact names a step compares against stay in the prover (V6: 1.00 s to 0.54 s a step
  after 25 datatypes).

**Verified:** live `tests/live/test_round3_review_strict_live.py` and the strict big-step
cheat table (each case failed before its fix); the full live layer; unit
`tests/test_srv33_strict_steps.py`.

**Later (2026-11-17):** the review of this fix round found three more strict wrong answers
(IR-40 to IR-42: a step swallowed by an open comment, a `report: false` document emptied, a
reset masked by a probe failure). They are fixed in Bug 52.

---

### Bug 50: Poisoned Sessions and Slot Waits — RESOLVED

**Severity:** Medium to Low
**Status:** ✅ Resolved 2026-11-16 (tracker SRV-28, FILL-4, SRV-34), fix round V7 and V10,
commits `5be630d`, `0a1f8e9`; found by the round 3 review (IR-23, IR-29, IR-31, nits).
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3_ROUND2.md` (`878b8c5` to `af9fa51`, fix round V1–V11); its findings are Bugs 52–53.

**What changed:**
- a poisoned post-step read on `POST …/commands` reaches the memory hook and is discarded on
  that call (it answered 500 and stayed in the pool);
- a poisoned session is never leased again: the reuse scan skips it, the release discards
  it, the sweep discards a released one; the fill job names a poisoning;
- a session is `in_use` while its operation waits for a sledgehammer slot; the interactive
  slot wait ends at the request's wait with 409; a 409 names a running fill job;
- a slot taken for a fill step that never started is released; SRV-34's sampler judges the pid
  it scanned.

**Verified:** unit `tests/test_ir23_ir29_poisoned.py`, `tests/test_ir31_slot_wait.py` (every
case but one failed before); live sledgehammer, fill and op-lock modules.

---

### Bug 51: The Admin Page, Probe Hosts, Waits and Cost — RESOLVED

**Severity:** Medium to Low
**Status:** ✅ Resolved 2026-11-16 (tracker REPL-36, REPL-38, SRV-30, SRV-31), fix round V8 to
V10, commits `4808009`, `64007d2`, `0a1f8e9`; found by the round 3 review (IR-26, IR-30,
IR-32 to IR-34); owner O17 (a).
**Reviewed:** 2026-11-16, `REVIEW_IMPL_ROUND3_ROUND2.md` (`878b8c5` to `af9fa51`, fix round V1–V11); its findings are Bugs 52–53.

**What changed:**
- `/admin` no longer carries the admin token, which listed every lease id; the console asks
  for it and keeps it in the tab's sessionStorage (IR-26);
- the state queries host before the theory's own `end`, from one current snapshot, never the
  previous version (IR-30, IR-33, IR-34);
- every read's Python wait covers the JVM's snapshot waits, and an explicit timeout is a floor
  (IR-33);
- the wait table has a row for every backend call the server makes, tied to the code and the
  Protocol by a test (IR-32).

**Verified:** unit tests per row; the full live layer. IR-30 has no API observable (the
queries that skip the end read theory-level data).

**Not changed (owner):** IR-25 (no Host allowlist, O16: a browser that can reach the port is
inside the trusted network), IR-27 (the turnkey image, O18) and IR-28 (the MCP-comparison
arbiter, O19).
**Later:** Bug 56 changed both. IR-27: the turnkey run lines publish on `127.0.0.1` with
`ISABELLE_SERVER_HOST=0.0.0.0` (audit F8, DEPLOY-1). IR-28: the arbiter records the server's
`ml_mode` with every score and matches the exact target name (audit F7, EVAL-2; its gate was
removed again, G1).

---

### Bug 52: Strict Mode Answered Wrongly After the Fix Round — RESOLVED

**Severity:** Medium (verdicts for training and evaluation)
**Status:** ✅ Resolved 2026-11-17 (tracker SRV-33, REPL-35), fix round W1 to W6, commits
`e7d1f3b`, `33b967a`, `a16f69f`, `4e6009c`, `b703a8c`; found by the review of the round-3 fix
round (`REVIEW_IMPL_ROUND3_ROUND2.md`: IR-40 to IR-42, IR-44, IR-45, IR-48 to IR-51); owner O21
("success: false") and "New field" for IR-44.
**Reviewed:** 2026-11-17, `REVIEW_IMPL_ROUND3_ROUND3.md` (`af9fa51` to `710a058`, the W round); its findings are Bug 54.

**What was wrong:**
- a step inserted after an unclosed comment became part of it: no own command remained, and
  the step answered success for a claim that never ran (strict after a document with an
  open-comment tail; permissive after one failed step);
- the strict rollback flag reached every `Session.step`, so a strict `PUT …/document` with
  `report: false` (the API default) was emptied on any Isabelle error;
- a document whose post-report probe failed answered success after the strict check had reset
  it;
- smaller: a failed permissive step read its flags from no text; a reset or a pre-step query
  that failed was not handled as such; a wait that expired while the backend ran left a strict
  text unchecked; a rolled-back step still answered its subgoals; a fact resting on a failed
  proof set `used_sorry` with no reason.

**What changed:**
- a step or chunk must start at a token boundary as PIDE reads the node; otherwise it fails
  with a plain error (strict rolls it back, permissive keeps it; W4);
- only the step route and the header step ask Scala to roll back a failed step (W1);
- the strict verdict is applied before the probe override; rolled-back reads are void;
  errors keep an exception's first line (W2);
- the walk's edge cases: PIDE's text for a failed permissive step, a failing reset poisons, a
  strict running-timeout discards the session, a failed pre-step query is a check that could
  not run (W5);
- `failed_proofs` on step, chunk and document responses (W6).

**Verified:** live `tests/live/test_round3_review2_live.py` (each seed failed before its fix);
unit `tests/test_ir41_rollback_flag.py`, `tests/test_ir42_ir50_ir51.py`,
`tests/test_w5_strict_walk.py`; the full live layer.

---

### Bug 53: Fill, Sweep, Waits and Shutdown Edge Cases — RESOLVED

**Severity:** Medium to Low
**Status:** ✅ Resolved 2026-11-17 (tracker SRV-34, FILL-4, REPL-38, REPL-11), fix round W2a,
W3, W7 to W9, commits `2cab4df`, `f5f2308`, `9cfd253`, `0ed55f3`; found by the same review
(IR-43, IR-46 to IR-47, IR-52 to IR-59) and, for `close()`, while gating W2.
**Reviewed:** 2026-11-17, `REVIEW_IMPL_ROUND3_ROUND3.md` (`af9fa51` to `710a058`, the W round); its findings are Bug 54.

**What changed:**
- a prover that dies while its fill step is parked for a slot is discarded by the sweep again
  (IR-43);
- `ThreadedBackend.close()` skips a queued job whose caller had cancelled it; answering it
  raised `InvalidStateError`, so `close()` left before `exit()` and the prover was not stopped
  (found as a flaky gate test; REPL-11's D12 cancel, `e4cff38`);
- the fill job's split-pass reload is checked in the strict mode (IR-47); an outdated
  snapshot skips a fill target with its reason (IR-53); a finished job no longer clears a new
  job's busy flag (IR-56);
- an outdated snapshot answers 409 `snapshot_outdated` on every route (IR-52); the slot wait
  shares the request's deadline and answers `sledgehammer_slots_busy` (IR-55); the report
  waits include the snapshot waits (IR-57); every backend Protocol method has a waits row or
  a "not called" entry (IR-54);
- the admin console escapes `'` (IR-59); CLAUDE.md's lease and discard paragraphs (IR-58).

**Verified:** unit `tests/test_ir43_parked_dead_prover.py`, `tests/test_w7_fill.py`,
`tests/test_w8_waits.py`, `tests/test_backend_waits.py` (close), `tests/test_ir26_admin_console.py`
(esc run in node); each failed before its fix. No live test for the outdated snapshot, which
cannot be produced on demand.

---

### Bug 54: A Step's Borrowed Flags and a Silent Fill Reset — RESOLVED

**Severity:** Low
**Status:** ✅ Resolved 2026-11-17 (tracker SRV-33), fix round X1 and X2, commits `25e75a0`,
`9b5e276`; found by the review of the W round (`REVIEW_IMPL_ROUND3_ROUND3.md`: IR-60, IR-61);
owner, 2026-11-17: a failed split-pass reload ends the job in error, its results kept.
**Reviewed:** 2026-11-17, `REVIEW_CALLER_REPORTING.md` (`710a058` to `cfe16bf`: round X and the caller-contract rounds).

**What was wrong:**
- a permissive step the backend did not keep (a timeout rolled it back, or nothing was
  inserted after `end`) read its flags from the previous step's commands, since after a
  rollback `last_insertion_offset` is the previous step's start: after `lemma a: "True" sorry`,
  a timed-out step answered `used_sorry: true` (a W5 regression);
- a strict split-pass reload that timed out was named "reload refused by the strict check",
  and the document reset that comes with every strict refusal of the reload was reported
  nowhere; the job ended `done`.

**What changed:**
- Scala's step result says whether the step's text is in the node (`Repl_Result.in_node`:
  inserted and not discarded), and the walk reads a failed step's flags only on that word,
  not on the mode (X1);
- the reload's check raises every refusal with a text that says what stopped it and that the
  document was reset; the split rows carry that text, and the job ends `status: "error"` with
  it in `error`, its rows and `patched_text` kept, the splits reverted (X2).

**Verified:** live `tests/live/test_round3_review2_live.py` (a timeout and a step after `end`,
permissive; both failed before the fix; a strict control); unit `tests/test_ir60_not_kept_step.py`,
`tests/test_ir61_split_reload.py` (each failed before its fix); the full live layer. No live
test reaches the split pass, so X2 rests on unit tests.

---

### Bug 55: Answers That Did Not Tell the Caller What Happened — RESOLVED

**Severity:** High (callers are training and evaluation harnesses and agents; a wrong answer
makes them retry blindly or build on a state that is gone)
**Status:** ✅ Resolved 2026-11-17 (tracker SRV-35), rounds K1, C1 to C4, commits `623e83b`,
`744853a`, `95324ff`, `068a490`, `473ab74`; found by the caller-reporting audit
(`claude-work/2026-11-17-plan-caller-reporting-and-features/AUDIT.md`, G1 to G47, four
reviewers by layer, the worst reproduced live); owner's rule and answers (structured fields,
roll back a rejected header in both modes, refuse a rollback past a document load).
**Reviewed:** 2026-11-17, `REVIEW_CALLER_REPORTING.md` (`710a058` to `cfe16bf`). Its findings CR-1 to CR-6 were fixed on 2026-11-19 (`d342e7d` to `9f5be55`) and confirmed by the full-operation review (`REVIEW_FULL_OPERATION.md`, 2026-11-19), except CR-4's release half, which became F11 (Bug 56).

**What was wrong (the worst):** a rollback that removed nothing, an invalid theory name and
sledgehammer with no goal answered success or "no proof found"; a rollback after a document
load emptied the document and answered success; a theory header without imports gave a 500
with a Java stack and wedged the session; a rejected header could never be corrected; a failed
chunk had `error: null`; a session the server ended gave the same 404 as a typo; the MCP turned
every 409 into "busy, retry" and ignored a load's own verdict.

**What changed:** every failure answer is `{error, detail, state, retry}` (+ `retry_after_s`),
by one builder and enforced by a test (K1); the C1 to C4 rounds fixed each finding (see the
NOTES table of `claude-work/2026-11-17-impl-caller-reporting/`).

**Verified:** unit `tests/test_caller_contract.py`, `tests/test_caller_contract_c2.py` to `_c4.py`;
live `tests/live/test_caller_reporting_live.py` (each case answered wrongly before, apart from
G8 by reading); the full live layer after each round (167, 172, 174 passed).

---

### Bug 56: The Merge Gate — Fill Splits, Evaluation, Deployment, Builds and Four Answers — RESOLVED

**Severity:** High (a fill result that says `proved` for text that keeps `sorry`; evaluation
scripts that count failed steps; a turnkey server nobody can reach; a build that keeps running
after "timed out"; a live layer that passed a server unable to close sessions)
**Status:** ✅ Resolved 2026-11-20 (reviewed; on local `main` since `a787dbf`). F3–F14 were fixed on 2026-11-19 (tracker FILL-5
to FILL-7, EVAL-1, EVAL-2, DEPLOY-1, SRV-38 to SRV-42, TEST-3; commits `9909369` to `e4c5429`) and
re-audited the same day (`REVIEW_FULL_OPERATION_ROUND2.md`): F3, F6, F8, F10 and F12–F14 fixed;
F4, F5, F9 and F11 fixed with gaps; F7 partly. The round G1–G6 (2026-11-20, `b62b805` to
`ae6e322`) answers the gaps; the reviewer's audit of it (`claude-work/2026-11-20-verify-findings/AUDIT_G1_G6.md`)
found G1–G6 done as asked, with one residue, R1 (Medium, permissive only: the arbiter's comment
stripper does not know string or cartouche literals), tracked as EVAL-23. Found by the full-operation audit
(`claude-work/2026-11-19-audit-full-operation/`, F3 to F14), the merge gate the owner set for
the branch (`REVIEW_FULL_OPERATION.md`). The strict-only findings F1 and F2 are SRV-36 and
SRV-37: recorded, not fixed (the step-by-step strict mode is frozen).

**What was wrong:** a split leaf proved by an Isar proof or an `apply` chain was written back as
`subgoal sorry` (F3), and leaves were handed out by count, so a text's own `subgoal sorry`
lines took a split's results (F4); a parallel job left helpers leased and its workers running
after an error (F5); the small-step eval scripts accepted any failure whose text lacked the
word "error" (F6); the arbiter scored without the server's mode (F7); the turnkey run line
reached nothing (F8); a timed-out build left its Poly/ML process running (F9); the live layer
swallowed a failed close (F10); a fill job's cancel returned while its step held the session
(F11); a `report: false` load that timed out said `kept` (F12); `reuse_dirty: false` handed out
used sessions (F13); a second `enter_theory` with imports looped (F14).

**What changed:** see the tracker rows; one commit per finding, each with a test that failed
before it (`tests/test_full_operation_fixes.py`, `tests/live/test_full_operation_live.py`).

**Verified:** host suite and mypy after every commit; the live seeds before (xfail) and after
each server fix; the permissive light pass at the end (86 passed, 0 failed) and the strict pass
(R6). Not run: anything heavy (F9's build, F3–F5 with ATPs and two sessions).

**Re-audit (2026-11-19) and its round G1–G6 (2026-11-20):** the reviewer found the branch not yet
ready (`claude-work/2026-11-19-reaudit-full-operation/REPORT.md`): F4, F5, F9 and F11 fixed with
gaps, F7 partly. Commits `b62b805` to `219c201`, one per item, each with a test that failed
first (G5 adds tests only, each failing under the mutation it answers):
- G1: the gate is removed (owner: "remove gate, its a failure"); the arbiter keeps `ml_mode`;
- G2: the arbiter matches the exact target name and finds `\<proof>`, outside comments;
- G3: the cancel's bound covers the probe and a first load; past it the cancel says so, and a
  helper is released later, never closed;
- G4: a split skeleton's leaves start on the line after the split `sorry`;
- G5: the tests the re-audit's mutations showed missing;
- G6: a reset load's `output`, big-step's `mode` (`build_permissive` on a permissive server), and
  the docs.
Re-checked 2026-11-20 (`AUDIT_G1_G6.md`: done as asked, residue R1); merged with the branch
into local `main` at `a787dbf` (2026-11-25).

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
| REPL-1 | High | Probe double-insert: `with_probe_settle` retries on any exception without discarding the first `ML_val` edit | `server/repl/src/main/scala/repl/repl_backend.scala:57-64` | fixed + verified 2026-09-30 by design change (state queries are PIDE overlays; `with_probe_settle`/channels deleted); see Bug 14 | 27ea15c02025b4d3690327cdef5210425e4d4940 | internal notes, `smoke_overlay_timeout.py` (live-server) | internal notes |
| REPL-2 | High | Unbounded settle loop: `stable_node_snapshot` spins with no deadline; a timed-out command left by `sync_document` wedges the worker | `server/repl/src/main/scala/repl/document_utils.scala:56-77` | fixed + verified 2026-09-30 — every wait is wall-bounded (`settled_node_snapshot`), read-only queries never wait, `step`/`diagnostic` take the request timeout and roll back on expiry (owner: Option A); see Bug 15 | 1d9f026f0e9d1436f6d03b61040e9b7fdf8c3dd1 | internal notes (+ the two overlay smokes re-run) | internal notes (Part 2) |
| SRV-1 | High | Cleanup coroutine calls sync `close_session` and `time.sleep` on the event loop | `server/app/services/session_manager_helpers.py:186,252` | fixed + verified 2026-09-30 — sweep refactored to `cleanup_once()` with every blocking step in `asyncio.to_thread`; `/` and `/readyz` probe off the loop; see Bug 16 | c4ade5100b1a9e571f6b2dc40ff3f4105ddcbec7 | `tests/test_cleanup_offloop.py` (3), internal notes (live) | internal notes (Part 3) |
| MCP-1 | High | LSP scratch-slot leak → permanent hang: release outside `finally`, `await queue.get()` without timeout | `mcp_servers/lsp/app.py`, `mcp_servers/lsp/pool.py:254` | fixed + verified 2026-09-30 — `LspPool.scratch_session` bracket (always returns the slot, drops on 404/cancellation, deferred close of busy sessions) + bounded `acquire_scratch` wait; see Bug 17 | c3b1326fb4751b68aa1d74fa12737352bb0e1006 | `tests/test_mcp_lsp_server.py` (+3), internal notes (live) | internal notes (Part 4) |
| MCP-2 | High | Binding registered before the `isfile` check; a bogus path pins a leased session | `mcp_servers/lsp/pool.py:125,149` | fixed + verified 2026-09-30 — `_create_binding` checks `isfile` before acquiring; see Bug 19 | 4e5128d0a4d3b0667cc9154f71c08a5a398067d6 | `tests/test_mcp_lsp_server.py::test_binding_missing_file_acquires_nothing`, internal notes (live) | internal notes (Part 6) |
| MCP-3 | High | `get_binding` reads `_bindings` outside the lock; two first calls → two sessions | `mcp_servers/lsp/pool.py:136` | fixed + verified 2026-09-30 — `get_binding` looks up under the lock and is single-flight per path (`_creating` futures); see Bug 20 | f83d9b5682d938f9ac7d05c07d7bf6b5f9630d1e | `tests/test_mcp_lsp_server.py` (+2), internal notes (live) | internal notes (Part 7) |
| REPL-4 | High | Checkpoint soundness: `valid` accepts `state_id == count`; unknown id restores empty edits and reports success | `server/repl/src/main/scala/repl/repl_session.scala:45`, `thy_info.scala:92` | fixed + verified 2026-09-30 — issued-ids-only validation, all-or-nothing restore, Python honours the backend result; see Bug 22 | 56b85f1 | `tests/test_checkpoint_restore.py` (3), internal notes + `smoke_checkpoint_restore.py` (live) | internal notes (Part 9) |
| MCP-4 | Med | LSP pool acquires with default `reuse_dirty=True` (stepwise uses `False`); stale errors leak across attempts (reproduced 2026-09-30 during the RC2 smoke test) | `mcp_servers/lsp/pool.py` | fixed + verified 2026-09-30 — file bindings acquire with `reuse_dirty=False` (clean-only reuse, as the stepwise pool); see Bug 21 | d4a54ae630632fa8522ef48743a260b2cf6e30a0 | `tests/test_mcp_lsp_server.py::test_binding_reuse_is_clean_only`, internal notes (live) | internal notes (Part 8) |
| TEST-1 | P0 | Missing regression suites: in-process MCP `list_tools()` smoke; security-inputs (`../`, `ML <...>`, quote injection) — `tests/test_input_guards.py` covers part | `tests/` | fixed + verified 2026-09-30 — `test_mcp_tools_smoke.py` (6) + `test_security_inputs.py` (78, HTTP-layer payload matrix); both found real gaps, fixed as Bug 23 (theory-name injection) and Bug 24 (13 LSP tools with empty descriptions); suite runs with no ignore flag (openai skip) | afd0ecc (tests), f6c9a36 (Bugs 23/24) | the two new modules; suite 376 passed / 2 skipped | internal notes (Part 10) |
| SEC-1 | Crit | `/admin` inlines the admin token into an unauthenticated page | `server/app/main.py` | fixed + verified 2026-11-16 (Bug 51, round 3 review IR-26, `4808009`): `/admin` no longer carries the admin token; the console asks for it and keeps it in the tab's sessionStorage. Earlier: deferred (owner, 2026-09-22; keep the port firewalled) | `4808009` | `tests/test_ir26_admin_console.py` |  |
| RC2-1 | — | Isabelle2026-RC2 image: in-container unit suite, route smoke, MCP stdio smoke not yet run on the new image | `deploy/Dockerfile` | superseded: the RC2 image was replaced by the Isabelle2026 image (`deploy/Dockerfile`), whose container runs the unit suite and the live layer (TEST-2). Never done: spawning each MCP over stdio on the image. Earlier: PARTIAL 2026-09-30 (unit suite green, 376/2 skipped; the MCP servers smoke-tested in-process, TEST-1) |  |  | internal notes |
| RC2-2 | — | Retire `deploy/Dockerfile.rc0`, `build_rc0_image.sh`; make `Dockerfile.export` a heap-baking stage; rewrite `RC0-image-instructions.md` for the 2026 image | `deploy/` | fixed 2026-10-07 (`311b088`): `Dockerfile.rc0`, `build_rc0_image.sh` and the RC0 runbook moved to `archive/rc0-image/`; the turnkey image is `deploy/export_turnkey.sh` with `Dockerfile.export`, heaps included (`docs/INSTALL_MANUAL.md` A6) | `311b088` |  |  |
| ENV-1 | Low | `ISABELLE_REPL_*_TIMEOUT` (now overlay budgets) set on the `python -m server.app.main` command line did not reach the gateway JVM in the RC2 dev container (budget stayed at the 20 s default); Python's own `Timeouts` read the same names, so the two sides can disagree. Check how `repl_backend_gateway.py` spawns `isabelle scala` (env inheritance / Isabelle settings scrubbing). **Correction 2026-11-15:** the gateway JVM does receive the container environment (about 180 `ISABELLE_*` variables in its `/proc/<pid>/environ`, 2026-11-14 audit spot check), so the framing "did not reach the JVM" is wrong; what remains is whether the budget variables were set in that process at all | `server/repl/src/python/repl_backend_gateway.py:120` | superseded by REPL-34 (2026-11-16, `825f8ef`; by reading, no live check): Scala reads `ISABELLE_REPL_*` from the stdin message that carries every `ISABELLE_*` variable of the server's environment (`Repl_Settings`), the same variables Python's `Timeouts` read, so the two sides agree. Noted 2026-09-30 (owner: not important now) | `825f8ef` |  | internal notes |
| SYNC-1 | **Crit** | Incremental sync CORRUPTS the document: the 2nd+ `load_document` on a session (sync path: spliff diff → replace edits) lands edits at wrong offsets — `by (induct xs) auto`→`by simp` yields `imp  by s`, `by (simp)`→`by auto` yields `  byaut o` (found 2026-09-30 while verifying MCP-1: every REUSED scratch session in `multi_attempt` verifies garbage; LSP `isabelle_sync` re-syncs affected too). Fresh sessions load the same texts fine. Suspect `Edit_Utils.text_diff_edits` offset bookkeeping across multiple hunks | `server/repl/src/main/scala/repl/edit_utils.scala` (`text_diff_edits`), `repl_session.scala` (`replace_document`) | fixed + verified 2026-09-30 — `Edit_Utils.diff_edits` maps spliff ops to sequential PIDE edits correctly (inserts inside a deleted range collapse to its start); shared by `text_diff_edits` and `Thy_Status.difference_edits`; see Bug 18 | 76bb9db00fa48e11bcd02df318729596647f529f | Scala round-trip property check (10,003 cases), `repro_sync_diff_corruption.py`, `smoke_checkpoint_restore.py` (live) | internal notes (Part 5) |
| REPL-11 | Med | `verify_chunk` can keep a chunk and still report an error: after a successful report it runs `in_proof` (and `open_subgoals` when a proof is open) unguarded; a probe that raises, or a Python wait (`timeout + 30 s`) shorter than the JVM's probe time (up to 20 s + 20 s), returns an error while the chunk stays in the node — the retry then hits "Duplicate fact declaration". Same unguarded probes in `step_chunk_report` / `sync_document` (report lost) | `backend_chunk_ops.scala:88-93`, `backend_file_ops.scala:61-66,98-103`, `backend_probes.scala:82-83`, `session.py:422,451,772` | fixed + verified 2026-11-15 (D1 with D12 narrow, plan S7; D12 widened, S9): one Scala helper runs the post-report probes with a budget Python passes (`probe_budget_ms`, Repl.SUBGOALS_TIMEOUT_S); verify_chunk rolls the chunk back and fails (`probe_failed`), a failed rollback discards the session (`session_poisoned`); the document reports keep the report with `proof_open: null`; Python's waits are budget + 2 probes + grace (`backend_waits.py`); the route needs no report `error` for success. Live: `tests/live/test_seeds_second_server.py::test_repl11_budget0_verify_chunk_discards_the_chunk`, `tests/live/test_report_probes_live.py`. Widened commit (D12, S9): one wait rule for every call (`backend_waits.WAITS`, `JVM_BUDGETS_S`; the header-import site marked "no JVM budget"); a job whose wait expires before it starts is cancelled and never runs; the reset waits like a session start; the import check fails open on its timeout; the death check reads the phase off the worker; `ISABELLE_BACKEND_EXIT_TIMEOUT` 60 → 120 s; live `tests/live/test_backend_waits_live.py`. Was: open — decided 2026-11-15: D1 = A (discard the chunk and fail; a failed discard reports the session state unknown and discards the session; new `error_kind` `probe_failed`; stepwise `verify_batch` copies `error`, `proof_open`, `used_sorry`), D1-R2 = Python passes the probe budget, D1-C later; D12 widens the scope to one wait helper, split in two commits (narrow with D1, 2026-11-15 plan S7; widened after the pick, S9); the header-import site is deferred and marked "no JVM budget" See Bug 31. A call whose Python wait expires while it runs answers 504 with the session's state unknown and does not poison the session: it stays open and queues the next call (owner O8, 2026-11-15; moved here from `gateway/backend_waits.call_backend` on 2026-11-27). | `00f19f2`, `e4cff38`, `2cab4df` | `tests/live/test_backend_waits_live.py`, `tests/live/test_report_probes_live.py`, `tests/live/test_seeds_second_server.py` | internal notes (2026-11-13 plan) |
| REPL-12 | Low | The `ReplBackend` Protocol lacks `sledgehammer_at_command_isar` and `fill_probe_at_command`; four call paths reach the backend with its type erased (`backend: Any` in `SessionMemoryMixin` / `SessionFillMixin`, an untyped `session` in `import_coverage.uncovered_imports`, `factory(*args)` returning Any), so mypy checks none of their calls | `server/repl/src/python/repl_backend_gateway.py:54-110,226`, `session_memory.py:52,235`, `import_coverage.py:29` | fixed + verified 2026-11-13 (D3: registered, drift-tested, type checked); see Bug 27; 2026-11-15: the drift test also compares parameter names and refuses Protocol defaults, keyword-only arguments, *args and decorators (P1), and the results of backend calls are typed (P2 stage 1) | b316ad7 | `tests/test_backend_protocol_drift.py` (6; against the `4b1af9c` Protocol it reports exactly the two missing methods); mypy rename proof | internal notes (2026-11-13 plan, impl) |
| REPL-13 | Low | The interactive REPL client (`isabelle_client.py` / `isabelle_repl.py`) calls `step` with the pre-2026-09-30 arity; it is the only user of the vector ops, five of six gateway factories and the shared `Session_Manager` | `server/repl/src/python/isabelle_client.py:104` | fixed on `restructure-phase01`, step 1 (owner, 2026-11-25: "remove dead code in phase 0"): the client pair, the five unused factories, the shared `Session_Manager` and the vector operations are removed, with their Scala side |  |  | internal notes (2026-11-13 plan) |
| REPL-14 | Low | Vectorised environments cannot work: `Vector_Env` never enters, `send_edit` uses the original theory's bookkeeping, `Thy_Info.duplicate` copies the initial status, `scalarise`'s result is dropped, `vector_step` prints the original node | `vector_env.scala`, `repl_session.scala:437-442,524-531`, `thy_info.scala:104`, `backend_chunk_ops.scala:118` | fixed on `restructure-phase01`, step 1: the vector operations, `Vector_Env` and `Thy_Info.duplicate` are removed |  |  | internal notes (2026-11-13 plan) |
| REPL-15 | Low | Comments that predate the overlay migration ("channel probes … hang", "UNBOUNDED" barrier, stacked Scaladoc, `REPL.ML` header table, "Python reads the same variables") | `backend_file_ops.scala`, `document_utils.scala:182-183,344`, `REPL.ML:17-28`, `backend_probes.scala:41-42` | verified 2026-11-15 — comments only, so no regression test applies; the owner accepted the build and live-smoke evidence instead (`isabelle scala_build` clean; a new session loads the changed `REPL.ML` and its operations answer; smoke re-run on `main` after the Phase 1 merge: PASS) | 64279ff | live smoke `smoke_phase1_repl_ml.py` | internal notes (2026-11-13 plan, impl) |
| REPL-16 | Info | `overlay_query` replaces the node's whole overlay set and resets its perspective; correct only while calls on a session are serialised and nothing else sets that perspective — undocumented | `document_utils.scala:609-613,642-646` | verified 2026-11-15 — Scaladoc only, so no regression test applies; the owner accepted the clean build instead (the fork merge must still name `exit()` as the exception). Note 2026-11-15: REPL-23 is a present-day path that breaks the invariant too (a Py4J read timeout frees the worker while the JVM call runs), not only the fork's #5 | 7931485 | — | internal notes (2026-11-13 plan, impl) |
| FILL-1 | Low–Med | `fill_sorries` chunk mode: the job starts on a chunk `verify_chunk` discarded (indices past the node), and the split pass reloads the chunk through `load_document`, which resets the PRIMARY session before failing on the missing header — the caller's theory is silently emptied; siblings are all dropped | `routes/fill.py:44-49,61,77`, `fill_stages.py:326-337,366-375` | fixed + verified 2026-11-15 (D5, B-23 C3; plan S15): chunk mode removed (`mode` is `Literal["document"]`, "chunk" is a 422; `FillJob.mode` and `start_fill(mode=)` gone); a timed-out document load starts no job (the early body with `load_error`); the status reports the parallelism that actually ran. Unit `tests/test_fill_d5.py` See Bug 36. | `d4ec9c2`, `bd53a51` | `tests/test_fill_d5.py` | internal notes (2026-11-13 plan) |
| SRV-13 | Low | `load_document` resets the backend before it looks for a theory name: a text with no header and no `thy_name` / `imports` empties the session, then fails | `server/app/services/session.py:543` vs `:547-557` | fixed + verified 2026-11-15 (D6, plan S8): one helper derives the theory name (thy_name, else the header by the canonical parse), shared with `_sync_candidate`; `load_document` refuses a nameless text before any backend call; unit `tests/test_load_document_name.py` (no reset, the previous document intact) See Bug 36. | `dc06efe` | `tests/test_load_document_name.py` | internal notes (2026-11-13 plan) |
| REPL-9 (main line) | Low | `etc/build.props` names `repl.GatewayApp` as the component jar's main class; the object is `repl.Gateway_App` (harmless today: the gateway starts from the source file). The audit's other REPL-9 parts (Gradle) stay in its FINDINGS.md | `server/repl/etc/build.props:23` | fixed + verified 2026-11-13 — the rebuilt `lib/repl.jar` has `Main-Class: repl.Gateway_App` and the class is in the jar | 3d99a44 | manifest check after `isabelle scala_build` | internal notes (2026-11-13 plan, impl) |
| SRV-15 | Low–Med | Between a gateway death and its detection (up to `ISABELLE_CLEANUP_INTERVAL`, 60 s), session calls answer 500 instead of 503: `/commands`, `/verify_chunk` and `/document` wrap the Py4J error in `SessionError`, the probe routes reach the generic handler; the MCP advice then says `http_500`, not `server_recovering` | `session_manager_helpers.py:45-64,324-331`, `session.py:571-577,633-641,775-783`, `main.py:241-266`, `mcp_servers/common/memory_advice.py:223-230,257-260` | partly fixed 2026-11-17 (Bug 55; caller-reporting audit G25): a Py4J error is a 502 `backend_error` with Isabelle's line, not a generic 500; not checked: whether the window before a dead gateway is detected answers 503 `gateway_unavailable`. Open — triaged 2026-11-15: fix after this round | `623e83b`, `95324ff` |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-1) |
| CLI-2 | Low | The client SDK's HTTP timeouts sit below the server's worst case on `/commands` (budget + 30 s against step + `open_subgoals` + hooks), `/verify_chunk` (budget + 60 s against budget + `ISABELLE_TIMEOUT_COMMAND` + hooks) and `/sledgehammer` (above `timeout_s` ≈ 170-210 s); the client abandons a call that keeps its session busy, and its next call queues behind it (SRV-3). Overlaps D1's client-grace refinement | `client/execution.py:30,88,197`, `session.py:184-185,652`, `session_memory.py:142-146,197-207`, `sledgehammer_budget.py:26-27` | fixed + verified 2026-11-17 (Bug 55; caller-reporting audit G46, round C4, with REPL-11's client grace): the client's HTTP waits come from the server's (`server_wait_s`, `sledgehammer_wait_s`), tied to them by a test. Triaged 2026-11-15; SRV-26 (2026-11-15) widened it: a request may wait up to its own budget for the session's lock before it runs | `473ab74` | `tests/test_client_verify_chunk_grace.py`, `tests/test_caller_contract_c4.py` | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-2) |
| SRV-16 | Low | A generic 500 carries neither `X-Memory-State` nor `X-Request-ID`: Starlette runs the `Exception` handler in `ServerErrorMiddleware`, outside the logging middleware | `main.py:102-113,263-266` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-3) |
| SRV-17 | Low | A malformed session id is a 500: `_normalize_session_id` raises a plain `SessionError` | `session_manager_helpers.py:122-130`, `main.py:241-251` | fixed + verified 2026-11-17 (Bug 55; caller-reporting audit G27, round C2): a malformed session id is 404 `session_not_found`, with no internal name (review CR-5). Triaged 2026-11-15 | `95324ff`, `ea2a1a4` | `tests/test_caller_contract_c2.py` | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-4) |
| SRV-18 | Low–Med | A client mistake at creation (an unknown theory) is a 500, and through `acquire` (both MCPs) it becomes "Internal server error" with no detail and no memory header, so neither the client nor the MCP advice can tell a bad import from a server fault (REPL-18 is the prover leak on the same path) | `session_manager.py:283-285,424-426,513-517`, `main.py:161-164,263-266` | fixed + verified 2026-11-17 (Bug 55; caller-reporting audit G23, G24): a failed creation answers `session_start_failed` with Isabelle's line and "nothing was created", retry `change_input` when a theory did not load. Triaged 2026-11-15 | `623e83b` | `tests/test_caller_contract.py` | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-5) |
| MCP-8 | Low | The MCP layer reads every 409 as "the session is still running a previous command", while the server uses 409 for four conditions | `mcp_servers/common/memory_advice.py:241-248` | fixed + verified 2026-11-17 (Bug 55; caller-reporting audit G42, round C4): the MCP passes the server's `error`, `detail`, `state` and `retry` through (`memory_advice.contract_answer`) instead of reading every 409 as busy. Triaged 2026-11-15 | `473ab74` | `tests/test_caller_contract_c4.py` | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-6) |
| SRV-19 | Low | Task groups do not partition pooling without a heap: `dependency_extra` is set only with `heap_session` / `project`, so a session created for group A can be leased by group B; it keeps `task_group` A while the acquire response says B (listings and attribution only; groups are not a security boundary) | `routes/sessions.py:59-68,167`, `session_manager.py:438-445`, `session.py:76`, `session_manager_helpers.py:149-150` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-7) |
| MCP-9 | Low–Med | Both MCPs send `/diagnostic` a 600 s budget: `PoolAsyncClient.diagnostic` defaults the budget to the client timeout, which the MCP pools set to `HTTP_TIMEOUT` = 600 s, and neither tool passes one; a looping query holds the session past most MCP clients' tool timeouts | `client/execution.py:54`, `mcp_servers/stepwise/config.py:33`, `mcp_servers/lsp/config.py:28`, `stepwise/app.py:195`, `lsp/app.py:183` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-8) |
| SRV-20 | Low | With the code default `ISABELLE_INITIAL_SESSIONS=3`, pre-warmed sessions (`field=HOL`, no theories) match neither MCP's acquire key and hold about 0.9 GB each until the idle reap; `.env.example` sets 0, so shipped configurations avoid it | `config.py:18`, `session_manager.py:106-109,175-184`, `stepwise/app.py:114`, `lsp/pool.py:166-169` | open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-9) |
| SRV-21 | Info | Dead code in the core: `SessionManager.create_session` and `find_session` have no caller in `server/`; the `sledgehammer_sem` fallback is unreachable because `slots` is always set (the Python "semaphore" wording goes with it) | `session_manager.py:393-404,460-485`, `deps.py:65,90-105`, `routes/automation.py:1-2`, `routes/positional.py:96-97` | fixed on `restructure-phase01`, step 1: `create_session`, `find_session`, the semaphore branch and its wording in the routes are removed |  |  | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-10) |
| SRV-22 | Low | `PUT /document` with `"report": true, "timeout": null` resets the session and clears its bookkeeping, then fails on `max(0.0, None)` with a 500: the SRV-13 shape (reset before validation) through another input; natural to fix with D6 | `API_models.py:149`, `session.py:415,543-544,571-577` | fixed + verified 2026-11-15 (folded into D6, plan S8): `load_document` resolves a null timeout to the default before any backend call; unit `tests/test_load_document_name.py::test_a_null_timeout_means_the_default_budget_srv22` See Bug 36. | `7b1e341` | `tests/test_load_document_name.py` | internal notes (2026-11-14 consolidation study, `INV_IPS_CORE.md` §6.2 P-11) |
| DOC-4 | Low | `CLAUDE.md` and two other records drift from the code: "multiple leases" (a session holds exactly one, `session.py:83-151`); "~380" tests (894 at `82e9115`); two eval scripts that do not exist (`eval_smallstep_isabelle-pool-server`, `eval_smallstep_qisabelle.py`); the Monitoring note says the compose service runs `bash` (the entrypoint starts the server); the client is now mixins; the file tree omits several services; the `ISABELLE_PARALLEL_PROOFS` wording (in PIDE sessions 1 and 2 behave alike); `mypy server …` stops on the duplicate `memory_hooks` module (use `mypy -p server`); the `REPL.ML` line lacks `mem`. Also `config.py:57-60` ("about half the cores" for a formula that gives an eighth) and DESIGN_CHOICES §1.5 (sorted imports, changed by Bug 26). The records Phase 2 found wrong (its `PART2_FIX_AND_IMPROVE.md` §9) are corrected with the first commit that touches each | `CLAUDE.md:105,418` and passim, `server/app/core/config.py:57-63`, `docs/DESIGN_CHOICES.md` §1.5 | partly fixed: `CLAUDE.md` says a session has one lease (round 3 review IR-58); still wrong there: "~380" tests, the two eval scripts that do not exist, the Monitoring note's `bash`. Open — triaged 2026-11-15: fix after this round |  |  | internal notes (2026-11-14 consolidation study P-10; 2026-11-13 round PENDING §6) |
| REPL-17 | High | `ThreadedBackend.close` queues `exit()` behind the running call, waits 60 s, then stops the worker without running it; reached by ordinary paths (a Python wait expiring releases `in_use` while the JVM is busy; read routes never mark a session busy). See Bug 5: this is a path that leaves provers running | `threaded_backend.py:59,94-101` | fixed + verified 2026-11-15 — fork PR #5 with #6, picked as `f9b8bd4` (2026-11-15 plan S3): `exit()` runs on its own thread (`threaded_backend._run_exit`); fork `tests/test_prover_reaping.py` (Linux, container: 22 passed); live leak probe, all six scenarios leave no poly See Bug 28. Its read-route path (reads never marked busy) is closed by SRV-26. | `e27159d` | `tests/test_prover_reaping.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-18 | High | Creation registers and starts the headless session, then calls `use_theories`; a throw leaves the prover with no owner (live: leaked prover). Separately, a load that returns `ok = false` is never checked | `session_manager.scala:220-225` | throw path fixed + verified 2026-11-15 — fork PR #5 (`f9b8bd4`, S3): live seed `tests/live/test_seeds_main_server.py::test_repl18_failed_creation_leaves_no_prover` passes (no poly 90 s after the failed creation); (c), the unchecked `ok`, fixed + verified 2026-11-15 (S3a): `use_theories` returning `ok = false` fails the creation with the theory and its first error; live `tests/live/test_creation_load_live.py` (a failing proof in the initial theory; no poly left) See Bug 28. | `e27159d`, `c37ad09` | `tests/live/test_creation_load_live.py`, `tests/live/test_seeds_main_server.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-19 | Med | A creation abandoned by `wait_for` after 600 s is never stopped | `session_manager.py:262-279` | fixed + verified 2026-11-15 — fork PR #5 with #6, picked as `f9b8bd4` (2026-11-15 plan S3): tagged backends and a reaper (`backend_reaper.py`); live: a creation abandoned mid-start by `close_backend` returns 2.75 s later with "Session manager was shut down while session … started" and leaves no poly See Bug 28. | `e27159d` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-20 | Med | `stop_session` unregisters before it stops; after the manager thread dies, the session cannot be reached and its state stays live | `server_utils.scala:98-99` | fixed + verified 2026-11-15 — fork PR #5 with #6, picked as `f9b8bd4` (2026-11-15 plan S3): `Session_Stop` before `remove_session` (`server_utils.scala`), `session_teardown.scala`; live leak probe `stop_fail` exits cleanly See Bug 28. Observed on a deployment on 2026-11-11: a session whose `Isabelle.Session.manager` thread died of an OutOfMemoryError kept the gateway heap full with no session registered; the JVM spent its CPU in GC, every new session start hung, and the liveness probe still answered true (moved here from `session_teardown.scala` and `repl_backend_gateway.scala` on 2026-11-27). | `e27159d` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-21 | Med | Provers run in their own process groups (`setsid`) and outlive a killed JVM. See Bug 5 (its residual "no OS-level reaping") | prover launch; `repl_backend_gateway.py:335-339` (wrong comment) | fixed + verified 2026-11-15 — fork PR #5 with #6, picked as `f9b8bd4` (2026-11-15 plan S3): marker-based reaping (`process_tree.py`, `GATEWAY_MARK_KEY` in every child's environment); live leak probe `prover_killed`, `abandon`: no poly left See Bug 28. | `e27159d` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| SRV-14 | Med | `_create_session` runs blocking closes on the event loop, on LRU eviction and on three error paths; the whole server stops answering for up to 65 s | `session_manager.py:305,341,352,359` | fixed + verified 2026-11-15 — fork PR #5 with #6, picked as `f9b8bd4` (2026-11-15 plan S3): blocking closes leave the event loop (fork tests in `test_gateway_resilience.py`, `test_memory_batch3.py`) See Bug 28. | `e27159d` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-22 | Med | The cached ML pid survives `reset()`; after a reset-path load whose header fails, the healthy session is discarded as "prover died" (live) | `backend_probes.scala:94` | Scala half fixed + verified 2026-11-15 (S3b): `reset()` forgets the cached ML pid (`Backend_Probes.forget_ml_pid`); live seed `test_a4_reset_path_keeps_the_session` passes (a `verify_chunk` 10 s after a failed-import reset load answers, the session stays). Python ordering with fork #3 at the merge See Bug 32. | `a240c4a` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-23 | High | A Py4J read timeout (900 s; request timeouts unbounded) frees the session's worker while the JVM call continues; the next call runs beside it | `repl_backend_gateway.py` (Py4J `read_timeout`), `API_models.py:111,149,293,431` | fixed + verified 2026-11-15 (D11 + A4, plan S10): a Py4J network error poisons the session (refused, discarded, `error_kind` `session_poisoned`, next call 404); request timeouts capped at `ISABELLE_REQUEST_TIMEOUT_CAP` (3600 s; fill `load_timeout` too); the read timeout is derived from the configured budgets (~4250 s) and a lower setting is raised with a warning. Live: before, with a 5 s read timeout a 15 s call answered 500 at 5 s and a second call ran beside it; after, the setting is raised and the call keeps its session (`tests/live/test_repl23_live.py`); unit `tests/test_repl23_poison_and_cap.py` See Bug 32. | `25ae633` | `tests/live/test_repl23_live.py`, `tests/test_repl23_poison_and_cap.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-24 | Med | The wall budgets are soft: `await_stable_snapshot` loops with no deadline, and `get_state` / `update` are mailbox round trips inside every budgeted loop. A-14 rides on this row: status reads pair a snapshot's version with a later `get_state()` (`document_utils.scala:53-58,240-241`) | `document_utils.scala:43-70,233-238,626-637` | fixed + verified 2026-11-15 (D8 (b), plan S10a): budgeted waits poll `snapshot.is_outdated` against their deadline and check `session.is_ready` on every poll (`bounded_stable_snapshot`); status comes from `snapshot.state` (A-14). Residual stated in the Scaladoc: each mailbox round trip (`session.snapshot()`/`get_state()`, `session.update`) stays unbounded while the manager thread is wedged; B-22 and D11 are the backstops. Live `tests/live/test_repl24_live.py` (a killed prover ends a 60 s step after 5 s; the session is discarded) See Bug 32. | `6fb9488` | `tests/live/test_repl24_live.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-25 | High | Warnings land in the error buffer, and Python recognises warnings only by a leading phrase, so a warning fails every later step (live); `output_node_results` re-prints every command's messages on every step | `document_utils.scala:92-93,113-122` | fixed + verified 2026-11-15 (D9, D9-empty, I-4 (d); plan S12): `Repl_Result` keeps warnings out of the error buffer and carries each message's severity (`messages_json`) and each own command's PIDE status (`statuses_json`); a step prints only its own commands (rollback none, the diagnostic its own); verdict = no error message and no `failed` own command; the step response has `messages`; a blank command is a 422. Drift test covers `Repl_Result` / `Outputs`. Live: the A-6 seed passes; `tests/live/test_repl25_live.py` (warning then error fails; a diagnostic after a warning succeeds; rollback 409) See Bug 33. | `057379c` | `tests/live/test_repl25_live.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-26 | Med | A theory-name mismatch on the report paths returns `success=false` with no error and no commands (live) | `backend_file_ops.scala:52-68` | fixed + verified 2026-11-15 (D8 (b), plan S8a): a report that ends with no commands carries the header-processing errors as its `error` (`Json_Reports.with_header_error`, all three report calls); the mismatch error names both theories; live seed `test_a7_name_mismatch_carries_an_error` passes; unit `tests/test_repl26_header_error.py` See Bug 35. | `0e23b26` | `tests/test_repl26_header_error.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-27 | Med | `overlay_query` sends `Text.Perspective.full`: every command becomes visible, so the auto tools run on every lemma and their text appears in later step output (live) | `document_utils.scala:622-624` | fixed + verified 2026-11-15 (D10 (a), plan S11): overlay queries send an empty perspective. Left by (a), by Isabelle's design: an overlay's host is visible whatever the perspective (thy_syntax.scala:42,49,321-323), and a visible goal command gets the print functions, auto tools included (command.ML:360-364, try.ML:72-81), so a query hosted on a `lemma` runs the enabled auto tools there and only there (they print only when they find something; H1 showed nothing in 3 runs here); preference-enabled auto tools are gone with REPL-33. Live: the D10 phase B seed passes (3 of 3); M3, every query operation answers See Bug 33. | `dbffe7b` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-28 | Med (native multi-user host); Low (container) | The Py4J gateway has no auth token, and Scala `protected` members compile to public JVM methods: any local account that reaches the port can call the backend | `repl_backend_gateway.scala:55-61`, `repl_backend_gateway.py:140-166` | token half fixed + verified 2026-11-15 — a fresh `secrets.token_urlsafe(32)` per start in the child's environment only (`IPS_GATEWAY_TOKEN`), `GatewayServerBuilder.authToken`; the JVM refuses to start without it. Live: no token → `Py4JError`, wrong token → `Py4JAuthenticationError`, the token in no argv. The surface (`protected` members) stays open, deferred See Bug 29. | `ef3c633` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-29 | Med | Sledgehammer's own outcome is discarded: `REPL.ML` drops what `run_sledgehammer` returns, and when preplay times out the line ends "(> 1.0 s, timed out)", which the classifier does not strip, so IPS answers `proved` with unusable method text | `REPL.ML:156-158,197-199`, `success_checker.py:20` | fixed + verified 2026-11-15 (I-4 part b, plan S13): REPL.ML appends Sledgehammer's own `outcome=`, the first `method=` (its sendback text, read before `clean_string`, so never a preplay suffix) and `preplay=timed_out`; `classify_sledgehammer` reads them (the regex is a fallback); `suggestions` no longer show them; both responses carry `preplay`. A preplay-timed-out proof counts as found and its clean method is patchable (owner O4). Unit `tests/test_repl29_sledgehammer_outcome.py`; live `tests/live/test_repl29_live.py` (a found proof's method pastes; no proof: none). A live preplay timeout was not produced See Bug 34. | `c1c2ec4` | `tests/live/test_repl29_live.py`, `tests/test_repl29_sledgehammer_outcome.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-30 | Low | A-13: after a trailing `end`, `step` inserted the command anyway: it failed at once ("missing theory context") and stayed in the document after `end`. (The audit's "waits out the whole budget" did not reproduce on Isabelle2026: both answered in 0.1-0.2 s; `verify_chunk` already rolled back.) | `backend_chunk_ops.scala` (`step`, `verify_chunk`) | fixed + verified 2026-11-15 (S7a): `step` and `verify_chunk` answer "theory already ended" at once and insert nothing; live `tests/live/test_after_end_live.py` (both within 3 s, source unchanged, a diagnostic still leaves it byte-identical) See Bug 31. | `a69f508` | `tests/live/test_after_end_live.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-31 | Low | A-16: the insert-then-discard of `probe_transient` and `verify_chunk` has no `finally` on the normal path | `backend_probes.scala` (`probe_transient`), `backend_chunk_ops.scala` (`verify_chunk`) | fixed 2026-11-15 (S7a): `probe_transient`'s discard runs in a `finally`; `verify_chunk` discards the chunk when the report itself throws, then re-raises. No live trigger exists for these exception paths (they rest on the code); diagnostic and verify_chunk live cases stay green, so no regression test can earn `verified` See Bug 31. | `5047afb` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-32 | Low | A-17: `global_facts` returns an arbitrary subset of ancestor facts, not the current theory's own facts first | `REPL.ML:101-121` | fixed + verified 2026-11-15 (D8 (b), plan S13a): `global_facts` lists the theory's own facts first (`Facts.dest_static` against the parents' tables), then ancestors up to the limit. Live `tests/live/test_global_facts_live.py` (limit 5: before `exE, exI, ext, mp, sym`; after `my_fact` first) See Bug 35. | `a7cabd2` | `tests/live/test_global_facts_live.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-33 | Med (native host); Low (container) | The server account's Isabelle preferences (`$ISABELLE_HOME_USER/etc/preferences`, typically written by jEdit) reach every session and every `isabelle build` the server runs; `skip_proofs`, `quick_and_dirty` or auto tools set there change verdicts and output, and make heap-pool images disagree with session starts | `server_utils.scala:64-65`; `build_verify.py:273-285`; `heap_pool.py:381` | sessions half fixed + verified 2026-11-15 (S3c): `Session_Build.Args(preferences = "")`; live `tests/live/test_preferences_live.py` (a preferences file with `skip_proofs = "true"`: the false lemma still fails, the session starts in 7 s, no image changes); builds half fixed + verified 2026-11-15 (S3d): our tool `isabelle ips_build` (Isabelle's `build` with `prefs = ""`) for big-step and the heap pool; live `tests/live/test_ips_build_live.py` (with `quick_and_dirty = "true"` in the file big-step still refuses `sorry`; an image built with the file present is current for `ips_build -n`; no HOL image changes; the option lists of `build -?` and `ips_build -?` match). Decided 2026-11-15: sessions start with empty preferences (2026-11-15 plan S3c); the server's own builds use our tool `ips_build`, Isabelle's `build` with empty preferences (S3d); a deliberate run-time option is planned after the round See Bug 30. | `31e01c3`, `f46ca79` | `tests/live/test_ips_build_live.py`, `tests/live/test_preferences_live.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| FILL-2 | Low–Med | The fill job does not lock the session between its steps, so a host index can name another command after the document changes; also what FILL-3's guard leaves: a `PUT …/document` during a fill POST's load | `services/fill_sorries.py`, `services/fill_stages.py` | deferred — fix after the 2026-11-15 round (owner: "Fill-job race" decision) |  |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| FILL-3 | Med | Two `fill_sorries` POSTs on one session both pass the in-flight check: the route checks for a job, awaits the load, and registers the job only afterwards. Live: the first job reported the second text's goal as `proved` and patched it into its own false lemma (second pide-ai audit K-3) | `routes/fill.py:40-53` | fixed + verified 2026-11-15 (plan S15): the route marks a session as loading before the await and refuses a second POST with 409 `fill_in_flight` before its load; cleared in a `finally`. Unit `tests/test_fill3_guard.py`; live: the R4 race (`r4_k3_live_after_race.json`): B is refused in 0.02 s with no load, A's row is `false` (genuine nitpick) on its own goal. A `PUT …/document` during the load stays FILL-2's See Bug 37. | `2d3539d`, `3d72070` | `tests/test_fill3_guard.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| SRV-23 | Med | A run kept by `PUT …/document` after a timeout has no bound and shows nowhere: it stops only when its line is edited, the file is reset or closed, or the session is reaped (live: a core stayed busy after the request returned) | `backend_file_ops.scala:88-100` | fixed + verified 2026-11-15 (B-23 (B), C2 and C4, plan S16): a timed-out incremental `PUT …/document` records `background_since` (cleared by the next settled load; shown in `GET /sessions`, `GET /sessions/{id}` and `GET /memory`); the sweep resets the document of a session whose kept run is older than `ISABELLE_KEEP_MAX_S` (default the request cap) and that has no call in flight, leased or not, and the next load says why it starts fresh. Live: with a 20 s bound the looping `rule trans` run stopped (no CPU gained over 4 s after the bound) and the field cleared (`tests/live/test_seeds_second_server.py`, xfail removed); unit `tests/test_kept_runs.py` See Bug 38. Strict mode (2026-11-16, owner Q1, fix round V5): a timed-out load is reset, not kept, since its text could not be checked; the kept run and its bound apply in the permissive mode only. | `a4e369b` | `tests/live/test_seeds_second_server.py`, `tests/test_kept_runs.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| SRV-24 | High | The ML-execution guard (Bug 12) lists command keywords only; the `tactic` and `raw_tactic` proof methods evaluate ML and pass every text endpoint (live, harmless marker) | `diagnostic_guard.py:58-69`, `input_guards.py:146` | **fixed (partial) — reopened 2026-11-16:** the implementation review found four more routes that pass the guard, all live with a harmless marker: a quoted method name `("tactic" ‹…›)` (IR-1), `@{ML_def …}` and 14 sibling ML antiquotations (IR-2), a back-quote escape that ends the guard's alt-string early (IR-3), and `@{lemma … by (tactic …)}` inside `text` (IR-15). **Fixed + verified 2026-11-16 (round 3 U1):** a `"…"` string whose whole decoded content names `tactic` / `raw_tactic` (qualified or escaped) is refused; every `ML*` / `define_ML*` antiquotation by pattern (`ML_text` excepted) and `@{lemma}` are refused; strings and alt-strings follow Isabelle's escapes. Live: before, all nine routes answered 200 on `verify_chunk`; after, 422 on `verify_chunk`, `commands`, `document` and big-step (`tests/live/test_guard_round3_live.py`); the guard's literal and comment boundaries match Isabelle's `Token.explode` on the unit tables and the 200 corpus theories of `evaluation/HOL_corpus` (`tests/live/test_guard_lexer_differential_live.py`); unit `tests/test_guard_round3.py`. The guard is a verdict filter for the strict mode, not a security boundary (Bug 12's 2026-11-16 correction). Earlier: fixed + verified 2026-11-15 — census of Isabelle2026 (methods, attributes, commands, code generation, antiquotations; Bug 12's correction lists the routes): `tactic`, `raw_tactic`, `code_printing` join the denylist; ML document antiquotations are refused on the raw text (escapes decoded, non-identifier names refused); comments and literals are read in one pass (a `"(*"` string hid a command). Every route ran ML live before the fix and gets 422 after it (`tests/live/test_ml_guard_live.py`); unit table `tests/test_ml_guard_census.py`. Safe by the census: attributes (only `attribute_setup` parses ML), `code_reflect` and `export_code` without `code_printing`, `@{ML_text}`. Handed to SRV-25: `code_pred (skip_proof)` reaches the `skip_proof` oracle with neither `sorry` nor ML | `8f90c7b`, `2d11ff9` | `tests/live/test_guard_lexer_differential_live.py`, `tests/live/test_guard_round3_live.py`, `tests/live/test_ml_guard_live.py`, `tests/test_guard_round3.py`, `tests/test_ml_guard_census.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| SRV-25 | High | Big-step verification accepts `sorry` once the submitted theory switches on `quick_and_dirty` itself (a context option): `lemma "False"` was reported verified (live) | `build_verify.py` (no check of its own); Isabelle2026 `Pure/goal.ML:245` | fixed + verified 2026-11-16 (round 3 U14, after SRV-27; owner S3f-D1 to D4): in the strict mode big-step adds a server-written check theory with a per-build nonce (`services/strict_check.py`) that embeds `server/repl/src/ml/IPS_Strict.ML`: Isabelle's tokens of the submitted file refuse `sorry`/`\<proof>` and the tokens `quick_and_dirty`, `skip_proof`, `smt_oracle`, `eval`, `normalization`, `inductify`; a top-level goal with no name anywhere is refused; any fact resting on any oracle fails (memoised walk; quickcheck's generator equations excepted by name and head); the build's error starts with `IPS strict check (S3f)`; the result cache is keyed by mode; the permissive mode is a plain build (S3f-D6). Live `tests/live/test_s3f_strict_bigstep_live.py`: 13 cheat routes refused, two honest groups (datatypes, record, function, inductive with `code_pred`, typedef, locale and interpretation; `code_simp`, `presburger`, `metis`, `lemma shows t10:`) verify; unit `tests/test_s3f_check_theory.py` | `c81b9cd` | `tests/live/test_s3f_strict_bigstep_live.py`, `tests/test_s3f_check_theory.py` | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| REPL-5 | Med | An incremental sync reports only the re-processed tail; the LSP MCP replaces its diagnostics with it (from the 2026-09-21 audit) | `backend_file_ops.scala` (`sync_document`; stale Scaladoc `:79-82`) | fixed + verified 2026-11-15 (D4a, plan S14; port of fork `1532f42`'s `replace_document` hunk, `since_line = 1`): the sync report covers the whole node (also fixes A-15); Scaladoc corrected. Effects: diagnostics above an edit stay; a fill job finds a `sorry` above an edit; `success` and `used_sorry` cover the whole file. Live: the D4a part A seed passes; `test_d4a_a_fill_job_finds_a_sorry_above_an_edit`; part C still passes See Bug 35. | `76c97a4` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| TEST-2 | P1 | No opt-in live test layer: Scala and ML fixes cannot earn `verified`; live checks live as ad-hoc scripts | `tests/live/` | fixed + verified 2026-11-15 — `tests/live/` (gate `ISABELLE_LIVE_TESTS=1` + Linux; fixtures `api`, `poly_guard`, `second_server`, `own_gateway`); in the container 3 regression seeds pass and 8 pending-fix seeds xfail (strict), each checked with `--runxfail` to fail for its row's reason; M2 corrected the threads records (`DESIGN_CHOICES.md` §1.11, CLAUDE.md) | `d86af31`, `674cee3` |  | internal notes (2026-11-13 plan; 2026-11-14 audit Part 2) |
| SRV-26 | Med | Two requests on one session interleave call by call: nothing in Python holds a multi-call operation (`load_document`'s reset path, `execute_command`'s step + `open_subgoals`, `enter_thy`, the checkpoints, S16's sweep reset) against another request on the same session, and both write the bookkeeping unguarded; read routes, `rollback` and `enter_theory` do not mark the session `in_use` (REPL-17's read-route path) | `server/app/services/session.py`, `api/v1/routes/*.py`, `fill_sorries.py`, `fill_stages.py`, `session_manager_helpers.py` | fixed + verified 2026-11-15 (owner: L1–L4 (a); plan S18): an `asyncio.Lock` per session (`services/session_ops.py`) taken by every session route, every fill-job step and the S16 sweep, held until the operation's thread ends; the session is `in_use` while held, reads included; a wait longer than the call's own budget answers 409 `session_busy` with `Retry-After` (nothing ran). Live, 21 trials each: before 19 and 17 outcomes no serial order gives, after 0 and 0 (`claude-work/2026-11-15-impl-session-op-lock/`); `tests/live/test_op_lock_live.py`; unit `tests/test_session_ops.py` (an AST gate fails a route or fill call that bypasses the lock). See Bug 39. | `94c1b41` | `tests/live/test_op_lock_live.py`, `tests/test_session_ops.py` | PENDING §2 item 6a (S16) |
| REPL-34 | High | Every `isabelle` process the server starts inherits the server's whole environment, and the prover expands `$VAR` in paths and prints the value in an error. Through the API, with no ML: the gateway's Py4J token (`@{file "$IPS_GATEWAY_TOKEN/x"}`, IR-4) and, through lease-free big-step and the heap pool, any variable of the account (`ISABELLE_ADMIN_TOKEN`, API keys; IR-16, live) | `repl_backend_gateway.py:202-210`, `repl_backend_gateway.scala:184-190`, `build_verify.py:288`, `heap_pool.py:380,544,559` | fixed + verified 2026-11-16 (round 3 U2; owner V1): every `isabelle` child (gateway, big-step, heap-pool builds, `isabelle getenv`) gets only `HOME`, `PATH`, `USER`/`LOGNAME` (`server/app/core/isabelle_env.py`); the Py4J token and the `ISABELLE_*` settings reach the JVM as one JSON line on stdin, read by Scala `Repl_Settings` (11 declared names; no `sys.env` / `System.getenv` left in the Scala sources, a source test enforces it); the gateway logs the withheld names, never values; big-step finds `isabelle` through `$ISABELLE_HOME` like the gateway, not PATH. Live `tests/live/test_isabelle_env_live.py` (an `ISABELLE_*` setting, a plain variable and `ISABELLE_ADMIN_TOKEN` stay unexpanded on small-step and big-step; `ISABELLE_SESSION_THREADS=8` still gives a 21-thread prover), `tests/live/test_gateway_token_live.py` (empty, malformed or token-less message: refused); the budget-0 seed passes; unit `tests/test_gateway_token.py`, `tests/test_isabelle_env.py` | `825f8ef` | `tests/live/test_gateway_token_live.py`, `tests/live/test_isabelle_env_live.py`, `tests/test_gateway_token.py`, `tests/test_isabelle_env.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-27 | High | Big-step writes the request's `field` into the ROOT unvalidated, and admits a `theory_name` with `/` and `..`. Live: two crafted `field` values made `ips_build` exit 0 on `lemma "False"` (injected `quick_and_dirty` / `skip_proofs`); `../escaped_probe` wrote outside the temporary directory | `build_verify.py:124-135,263`; `API_models.py:252-262` | fixed + verified 2026-11-16 (round 3 U3, S3f's first commit; owner: "With S3f"): `field` must be a session name (`[A-Za-z0-9_-]+`, `validate_session_name`) and `theory_name` a short identifier (`validate_short_theory_name`), both 422 otherwise; `write_root` refuses a quote or newline, and the theory file must lie in its build directory. An unknown `field` is left to the build: Isabelle answers `Bad parent session "…"`. Live `tests/live/test_bigstep_inputs_live.py` (the two crafted values and `../escaped_probe` get 422 and write nothing; an honest big-step builds); unit `tests/test_srv27_bigstep_inputs.py`. Reopened by the round 3 review (IR-20, High): a `theory_name` that Isabelle declares global (`Main`, `Complex_Main`, `Pure`) resolved to the library's theory, so the submitted file was never read and came back verified in both modes (live). Fixed + verified 2026-11-16 (fix round V1): big-step refuses those names with 422 `theory_name_refused` in both modes, before anything is written; the names come from Isabelle's own table (`Sessions.Structure.global_theories`) through our tool `isabelle ips_global_theories`, read once per server process (a failing tool verifies nothing). The strict check imports the theory session-qualified and fails unless its long name is `<build session>.<theory_name>`. A theory named like a library theory it imports (`List`) builds in permissive mode; the strict check cannot import it (Isabelle allows one theory of a base name per ancestry, `Pure/context.ML` "Duplicate theory name"), and the answer now says so. Live `tests/live/test_ir20_global_theory_live.py` (before: 6 global names verified, strict `List` a raw THEORY exception; after: 422 ×6, `List` builds permissive and is refused plainly in strict mode); unit `tests/test_ir20_global_theories.py` | `ad4e278`, `ebc60cc` | `tests/live/test_bigstep_inputs_live.py`, `tests/live/test_ir20_global_theory_live.py`, `tests/test_ir20_global_theories.py`, `tests/test_srv27_bigstep_inputs.py` | internal notes (2026-11-15 implementation review; round 3 plan; round 3 review IR-20) |
| REPL-35 | High | A step whose text does not start with a command keyword joins the previous command, which Isabelle re-parses; the step counts only commands that start at its own line, so it reports `success: true` with no messages and the text stays (live: `xyz` after `lemma a: "True" by simp`). `verify_chunk`'s `since_line` has the same filter | `document_utils.scala:147,322` | fixed + verified 2026-11-16 (round 3 U4): a command is the step's or chunk's own when its span has a proper token (`Token.is_proper`) at or after the insertion offset (`Document_Utils.own_command`, `Thy_Info.last_insertion_offset`), for the step's output, the chunk report and `used_sorry`; a command that absorbed the chunk reports line 1. Live `tests/live/test_own_commands_live.py`: before, the glued step and the glued chunk answered `success: true`; after, the step fails with `Undefined method: "xyz"` and a rollback restores `… by simp`, the chunk fails and leaves the source unchanged; comment, formal-comment, comment-led and multi-command steps answer as before. A failed step stays until the client's rollback, as for any failed step (only a timeout or a failed `verify_chunk` rolls back by itself) Reopened by the round 3 review (IR-24, Med): a token an earlier failed step left open (a string) and the step closed started before the offset, so the completed command was not the step's own and the step answered success (live, reviewer C). Fixed + verified 2026-11-16 (fix round V4): a proper token that ENDS after the offset counts; live `tests/live/test_round3_review_strict_live.py` (the straddling step now fails with the type error) Round 3 fix-round review IR-40 (owner O21): a step must also START at a token boundary as PIDE reads the node; fixed in W4 (`Document_Utils.continues_earlier_token`, Bug 52). | `8f80bd8` | `tests/live/test_own_commands_live.py`, `tests/live/test_round3_review_strict_live.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| REPL-36 | High | "Theory already ended" is decided by "the last command is `end`", which a block `end` also matches (`context`, `locale`, `class`, `instantiation`, `notepad`, `bundle`): every later step and chunk is refused (live: after `context begin end`). Regression of REPL-30 | `document_utils.scala:191-198`; `backend_chunk_ops.scala:42,100`; `repl_session.scala:313-322` | fixed + verified 2026-11-16 (round 3 U5): "theory ended" means the node has the theory's own `end`, found by block depth from Isabelle's span predicates (`Command_Span.Span.is_begin` / `is_end`): `Document_Utils.theory_end_offset` / `node_theory_ended`; probes go before the theory's own `end` (`insert_before_end`). Syntactic, no evaluation wait. Live `tests/live/test_theory_end_live.py`: a step and a chunk succeed after `context`, `locale`, `class`, `instantiation`, `bundle` and `notepad` blocks; after the theory's own `end` both answer "theory already ended"; REPL-30's `test_after_end_live.py` still passes. Recorded: a failed `context ips_nonexistent begin` chunk is rolled back by `verify_chunk`, so the next `end` ends the theory as in Isabelle Round 3 review IR-30 (Low): the state queries' host still skipped every trailing `end`, so after `context … end` and the theory's `end` they ran inside the block. Fixed 2026-11-16 (fix round V9): the host is the last command before the theory's own `end` (block depth), read from the host's own snapshot; no API observable (the queries that skip the end read theory-level data), so `fixed` on the code and the full live layer | `3bbf47e`, `64007d2` | `tests/live/test_theory_end_live.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| REPL-37 | High | A Sledgehammer proof whose one-line reconstruction failed counts as `proved` with no method: `/sledgehammer` answers success with nothing to paste, and the fill job's Isar retry never runs (its row ends `partial` / `unpatchable`). Also `preplay=timed_out` is set for any timed-out line, not the reported one. Regression of REPL-29 | `success_checker.py:57-63`; `REPL.ML:64-81` | fixed 2026-11-16 (round 3 U6): `outcome=some` with no method (a one-liner whose reconstruction failed) classifies as `none`, so `/sledgehammer` answers no success and the fill job's Isar retry runs; REPL.ML sets `preplay=timed_out` from the first "Try this:" line that carries the reported method. Unit `tests/test_repl37_reconstruction.py`; live `tests/live/test_repl29_live.py` still passes (the ML loads; found and not-found outcomes unchanged). No live input reproduces a failed reconstruction, so it stays `fixed` | `3a5a0af` | `tests/live/test_repl29_live.py`, `tests/test_repl37_reconstruction.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-28 | Med | A poisoned session is discarded only on routes with the memory hooks; elsewhere it answers 404 "discarded" (a `SessionNotFound` subclass) and stays in the pool, and the kept-run sweep logs and keeps it | `backend_waits.py:128,137`; `memory_hooks.py:77`; `session.py:649,820,842,872`; `session_manager_helpers.py:355-359` | fixed + verified 2026-11-16 (round 3 U7): one `SessionPoisoned` handler in `main.py` discards the session named in the path and answers 404 with `error_kind: session_poisoned` (also for a session poisoned earlier, which the lease dependency now hands to it); `session.py`'s four broad `except`s let it through (`reraise_poisoned`); `enter_theory`, the fill POST and the tip sledgehammer name the poisoning, not "prover died"; the fill job, a fill sibling and the kept-run sweep discard a poisoned session (`discard_if_poisoned`) instead of logging it, releasing it or retrying it every sweep. Unit `tests/test_srv28_poisoned.py`: twelve read and checkpoint routes whose call poisons the session answer 404 `session_poisoned` and the session leaves the pool; the sweep and the job paths discard Reopened by the round 3 review (IR-23 Med, IR-29 Low): the post-step subgoal read of `execute_command` re-raised the poisoning inside a broad `except`, so `POST …/commands` answered 500 "discarded" while the session stayed in the pool; and a poisoned session that outlived a call could be released and leased again. Fixed 2026-11-16 (fix round V7): the read's poisoning reaches the memory hook, which discards on that call (`session_poisoned`); the reuse scan skips a poisoned session, the release route discards one, and the sweep discards a released one; a fill step labels a poisoning `session_poisoned`, not `prover_died`. Unit `tests/test_ir23_ir29_poisoned.py` (6 cases, all failing before). No live trigger: a poisoning needs a Py4J network error | `18768f5`, `5be630d` | `tests/test_ir23_ir29_poisoned.py`, `tests/test_srv28_poisoned.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-29 | Med | The kept-run sweep resets a document whose kept run has already finished: the marker is cleared only by a later load, and the LSP MCP does not reload an unchanged file | `kept_runs.py:24-41` | fixed + verified 2026-11-16 (round 3 U8): before resetting, the sweep (under the operation lock) asks the node whether every command has settled within 2 s (`node_settled`, a new backend call over `settle_current_node`); a run that finished by itself only clears `background_since`. Live `tests/live/test_kept_run_finished_live.py` (a `by (sleep 6, simp)` kept by a 2 s sync, bound 15 s): before, the sweep reset it and the source came back empty; after, the lemma stays and the marker clears; the SRV-23 seed (a looping run is still stopped) passes; unit `tests/test_kept_runs.py` | `9b751b2` | `tests/live/test_kept_run_finished_live.py`, `tests/test_kept_runs.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| REPL-38 | Med | At the deadline an outdated snapshot is judged as settled (its node is the previous version); the fixed-deadline readers can return stale text that `replace_document` diffs against (reasoned, not reproduced) | `document_utils.scala:52,168,179,847` | fixed 2026-11-16 (round 3 U9): a snapshot still outdated at the deadline is never settled (`settled_node_snapshot`, `node_status_report`: the step rolls back, the report says `timed_out`); `node_source`, `header_end_offset` and `theory_end_offset` refuse an outdated snapshot (`current_node_snapshot`), and `replace_document` then declines (`snapshot_outdated`), so the server falls back to a fresh reload instead of diffing stale text. The trigger is timing and is not reproduced: `fixed`, with the full live layer as the regression check (68 passed) Round 3 review IR-34 (Low): the state host and the line/position lookups still answered from the previous version at the deadline. Fixed 2026-11-16 (fix round V9): `current_state_host`, `command_containing_line`, `hover_at_json`, `definition_at_json` take the current snapshot (an outdated one raises); `sledgehammer_at_command_json` and `fill_probe_at_command_json` answer an outdated-snapshot error instead of naming a command of the previous version by index Round 3 fix-round review IR-52, IR-53: the refusal reached clients as 500 and fill rows as unexplained errors; now 409 `snapshot_outdated` and a skipped row with its reason (W7, W8, Bug 53). | `0e80273`, `64007d2` |  | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-30 | Low | The derived Py4J read timeout misses `ISABELLE_TIMEOUT_COMMAND` (a default escapes the `le=` cap), the checkpoint waits and the proof-state wait | `backend_waits.py:89-114` | fixed + verified 2026-11-16 (round 3 U10): `jvm_budgets_s` gains the command default, both checkpoint waits, the proof-state wait, the subgoal probe and the import-coverage wait; `BUDGET_OF` maps every row of `WAITS` to a budget, and the test checks both directions, so the two cannot drift apart; a configured `ISABELLE_TIMEOUT_COMMAND` above the request cap is clamped to it (`Timeouts.COMMAND_DEFAULT`), logged at gateway start. Unit `tests/test_srv30_read_timeout.py` (with `ISABELLE_TIMEOUT_COMMAND=7200` in a fresh interpreter: clamped to 3600, covered, warned) Round 3 review IR-32 (Low): the coverage test compared the table with itself, five backend calls (`node_settled`, `sledgehammer_at_command`(`_isar`), `fill_probe_at_command`, `enter_thy`) had no row, `enter_thy` had no Python bound, and sledgehammer and the fill probe read the request cap's budget. Fixed 2026-11-16 (fix round V10): rows and budgets for the five; sledgehammer (`Timeouts.SLEDGEHAMMER_MAX_S` + grace) and the fill probe have budgets of their own, from limits the request models now read from config; `ROW_OF_METHOD` maps every backend method the server calls to its row, and `tests/test_backend_waits_protocol.py` derives the calls from the source and the methods from the Protocol (the tautological test is gone) | `9ce993b`, `0a1f8e9` | `tests/test_backend_waits_protocol.py`, `tests/test_srv30_read_timeout.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| FILL-4 | Low | A fill step takes its sledgehammer slot before the session lock, and `/sledgehammer` does the same; a global slot is held while a session lock is awaited | `fill_sorries.py:526-557`; `routes/automation.py` | fixed + verified 2026-11-16 (round 3 U11; owner O4): `session_ops.start_op` / `run_op` take an optional `take_slot`, awaited once the session's lock is held (a refusal or an expired park releases the lock; nothing runs); the fill step, `/sledgehammer` and `/sledgehammer_at` pass their slot through it (`deps.sledgehammer_slot` now yields `take` and releases only a slot it took). A fill step that meets a busy session is skipped with its reason; the job goes on. Unit `tests/test_fill4_lock_before_slot.py`: a step waiting for its session's lock holds no slot; a busy session skips one step; the interactive route and a fill step on one session at one slot run one after the other; a refused slot releases the lock. Live sledgehammer and fill tests pass (two reset seeds hit PENDING 6b in the batch; both pass rerun) Round 3 review IR-31 (Low): the slot wait ran under the lock but outside `in_use` (a fill step parked at tier critical showed the session idle), the interactive slot wait had no bound, and the 409 text did not name the fill job. Fixed 2026-11-16 (fix round V10): `start_op` claims the session before the slot wait; `/sledgehammer` and `/sledgehammer_at` wait for a slot at most their lock wait, then 409 with nothing run; a 409 on a session with a fill job says so (`session_ops.busy_text`). Also: a slot taken for a fill step whose operation never started is released; SRV-34's sampler judges the pid it scanned (a reset inside the scan is left to the next sweep). Unit `tests/test_ir31_slot_wait.py` Round 3 fix-round review IR-55, IR-56: the slot wait now shares the request's deadline and answers 409 `sledgehammer_slots_busy`; a finished job no longer clears a new job's flag (W7, W8, Bug 53). | `d2e21a0`, `0a1f8e9` | `tests/test_fill4_lock_before_slot.py`, `tests/test_ir31_slot_wait.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-31 | Low | Phase reads time out but are never cancelled (a hung JVM pins the 4-worker pool) and a timeout reads as "alive"; `load_document` and fill read `last_chunk_report` after the operation lock is released; read calls have no Python wait | `session_memory.py:51,218-222`; `execution.py:184,195`; `fill.py:68`; `session.py` getters | fixed + verified 2026-11-16 (round 3 U12 (a)–(c)): (a) `session_memory.read_phase` bounds the phase reads in flight to the pool's four workers; a read that times out is cancelled if still queued and counted (`PHASE_READS`), and at the cap the death check answers "unknown" at once; (b) the document route and the fill POST read the report (and the entered theory) inside the operation; (c) every read getter waits with a bound, its JVM budget plus the grace (`backend_waits.budget_wait_s`; the rollback's settle budget joins the table as `Repl.SETTLE_TIMEOUT_S`). Unit `tests/test_srv31_small_items.py`; live report-probe, REPL-24, budget-0 and main-server seeds pass Round 3 review IR-33 (Low): a state probe could wait twice for a 10 s snapshot before its overlay budget started, beyond the Python wait, and an explicit smaller timeout (`get_proof_state`'s 30 s) overrode the budget wait. Fixed 2026-11-16 (fix round V9): the host reads the theory's end from its own snapshot (one wait, not two); every read's Python wait adds two snapshot waits (`backend_waits.SNAPSHOT_WAIT_S`, mirroring Scala's `UNBUDGETED_SNAPSHOT_MS`); an explicit timeout is a floor (`read_wait_s`). Unit `tests/test_ir33_read_waits.py` | `d0fea8c`, `64007d2` | `tests/test_ir33_read_waits.py`, `tests/test_srv31_small_items.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| REPL-39 | Low | `post_report_probes` catches only `ERROR`; any other exception escapes after the keep decision | `backend_probes.scala:163-168` | fixed 2026-11-16 (round 3 U12 (d)): `post_report_probes` turns every non-fatal exception into a probe failure, so the caller discards the chunk as D1 requires. No live trigger for a non-`ERROR` exception: `fixed`, resting on the code; the report-probe and budget-0 live tests still pass | `5d8ccc0` |  | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-32 | High | The API is not limited to its users: no authentication; CORS echoes any origin with credentials (live preflight); TCP binds `0.0.0.0` by default; compose publishes four ports on every interface and mounts the checkout read-write. Under the permissive default (owner MD0) a web page, the network or a Docker client could run ML (IR-17) | `main.py:272-278`; `config.py:54`; `docker-compose.yml:25-26,38,61,75,91` | fixed + verified 2026-11-16 — round 3 plan U15 (owner O7 (b) a Unix socket open to a group, O8 (c) written steps for an account of its own, O11 (a) CORS allowlist and a `127.0.0.1` default, O12 (a) a read-only checkout mount). 2026-11-16, first commit: CORS admits only `ISABELLE_CORS_ORIGINS` (none by default; live preflight from an unlisted origin gets no allow-origin header), TCP binds `127.0.0.1` by default, compose publishes all four ports on `127.0.0.1` and mounts the checkout read-only with writable binds for `logs/`, `server/repl/lib/`, `server/repl/thys/` and the training-metrics results (full live layer under the read-only mount: 88 passed). Second commit: `ISABELLE_SERVER_UDS` serves the API on a Unix socket and no TCP port (`server/app/core/uds.py`): the start refuses a socket directory that is a symlink, another account's, group-writable or open to others, and a path over `sun_path`; it replaces a stale socket and refuses a live one; `ISABELLE_SERVER_UDS_GROUP` sets the directory's group; the client (`uds=`), both MCPs (`…_SERVER_UDS`) and the evaluation scripts (`--uds`) connect through it; `docs/INSTALL_MANUAL.md` B9 gives the steps for an account of its own (untested here). Live: a second server on a socket serves the client and both MCPs, holds no TCP port, refuses `nobody` at the directory and admits `nobody` in the group. Third commit: permissive is the default (owner MD0); `ml_mode` in GET /, step, big-step and `verify_chunk` results; the `eval_*_server_client*` scripts stop on a server that is not strict unless given `--allow-permissive` (MD2); the strict live modules run on a strict server of their own. Full live layer against the permissive main server: 93 passed. Not tested: `docs/INSTALL_MANUAL.md` B9 as a whole. Owner's action (MD1): the shared server's `.env` pins `ISABELLE_ALLOW_ML_COMMANDS=false` before it pulls the flip | `d2bbae4`, `4f354ff`, `4fe490d` |  | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-33 | High | Small-step accepts the in-text cheats: a `sorry` step answers success with no flag (live s1); a lemma proved from an earlier chunk's sorried lemma reports `used_sorry: false` (live s2, both modes); `code_pred [skip_proof]`, `[[smt_oracle]]` and `eval` over an unsound setup pass `verify_chunk` | `API_models.py:193-211,481-487`; `routes/execution.py` | fixed + verified 2026-11-16 — round 3 plan U16 (owner: no cheats in strict small-step; O9 (a) `sorry` a flagged placeholder; O10 (a) the dependency flag in both modes; O13 (a); door with Isabelle's lexer, owner's choice). `IPS_Strict.ML` loads in every session; REPL.ML `strict_before` (door findings, own fact names) and `strict_after` (new facts with oracles) around each step (`services/strict_steps.py`). Strict: a cheat word or an unnamed goal is 422 `strict_refused` before the step runs (a document after its load, then reset); a fact resting on another oracle fails and rolls back the step (`error_kind: "oracle"`). Both modes: `used_sorry` and `oracles` on step, chunk and document results; s2's laundered lemma is flagged. Live: 14 cases (door on three routes, s1, s2, T1, T5, T6, T8, T9, T10, documents, fill, permissive O13); full layer 108 passed. Not live: a strict failure on a non-sorry oracle (every known route is a door word or the ML guard; unit-tested)  Reopened by the round 3 review (IR-18 to IR-22, High/Med). Fix round V2, 2026-11-16 (IR-18, IR-39, IR-36): unnamedness is read with Isabelle's own statement grammar (`Pure.thy:552-566`, behind the `(in L)` target) over every command of keyword kind `thy_goal_stmt`, so a name Isabelle reads as empty (`lemma "":`, `shows "":`, `"" [simp]:`) is unnamed: strict refuses it on step, chunk, document and big-step, permissive's O13 flags it. Live `tests/live/test_round3_review_strict_live.py` (before: 7 failures, the empty names passed and read as genuinely proved; after: passed, with the named forms, `(in L)`, `obtains` and every `thy_goal_stmt` keyword); the generator-equation exclusion now needs quickcheck's exact name shape and `skip_proof` as the only oracle (the equations are not concealed, live; a user-written fact of that exact shape stays excluded, recorded); V3 (IR-21, IR-22): a failed proof is a `failed` row, not a failed walk (a forked proof keeps its fact with a failed promise, and the join raised): the door's findings survive (live: a strict document with `by eval` and a failing proof is 422 and reset; before, 200 `probe_failed` and `by eval` kept), an honest failing step reports Isabelle's error with `error_kind: null` and no flag in both modes (before: `probe_failed` with a Java trace, or `used_sorry: true`), and a new fact resting on an earlier failed proof is `used_sorry` (permissive) or fails the step (strict); V4 (IR-19, O15 (a), IR-38): in the strict mode a step that fails is rolled back by the backend in the same call (note "strict mode: the step failed, so it was rolled back"), so no malformed step stays to change how PIDE lexes the next one; the door also runs after the step on the step's own commands as PIDE parsed them (`Document_Utils.own_commands_source`), and the `unnamed`/`sorry` flags come from there; the rollback after a strict finding is asked only for a kept step, and one that fails discards the session (`session_poisoned`). Live: the reviewer's S5 is rolled back and S6 fails; behind a strict document's open-comment tail the closing step is 422 "an unnamed `lemma`" from the door after the step; an honest failing strict step answers Isabelle's error and leaves the source unchanged; V5 (IR-21; owner Q1 2026-11-16, "Reset on all three"): a strict document keeps Isabelle's own errors and is reset on anything the guard refuses or cannot vouch for: a door finding (422), a fact resting on another oracle (the load fails), a check that could not run, and a load that timed out (never kept running unchecked: B-23's kept run is the permissive mode's only); the fill input is refused (422) for the first three and a timed-out fill load is reset and starts no job. Live: reviewer B's c1, c5 and f1 (a strict timed-out sync load answers the timeout and leaves no text; `by eval` plus a failing proof in a fill input is 422); V6 (IR-37): the names the theory held before a step stay in the prover under the step's token (`IPS_Strict.remember`/`recall`), instead of crossing Py4J and the overlay arguments both ways; a trivial step after 25 eight-constructor datatypes took 1.00 s (median of 6) and now takes 0.54 s, a fresh theory 0.43 s either way Round 3 fix-round review IR-40 to IR-42, IR-44, IR-45, IR-48, IR-49 (Medium/Low): a step continuing an open comment answered success; a strict `report: false` document was emptied on an Isabelle error; a probe failure masked a strict reset; the reason for a failed-proof flag was missing. Fixed in W1–W6 (Bug 52). Round 3 W-round review IR-60, IR-61 (Low): a step the backend did not keep read the previous step's flags; a failed split-pass reload hid its document reset and ended the fill job `done`. Fixed in X1, X2 (Bug 54). | `2512255`, `efc775e`, `5f576a6`, `696ee91`, `0d5add4`, `a10b639` | `tests/live/test_round3_review_strict_live.py` | internal notes (2026-11-15 implementation review; round 3 plan) |
| SRV-34 | Med | The memory sweep discards a healthy session mid-operation: `memory_policy.sample_sessions_rss` takes a session whose pid is gone for dead, but a reset (a `PUT …/document` load, a strict-mode door reset) starts a new prover, so the old pid vanishes while the operation runs; the session is closed under the in-flight request, which then hangs past the client's timeout (live: U16's run, the PUT never completed) | `memory_policy.py:212-230` | fixed + verified 2026-11-16 (owner: "Fix it now"; Bug 47; live seed `tests/live/test_srv34_sweep_live.py` fails before, passes after): the sweep skips a session in use and `discard_dead(idle_only=True)` re-checks under the lock; the request path's dead-prover check still judges a prover that dies during an operation Round 3 fix-round review IR-43: V10's claim before the slot hid a dead prover under a parked fill step; the sweep now skips only a session whose operation may use its backend (`session_ops.mid_operation`, W3, Bug 53). | `378eca7`, `0a1f8e9` | `tests/live/test_srv34_sweep_live.py` | PENDING §2 6b (hit 4 of 5 full live runs in round 3) |
| SRV-35 | High | Failure answers did not tell the caller why, what state the call left, or whether a retry helps: success-shaped no-ops, wedged sessions after a rejected header, `error: null` chunks, bare 404s for ended sessions, 500s with Java stacks; the MCP flattened the server's answers (audit G1–G47) | `server/app/errors.py`, `api/v1/answers.py`, `api/v1/outcomes.py`, routes, Scala texts, `mcp_servers/`, `client/` | fixed + verified 2026-11-17 (owner: "the caller is the 1st priority"; Bug 55): one answer contract with `state` and `retry` and a guard test (K1); C1–C4 fixed each finding, each live case failing before. The client raised a plain `httpx.HTTPStatusError`, so a failure answer's fields lived only on `exc.response` (caller-reporting M22); `client._base.ServerError` carries them and stays an `HTTPStatusError` (moved here from its docstring on 2026-11-27) | `623e83b`, `744853a`, `95324ff`, `068a490`, `473ab74` | `tests/test_caller_contract.py`, `tests/test_caller_contract_c2.py`, `tests/test_caller_contract_c3.py`, `tests/test_caller_contract_c4.py` | caller-reporting audit 2026-11-17 |
| SRV-36 | High | Strict small-step reads a step's text alone, but Isabelle reads it after the end of the kept document: when that document ends inside an open literal, a step whose own text passes every strict check can run ML in the session's prover before the token-boundary check (IR-40) rolls it back. ML in the prover can change what the session reports afterwards. | `core/input_guards.py`; `services/strict_steps.py` (the door reads the request text) | open — known hole, not to be fixed (owner, 2026-11-19: the step-by-step strict mode is frozen, option A; filtering text in front of Isabelle has no end point). Found live by the full-operation audit (F1, S1-1). The strict mode is documented as best effort because of it. |  |  | `claude-work/2026-11-19-audit-full-operation/` (evidence kept there, not here) |
| SRV-37 | High | A theory header may import a theory by file path, and the strict mode allows it: the imported theory loads into the session's prover with its ML, which can change the session's own strict checks (live: a step resting on `sorry` then answered as clean). Precondition: a theory file the server's account can read (in a shared deployment, one any local account can write). | `core/input_guards.py` (import names); Scala theory loading | open — known hole, not to be fixed (owner, 2026-11-19: the step-by-step strict mode is frozen, option A). Found live by the full-operation audit (F2, B-1). The strict mode is documented as best effort because of it. |  |  | `claude-work/2026-11-19-audit-full-operation/` (evidence kept there, not here) |
| FILL-5 | High | A split-pass leaf proved by an Isar proof or an `apply` chain counts as proved but is written back as `subgoal sorry`, so the row says `proved` while its text keeps `sorry` (audit F3) | `fill_stages.py` `split_with_leaves`, `finish_split` | fixed + verified 2026-11-19 (owner: write it, R1): `split_with_leaves` writes every proved leaf as `subgoal` followed by its proof, whatever its form (`by`, `using … by`, an `apply … done` chain, an Isar `proof … qed`), continuation lines indented, so a leaf counts as proved exactly when its proof is in the text. Unit `tests/test_full_operation_fixes.py` F3 (no `proved` row keeps a `sorry`). Not live: a split leaf needs an ATP; reviewed 2026-11-19 (re-audit, `REVIEW_FULL_OPERATION_ROUND2.md`: fixed) | `b7d38b5` | `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| FILL-6 | High | The split pass hands out leaf results by position over every `subgoal sorry` of the reloaded text, the submitted text's own included, so found proofs are dropped or pasted into another lemma (audit F4) | `fill_stages.py` `leaf_methods_by_split`, `run_split_pass` | **fixed** (G4 `f226bf9`; reviewed: `2026-11-20-verify-findings/AUDIT_G1_G6.md` G4, done; on local `main` since `a787dbf`); the 2026-11-19 fix was re-audited (`REVIEW_FULL_OPERATION_ROUND2.md`). fixed + verified 2026-11-19: the split pass records where each split skeleton lies in its text (`skeleton_spans`: the target's line plus the lines every earlier replacement adds); a leaf belongs to the split whose span holds its line, and the text's own `subgoal sorry` lines (first-pass targets) are not attacked again. Unit `tests/test_full_operation_fixes.py` F4 (a lemma with its own `subgoal sorry` before a split, and two splits) and the grouping test in `test_fill_stages.py`. Not live: a split needs an ATP; **re-audit G4** (2026-11-20, `f226bf9`): a skeleton's span starts on the line after the split `sorry` (first+1 to first+k), so the text's own `subgoal sorry` on that line (one-line apply style) takes no leaf; end-to-end tests through `start_fill` (G5, `0608553`, agent F's) | `97448c3`, `f226bf9` | `tests/test_full_operation_fixes.py`, `tests/test_premerge_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| FILL-7 | High | A `parallel` fill job leaves helper sessions leased when its cancel meets a running step, and a worker error does not stop the other workers (audit F5) | `fill_sorries._run_fill`, `fill_stages.run_pass`, `acquire_siblings` | **fixed** (G3 `035733b`; reviewed: `2026-11-20-verify-findings/AUDIT_G1_G6.md` G3, done; on local `main` since `a787dbf`); the 2026-11-19 fix was re-audited (`REVIEW_FULL_OPERATION_ROUND2.md`). fixed + verified 2026-11-19: a helper is released only once its own operation has ended (`fill_stages.release_siblings`, bounded by the job's longest step wait) and closed if it is still busy then; the first worker error cancels the other workers before the job ends `error`; a cancel during `acquire_siblings` releases the helpers acquired so far, and a helper whose load failed is released the same way. Unit `tests/test_full_operation_fixes.py` F5 (the audit's parallel probes, made tests: no helper step after the job's end, the helper released after an error and after a cancel, a helper acquired before a cancel released). Not live: two sessions and ATPs; the live fill tests (parallel 1) pass; **re-audit G3** (2026-11-20, `035733b`): the wait bound covers the try0/nitpick probe and a first load with its reset, and a helper whose operation outlasts it is released later by a task that waits for its lock, never closed; G5 (`0608553`): tests for an error stopping the other worker (M5a) and a failed-load helper's release (M5e) | `92ec201`, `035733b` | `tests/test_full_operation_fixes.py`, `tests/test_premerge_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| EVAL-1 | High | The small-step eval scripts count a failed step whose error text lacks the word "error" as accepted (audit F6) | `evaluation/scripts/eval_stats.py`, both small-step scripts | fixed + verified 2026-11-19: one decision, `eval_stats.step_accepted`: a step is accepted only when `success` is true, whatever its text; both small-step scripts use it, and the warning rescue (`is_warning_message`, `warning`, `warnings_ignored`, `theories_with_ignored_warnings`) is gone (the server never fails a step for a warning). Unit `tests/test_full_operation_fixes.py` F6: today's failure texts, and the 1-worker script's `run_theory` on a theory with a failed step (reported `ok` before); re-audit G5 (2026-11-20, `0608553`): the with-reuse script is tested too (its warning rescue put back fails); reviewed 2026-11-19 (re-audit, `REVIEW_FULL_OPERATION_ROUND2.md`: fixed) | `f92c73f` | `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| EVAL-2 | High | The MCP-comparison arbiter scores `theory_verified` without recording the server's mode or whether the file stays inside the gate (no ML, `axiomatization`, oracle or path import) (audit F7) | `evaluation/MCP-comparison/common/arbiter.py` | **fixed in part** (G1 `b62b805`, G2 `fa5eef0`; reviewed: `2026-11-20-verify-findings/AUDIT_G1_G6.md` G1, G2, done; the audit found R1 (Medium, permissive only: the arbiter's comment stripper does not know string or cartouche literals), recorded in PENDING.md, no row; on local `main` since `a787dbf`); the 2026-11-19 fix was re-audited (`REVIEW_FULL_OPERATION_ROUND2.md`). partly fixed: the arbiter records the server's `ml_mode` with every score (`record_verdict`, `AttemptResult.arbiter_ml_mode`; 2026-11-19, `e4c5429`); **the gate was removed (owner, 2026-11-19: "remove gate, its a failure"; G1, 2026-11-20)**: the scan labelled every cheat body of `tests/live/verdict_corpus.py` as inside (re-audit G1). A checker is designed and frozen (owner, 2026-11-20: `claude-work/2026-11-19-design-verdict-integrity/DESIGN.md`), so nothing says whether a permissive score rests on ML in the text. Unit `tests/test_premerge_fixes.py` G1; re-audit G2 (2026-11-20, `fa5eef0`): the arbiter matches `theorem`/`lemma` with exactly the target name and finds `sorry`, `oops` and `\<proof>`, both outside comments (an interim fix: the statement comparison is EVAL-3); G5 (`0608553`): each runner records the score with `ml_mode` **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `7beaee8`, `e4c5429`, `b62b805`, `fa5eef0` | `tests/test_premerge_fixes.py`, `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| DEPLOY-1 | High | The turnkey `docker run -p 8000:8000` gives an unreachable server: it binds 127.0.0.1 by default since SRV-32 (audit F8) | `deploy/export_turnkey.sh`, `docs/INSTALL_MANUAL.md` A6 | fixed 2026-11-19: the turnkey run lines (`export_turnkey.sh`'s runbook, INSTALL_MANUAL A6, `Dockerfile.export`'s header) carry `-e ISABELLE_SERVER_HOST=0.0.0.0` and publish on `127.0.0.1:8000:8000`, as compose does; the image keeps the 127.0.0.1 default, so a hand-typed `-p 8000:8000` cannot publish it on every interface. Unit `tests/test_full_operation_fixes.py` F8 reads every such run line (fails on the old ones). Not run live: building a turnkey image exports heaps; reviewed 2026-11-19 (re-audit, `REVIEW_FULL_OPERATION_ROUND2.md`: fixed) | `a67affb` | `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| SRV-38 | High | A timed-out `isabelle build` is killed without its Poly/ML process, which runs in its own session (audit F9; by reading) | `build_verify.kill_build_tree`, `heap_pool` | fixed 2026-11-19 (verified on a stand-in tree; the live check needs a build): every build (big-step, the heap pool, the global-theories tool) carries a fresh marker in its environment (`build_verify.build_env`, `IPS_BUILD_MARK`), and `kill_build_tree` kills the group (`killpg` on the pid, which works after the leader was reaped), then every process carrying the marker (`process_tree.kill_trees(marked(…))`), as the gateway does for its provers. Unit `tests/test_full_operation_fixes.py` F9 (Linux only, run in the container: a stand-in build whose child leaves the group with `setsid` is killed whole); REPL-34's env guard admits the marker, a random token. The old kill on the same stand-in left the detached process running. A live check with a looping proof under a big-step timeout is heavy: remote, on the owner's word; re-audit G5 (2026-11-20, `0608553`): the env test requires the marker on every build call (big-step, the heap pool, the global-theories tool); a dropped marker at any call site fails it; the group kill it builds on followed a hang: until 2026-11-14 a timed-out build got `proc.kill()` on the `isabelle` wrapper alone, then an unbounded `communicate()`, so its JVM and Poly/ML held the pipes and the big-step semaphore stayed taken (on the shared server `Build_525e2cf609_23d490e393` lived from 2026-11-13 06:57 for 29 h, with `builds_in_flight.bigstep=1`, four requests queued and the harness recording "verifier unavailable"; moved here from `bigstep/build_verify.py` on 2026-11-27); reviewed 2026-11-19 (re-audit, `REVIEW_FULL_OPERATION_ROUND2.md`: fixed by reading) | `88aadb3` | `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| SRV-39 | Med | `DELETE …/fill_sorries` answered `cancelled` while the job's step still held the session; a close at once then answered 409, and a release at once cancelled the job and answered 409 `unchanged` without `fill_job`; the admin close had the same gap (audit F11, = S1-3/S2-5) | `fill_sorries.cancel_job`, `routes/sessions.py` | **fixed** (G3 `035733b`; reviewed: `2026-11-20-verify-findings/AUDIT_G1_G6.md` G3, done; on local `main` since `a787dbf`); the 2026-11-19 fix was re-audited (`REVIEW_FULL_OPERATION_ROUND2.md`). fixed + verified 2026-11-19: `cancel_job` waits, bounded by the job's longest step wait, until its last step has left the session (`session_ops.wait_free`), for every caller (the cancel, release, the leased and the admin close); release and the admin close carry `fill_job` and the note, also in a 409. Unit `tests/test_full_operation_fixes.py` (four fail before); live `tests/live/test_full_operation_live.py` F11 (release, cancel-then-close failed before); **re-audit G3** (2026-11-20, `035733b`): `job_wait_s` covers the probe (4·try0_s + nitpick_s + 45 s) and a first load with its reset; when the job's last step still holds the session after the wait, `DELETE …/fill_sorries` answers `state: unknown`, `retry: check_state` and says why. Unit `tests/test_premerge_fixes.py` G3 (agent F's scale model) | `9909369`, `035733b` | `tests/live/test_full_operation_live.py`, `tests/test_full_operation_fixes.py`, `tests/test_premerge_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| TEST-3 | High | The live layer hides a failed close: `LiveSession.__exit__` swallows a non-2xx close and the poly guard kills the leftover prover and passes (audit F10) | `tests/live/support.py`, `tests/live/conftest.py` | fixed + verified 2026-11-19 (test plan A1): `LiveSession.__exit__` asserts its close when the test body succeeded (a 200, or a 404 for a session already gone; a 409 waited out after its `Retry-After` for up to 60 s; anything else fails the test; a failed close after the body raised is printed, so the test's own error stays first), and the poly guards still kill leftover provers but fail the test that left them. Unit `tests/test_full_operation_fixes.py` F10 (five fail on the old `__exit__`); the permissive light pass with it on: 81 passed, 0 failed, 9 min 29 s, so no other test leaves a session; reviewed 2026-11-19 (re-audit, `REVIEW_FULL_OPERATION_ROUND2.md`: fixed) | `0740aec` | `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| SRV-40 | Med | A `report: false` load that times out or inserts nothing answers `kept`/`change_input` and "the document is unchanged", but the previous document was reset and the source is empty (audit F12) | `api/v1/outcomes.document_outcome`, `routes/execution.py` | **fixed** (G6 `219c201`; reviewed: `2026-11-20-verify-findings/AUDIT_G1_G6.md` G6, done; on local `main` since `a787dbf`); the 2026-11-19 fix was re-audited (`REVIEW_FULL_OPERATION_ROUND2.md`). fixed + verified 2026-11-19: `document_outcome` reads the load's own result when there is no report (`report: false` never syncs, so it always reset the old document first): timed out → `reset`, `larger_timeout` and "the document is empty now"; nothing inserted → `reset`, `change_input`, Isabelle's line plus "the load reset the previous document first, so the document is empty now"; with a report, a load that left no command is `reset` the same way. Unit `tests/test_full_operation_fixes.py` F12; live `tests/live/test_full_operation_live.py` F12 (a `report: false` timeout and a not-inserted load, both report modes; each answered `kept` before; `GET …/source` empty after); re-audit G6 (2026-11-20, `219c201`): the load's `output` no longer ends "rolled back, the document is unchanged" after a reset (z4 P1) | `17ecc0f`, `219c201` | `tests/live/test_full_operation_live.py`, `tests/test_full_operation_fixes.py`, `tests/test_premerge_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| SRV-41 | Med | `acquire` with `reuse_dirty: false` hands out a session another holder used through `enter_theory` and `verify_chunk` (audit F13) | `session_manager.py` `_find_and_lease_session_locked` | fixed + verified 2026-11-19 (owner: any leased call counts, R5): the `LeasedSession` dependency marks the session `used` on every call under its lease, and `acquire` with `reuse_dirty: false` skips a used session as it skips one with history; one point, so no route can miss it, and reads count too (a fresh session costs a start, never another holder's text). Unit `tests/test_full_operation_fixes.py` F13 (the dependency, and the real manager's search); live `tests/live/test_full_operation_live.py` F13 (enter, chunk, release, acquire clean: the same session before, a new one after; two sessions for a few seconds); reviewed 2026-11-19 (re-audit, `REVIEW_FULL_OPERATION_ROUND2.md`: fixed) | `24f0e6e` | `tests/live/test_full_operation_live.py`, `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| SRV-42 | Med | A second `enter_theory` with imports on a begun theory answers 422 "entered but not begun: call enter_theory again", which loops; permissive keeps the refused header (audit F14) | `session.enter_thy`, `import_coverage.py` | fixed + verified 2026-11-19: before inserting its header, `enter_theory` with imports reads the node (`import_coverage.begun_with`): an empty node gets the header; a node holding exactly that header answers success with nothing inserted (a retry whose first try ran); any other text is 409 `theory_already_begun`, `unchanged`, `change_input`, naming the ways on (load a document, enter without imports, a new session). The server-built header is rolled back on failure in both modes (Bug 55's owner rule). Unit `tests/test_full_operation_fixes.py` F14; live `tests/live/test_full_operation_live.py` F14 (422 "not begun" before); the 15 live modules that enter theories pass (56 passed); reviewed 2026-11-19 (re-audit, `REVIEW_FULL_OPERATION_ROUND2.md`: fixed) | `21686b5` | `tests/live/test_full_operation_live.py`, `tests/test_full_operation_fixes.py` | full-operation audit 2026-11-19 (`claude-work/2026-11-19-audit-full-operation/`); plan `REPLY_REVIEW_FULL_OPERATION.md` |
| UPSTREAM-1 | High | Isabelle's kernel can derive `False` through the resolution cases of `thm.ML` (isabelle-users, "Soundness-critical issues in thm.ML", 2026-10-27). The maintainers acknowledged it on the list; no release fixes it | Isabelle2026 `src/Pure/thm.ML` (upstream) | open — upstream (owner Q6, 2026-11-19): IPS uses the distributed Isabelle only and applies no unofficial patch; verdicts will record the Isabelle version, so scores can be redone after an official fix. No IPS check can see such a derivation |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| IR-36 (note) | — | Quickcheck's generator equations are unsound (isabelle-users, 2026-11-05); the strict big-step check exempts them (SRV-25, IR-36) | `server/repl/src/ml/IPS_Strict.ML` (the exemption) | noted, no hole (owner Q8, 2026-11-19): the exemption covers only the equations' own entries. A fact derived from them carries `skip_proof`, and Isabelle's oracle query reports it (`claude-work/2026-11-19-design-verdict-integrity/q9_quickcheck_deps.txt`), so the frozen strict mode flags such facts |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| EVAL-3 | High | The MCP-comparison arbiter compares neither the theorem's statement nor the definitions with the problem's: a final file may prove a weaker or changed statement under the target's name | `evaluation/MCP-comparison/common/arbiter.py` | open — recorded only (re-audit and design study, 2026-11-20); the statement comparison comes with the checker, designed and frozen (owner, 2026-11-20). G2 made the name match exact **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| SRV-43 | Med | The writable binds `server/repl/thys` and `server/repl/lib` (docker-compose) let ML run in the permissive mode persist into later sessions and gateway starts | `docker-compose.yml` | open — recorded only (design study, 2026-11-20); isolation is frozen until the administrator approves and the server is free (owner) |  |  | design study `claude-work/2026-11-19-design-verdict-integrity/` |
| SRV-44 | High | A finished fill job outlived its lease: the next holder read it, `patched_text` included, and a POST with no `sorry` left the old job visible (verify J11, isolation A1) | `services/session_manager.py` (release), `routes/fill.py` | **fixed in part** (`c897cd2`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` A1, done, with residue; the re-audit found ISO-2 (Medium), tracked as SRV-50, and ISO-5 (Low, strict), recorded in Bug 57's list for after the merge, no row; on local `main` since `a787dbf`). Release forgets the job; a POST that starts no job forgets the older one. | `c897cd2` | `tests/test_isolation_round.py` A1 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| SRV-45 | High | The 404 `session_gone` of a discarded session gave its fill job to any caller with any `X-Lease-Id` (verify J11b, isolation A2) | `services/session_manager_helpers.py` (`note_ended`, `missing`), `memory_policy.discard_dead` | **fixed** (`1c1a184`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` A2, done; on local `main` since `a787dbf`). The ended record keeps a hash of the holder's lease; `fill_job` goes to that lease only. | `1c1a184` | `tests/test_isolation_round.py` A2, `tests/test_caller_contract_c3.py` | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| SRV-46 | High | A default acquire (`reuse_dirty: true`) gave the next client the previous holder's document, history, last report, checkpoints and fill job (verify J-N1, isolation A3) | `services/clean_start.py` (new), `session_ops`, `session_manager` (acquire) | **fixed in part** (`9b4fb7a`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` A3, done, with residue; the re-audit found ISO-2 (Medium), tracked as SRV-50, and ISO-3 (Low), tracked as FILL-12; on local `main` since `a787dbf`). Owner, A3 (a): a used session that goes to a new lease starts clean: records cleared at acquire, the document reset before the first non-load operation. Re-audit: a residue (ISO-2); see SRV-50. | `9b4fb7a` | `tests/test_isolation_round.py` A3 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| FILL-8 | Med | The fill registry kept the jobs of sessions that LRU or memory eviction or a gateway restart removed, each with the closed session object (verify J-N2, isolation A4) | `session_manager_helpers.note_ended`, `memory_policy.discard_dead` | **fixed** (`4ff8822`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` A4, done; on local `main` since `a787dbf`). Every session end stops and forgets its job in `note_ended`. | `4ff8822` | `tests/test_isolation_round.py` A4 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| MCP-10 | High | One LSP MCP process serving several agents over streamable HTTP shared sessions by file path: agents saw each other's sessions, and one agent's `isabelle_release_idle` ended another's file session and fill job (verify M3, isolation A5) | `mcp_servers/lsp/` (pool, server, app, memory_tools), `common/registry.py` | **fixed in part** (`c43ebcd`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` A5, done, with residue; the re-audit found its MCP-1 (Medium), tracked as MCP-13, and its MCP-2, MCP-3 (Low), tracked as MCP-14; on local `main` since `a787dbf`). Bindings keyed by (MCP connection, path), as stepwise; listing, advice and release act on the caller's own bindings. Re-audit: residues (MCP-1 to MCP-3); see MCP-13, MCP-14. | `c43ebcd` | `tests/test_isolation_round_mcp.py` A5 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| REPL-40 | Med | A line query on an indented line (`command_at_line`, goals at a line, `sledgehammer_at`) named the command before: the lookup started at column 0, in the whitespace span (verify M14, results B1) | `server/repl/src/main/scala/repl/document_utils.scala` (`command_containing_line`) | **fixed in part** (`32a8564`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B1, done, with residue; the re-audit found BIG-6 (Low), recorded in Bug 57's list for after the merge, no row; on local `main` since `a787dbf`). The lookup starts at the line's first non-blank column. | `32a8564` | `tests/live/test_line_queries_live.py` | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| EVAL-4 | Med | The comparison harness scored an arbiter failure (a 503, a timeout) as unsolved, and pass@1 counted it (verify M-N3, results B2) | `evaluation/MCP-comparison/common/arbiter.py`, `metrics.py`, `analyze.py` | **fixed in part** (`df22dc5`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B2, incomplete; the re-audit found its FILL-5 (Medium, a regression), FILL-6 (Medium) and FILL-8 (Low), tracked as EVAL-5 (FILL-8 in part); on local `main` since `a787dbf`). `arbiter_no_verdict`; such attempts are left out of pass@1 and counted apart. Re-audit: incomplete, with a regression (FILL-5); see EVAL-5. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `df22dc5` | `tests/test_isolation_round.py` B2 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| SRV-47 | Med | The big-step cache key left out `theory_name` and had no cap, so an answer depended on what the server saw before (verify P6, results B3) | `services/build_verify.py` | **fixed** (`6972a08`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B3, done; on local `main` since `a787dbf`). `theory_name` in the key; the cache and the per-text locks are bounded. | `6972a08` | `tests/test_isolation_round_bigstep.py` B3 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| SRV-48 | Med | Big-step answers carried `used_sorry: false`, `oracles: []`, `failed_proofs: []` although no walk ran (verify P2, results B4) | `routes/execution.py`, `schemas/API_models.py`, `schemas/answer_fields.py` | **fixed in part** (`7be6e16`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B4, done, with residue; the re-audit found BIG-5 (Low), recorded in Bug 57's list for after the merge, no row; on local `main` since `a787dbf`). `null` on every big-step answer; the field docs say so. | `7be6e16` | `tests/test_isolation_round_bigstep.py` B4 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| FILL-9 | Med | The fill status was wrong: a cancel left reasons null and lost the step's proof (J1); a budget-skipped target was split (J2); `patched_text` was wrong in pass 2 (J3); leaf verdicts never appeared and `current` passed `n` (J4) (results B5) | `services/fill_results.py` (new), `fill_sorries.py`, `fill_stages.py` | **fixed in part** (`5d63827`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B5, done, with residue; the re-audit found its FILL-1 (Medium) and FILL-7 (Low), tracked as FILL-16 (FILL-7 in part; its rest in Bug 57's list for after the merge); on local `main` since `a787dbf`). The cancel closes the rows and keeps a late step's result; no split of a skipped target; `pass2_text`; `leaves` per split row, `pass`, `current` in range. Re-audit: a residue (FILL-1); see FILL-16. | `5d63827` | `tests/test_isolation_round.py` B5 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| FILL-10 | Med | Another call could change the document between fill steps; the next step used the old command index (verify J10, results B6) | `api/v1/deps.py` (`EditingSession`), the document-changing routes | **fixed in part** (`7c214bd`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B6, incomplete; the re-audit found ISO-1 (Medium) and ISO-3 (Low), tracked as FILL-12, and ISO-4 (Low), recorded in Bug 57's list for after the merge, no row; on local `main` since `a787dbf`). 409 `fill_in_flight` for a call that changes the document while a job runs or loads. Re-audit: incomplete (ISO-1); see FILL-12. | `7c214bd` | `tests/test_isolation_round.py` B6 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| FILL-11 | Med | `max_total_s` was not kept: a started target's later steps, a granted slot and the split-pass reload ran past it (verify J12, results B7) | `fill_sorries._run_step`, `fill_stages` | **fixed in part** (`4cf0090`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B7, incomplete; the re-audit found its FILL-3 (Medium), tracked as FILL-13, FILL-2 (Medium), tracked as FILL-14, and FILL-4, FILL-9 (Low), tracked as FILL-15; on local `main` since `a787dbf`). No step, probe or reload starts after the deadline; an untried split returns to the hammer's verdict. Re-audit: incomplete (FILL-2 to FILL-4, FILL-9); see FILL-13 to FILL-15. | `4cf0090` | `tests/test_isolation_round.py` B7 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| MCP-11 | Med | After a fill cancel, or a job that ended unpolled, the next LSP tool read the job's document, not the file (verify M8, results B8) | `mcp_servers/lsp/pool.py`, `fill_tools.py`, `headers.py` (new) | **fixed in part** (`da9cd1a`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B8, done, with residue; the re-audit found its MCP-4 (Medium), tracked as MCP-12, and MCP-5 to MCP-7 (Low), recorded in Bug 57's list for after the merge, no row; on local `main` since `a787dbf`). A binding that follows a job asks the server and reloads the file once the job is over; the cancel answer keeps `state`, `retry`, `note`. Re-audit: a residue (MCP-4); see MCP-12. | `da9cd1a` | `tests/test_isolation_round_mcp.py` B8 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| SRV-49 | Med | Big-step `timeout` had no bounds (0, negative, inf, NaN), did not bound the slot and lock waits, and admission ran before the slot wait (verify P3, P4, P5, results B9) | `schemas/API_models.py`, `services/build_verify.py`, `memory_policy.build_admit`, `heap_pool.build`, `routes/heaps.py`, `main.py` | **fixed in part** (`7c6a67b`; reviewed: `2026-11-20-review-isolation-round/REAUDIT.md` B9, done, with residue; the re-audit found BIG-2 (Medium) and the first admission check's missing test, tracked as SRV-53, and BIG-1, BIG-3, BIG-4 (Low), recorded in Bug 57's list for after the merge, no row; on local `main` since `a787dbf`). Bounded `timeout`; the waits count in it (409 `bigstep_busy`); admission again once the slot is held, heap builds too. Re-audit: a residue (BIG-2); see SRV-53. | `7c6a67b` | `tests/test_isolation_round_bigstep.py` B9 | verify findings 2026-11-20 (`claude-work/2026-11-20-verify-findings/`); `claude-work/2026-11-20-impl-isolation-round/` |
| SRV-50 | Med | An operation did not check its lease again once it held the session's lock: the previous holder's late request (a PUT, a fill POST) ran on the next holder's session (re-audit ISO-2, round 2 A1) | `services/session_ops.py` (`check_request`), `api/v1/deps.py` (async lease dependencies) | **fixed in part** (`58ac30d`; reviewed: `2026-11-20-review-round2/REAUDIT.md` A1, done with residue; the re-audit found ISO2-2 (Low, test gaps), tracked as TEST-4, and ISO2-1, ISO2-3 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). The request's claim is checked under the lock; a session no longer under its lease answers the lease error, and nothing runs. | `58ac30d` | `tests/test_isolation_round2.py` A1 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| FILL-12 | Med | B6's `fill_in_flight` check ran before the operation lock: a document call that passed it before a fill POST ran between the job's load and its first step; the guard was tested on 2 of 7 routes (re-audit ISO-1, ISO-3, round 2 A2, A3) | `services/session_ops.py`, `api/v1/deps.py` | **fixed** (`7c5944a`; reviewed: `2026-11-20-review-round2/REAUDIT.md` A2 and A3 (`eedda6e`), done; on local `main` since `a787dbf`). Checked again under the lock; all seven routes, the fill load's window and the fill POST's single reset are tested. | `7c5944a`, `eedda6e` | `tests/test_isolation_round2.py` A2, A3 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| FILL-13 | Med | Parallel helper sessions were acquired and loaded after `max_total_s` (re-audit FILL-3, round 2 C1) | `services/fill_stages.py` (`acquire_siblings`) | **fixed in part** (`b49ad20`; reviewed: `2026-11-20-review-round2/REAUDIT.md` C1, done with residue; the re-audit found the surviving mutant C1c (FILL2-9, Low), tracked as TEST-4; on local `main` since `a787dbf`). No helper after the deadline; each helper load gets the time left. | `b49ad20` | `tests/test_isolation_round2_fill.py` C1 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| FILL-14 | Med | Work `max_total_s` cut inside a target read as tried and failed: a split with untried leaves said "none proved", untried leaves and a skipped isar retry had no reason, and the LSP advised "prove by hand" (re-audit FILL-2, round 2 C2) | `services/fill_splits.py` (`close_split`, new), `fill_stages.py`, `mcp_servers/lsp/fill_tools.py` | **fixed in part** (`78d5ae8`; reviewed: `2026-11-20-review-round2/REAUDIT.md` C2, done with residue; the re-audit found FILL2-6 and FILL2-8 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Untried leaves, the split and the skipped retry say `max_total_s`; the LSP advises calling again. | `78d5ae8` | `tests/test_isolation_round2_fill.py` C2 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| FILL-15 | Low | The probe and the split-pass reload checked `max_total_s` before their lock wait only; B7's checks were not pinned one by one (re-audit FILL-4, FILL-9, round 2 C3, C5) | `services/session_ops.py` (`check`), `fill_stages.py` | **fixed** (`3fc8e9d`; reviewed: `2026-11-20-review-round2/REAUDIT.md` C3 and C5 (`9562e50`), done; on local `main` since `a787dbf`). Both check the deadline again under the lock; one test per deadline check, each killed by its mutant. | `3fc8e9d`, `9562e50` | `tests/test_isolation_round2_fill.py` C3, C5 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| FILL-16 | Med | A cancel or an error during the split pass left split rows half done: a late leaf proof in `leaves` but not in `split.proved` or `patched_text`, an unchecked or all-failed skeleton in `patched_text`, untried leaves with no reason; `pass` said 1 during the reload (re-audit FILL-1, FILL-7 in part, round 2 C4) | `services/fill_stages.py` (`close_rows`), `fill_splits.py` (`reclose`), `fill_results.py` (`late_step`, `late_probe`) | **fixed in part** (`6b715f5`; reviewed: `2026-11-20-review-round2/REAUDIT.md` C4 and `85b5e79`, done with residue; the re-audit found FILL2-6 and FILL2-7 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Every end of the job closes the split rows the pass left open; a late leaf result closes its split again; `pass` reads 2 from the reload. | `6b715f5`, `85b5e79` | `tests/test_isolation_round2_fill.py` C4, pass | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| EVAL-5 | Med | B2 made every non-2xx answer "no verdict", so a strict server's 422 refusal of a cheat left pass@1 (a regression), while the server's own 200 "no verdict" answers (`check_unavailable`, memory) stayed unsolved (re-audit FILL-5, FILL-6, FILL-8 in part, round 2 B1, B4) | `evaluation/MCP-comparison/common/arbiter.py` (`verdict_of`), its README | **fixed in part** (`5905d5f`; reviewed: `2026-11-20-review-round2/REAUDIT.md` B1 and B4 (`5707497`), done with residue; the re-audit found EVAL2-1 (Medium), tracked as EVAL-9, EVAL2-5 (Low), tracked as EVAL-10, and EVAL2-6, EVAL2-7, EVAL2-9 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). The answer's `retry` decides, 2xx or not: change_input and larger_timeout are unsolved, every other answer no verdict; old rows keep their score. Owner decision 9 (b): a failed answer with no `retry` stops the run; see EVAL-6. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `5905d5f`, `5707497` | `tests/test_isolation_round2_arbiter.py` | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| SRV-51 | Med | A big-step build that ran out of memory answered `retry: change_input` (re-audit P7, round 2 B2) | `api/v1/outcomes.py` (`bigstep_outcome`), `routes/execution.py` | **superseded** by SRV-54 (owner decision 1: a memory build answers 503) (`68449d6`; reviewed: `2026-11-20-review-round2/REAUDIT.md` B2, superseded by decision 1; on local `main` since `a787dbf`). `retry: after_seconds`, `Retry-After: 5`, a note that it is no verdict. P-N2 (small steps) stays recorded. Owner decision 1 (2026-11-20): replaced, a memory build answers 503 `memory_pressure`; see SRV-54. | `68449d6` | `tests/test_isolation_round2_bigstep.py` B2 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| SRV-52 | Med | A big-step build that timed out after long waits (slot, lock, admission, the global-theory read) answered the 200 timeout, a verdict, though it did not have its full time (owner Q2 = (c), round 2 B3) | `services/build_verify.py`, `errors.py` (`BigStepTimeCut`), `core/config.py` | **fixed in part** (`f422847`; reviewed: `2026-11-20-review-round2/REAUDIT.md` B3, done with residue; the re-audit found BIG2-4 (Medium), tracked as SRV-67, BIG2-3 (Medium, older, conditional) and BIG2-7 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Waits over `Timeouts.BIGSTEP_SETUP_ALLOWANCE_S` (1 s): 503 `bigstep_time_cut`, unchanged, after_seconds, with the build's and the waits' times; else the 200 timeout as before. Owner decisions 2 (b) and 3: the allowance is relative and the 503 says `retry: unknown`; see SRV-56, SRV-55. | `f422847` | `tests/test_isolation_round2_bigstep.py` B3 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| SRV-53 | Med | Big-step's two memory admission checks waited on the admission lock and the default thread pool past the request's timeout, the second with the build slot held; the first check had no test (re-audit BIG-2, B9 gap, round 2 E1, E2) | `services/memory_policy.py` (`build_admit`), `build_verify.py` | **fixed in part** (`2f9eecd`; reviewed: `2026-11-20-review-round2/REAUDIT.md` E1, done with residue, and E2 (`ffc185b`), done; the re-audit found BIG2-5 (Low, the lock-wait bound has no test), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Both checks keep the request's deadline (409 `bigstep_busy` naming the memory check) and run on two admission threads of their own. Owner decision 4 (b): the heap route's first check too; see SRV-57. | `2f9eecd`, `ffc185b` | `tests/test_isolation_round2_bigstep.py` E1, E2 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| MCP-12 | Med | While a fill job ran its split pass, the LSP file tools read the job's skeleton text as the file (re-audit MCP-4, round 2 D1) | `mcp_servers/lsp/pool.py` (`read`), `scratch.py` (moved out), `fill_tools.py` | **fixed in part** (`236e879`; reviewed: `2026-11-20-review-round2/REAUDIT.md` D1, done with residue; the re-audit found MCP2-8 (Low), tracked as MCP-20, and MCP2-6 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). A read is shown only when the job's status says pass 1 before and after it; in pass 2 it answers `fill_in_flight` and reads nothing. | `236e879`, `5fdb92d` | `tests/test_isolation_round2_mcp.py` D1 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| MCP-13 | Med | An MCP connection that ended kept its prover sessions leased until the server's reaper (7200 s), out of reach of a reconnect (re-audit MCP-1, round 2 D2) | `mcp_servers/common/connections.py` (new), `lsp/pool.py`, `stepwise/pool.py`, `common/registry.py` | **fixed in part** (`defe6ae`; reviewed: `2026-11-20-review-round2/REAUDIT.md` D2, done with residue; the re-audit found MCP2-4 (Medium), tracked as MCP-19, and MCP2-5 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). The low-level `run()` is wrapped: when an MCP session ends, its sessions are released (LSP and stepwise); the READMEs say a reconnect starts anew. Owner decisions 7 (b), 8 (b): weak references and an idle release; see MCP-15, MCP-16. | `defe6ae` | `tests/test_isolation_round2_mcp.py` D2 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| MCP-14 | Low | `mcp>=1.2` allowed versions that do not pass `Optional[Context]` to a tool (M3 back without a warning); A5's tests missed the scratch 503 advice and the shared scratch kind (re-audit MCP-2, MCP-3, round 2 D3, D4) | `pyproject.toml`, `tests/` | **fixed** (`7f554a5`; reviewed: `2026-11-20-review-round2/REAUDIT.md` D3 and D4 (`ececa42`), done; on local `main` since `a787dbf`). `mcp>=1.14.1,<2`; tests with two connections for both 503 advices and the shared scratch sessions, each killed by its mutant. | `7f554a5`, `ececa42` | `tests/test_isolation_round2_mcp.py` D4 | re-audit 2026-11-20 (`claude-work/2026-11-20-review-isolation-round/`); `claude-work/2026-11-20-impl-isolation-round2/` |
| SRV-54 | Med | A small step, chunk or document load whose prover ran out of memory answered 200 with `error_kind: memory` and `retry: change_input` (a permissive step's failed text kept), a big-step one 200 `after_seconds`, and nothing else stopped (P-N2; owner decision 1: "when memory error occurs, all incremental actions should be immediately suspended") | `services/memory_suspension.py` (new), `services/session_ops.py` (`claim_adds`, `start_op`), `api/v1/deps.py` (`AddingSession`), `routes/execution.py`, `routes/fill.py`, `services/fill_sorries.py`, `kept_runs.py` | **fixed in part; its suspension superseded** by the memory round (SRV-105) (`c887678`; reviewed: `2026-11-20-review-round2/REAUDIT.md` R1, wrong on its trigger and incomplete; the re-audit found H1 (High), tracked as SRV-58, FILL2-1 to FILL2-3 (Medium), tracked as FILL-17 and FILL-18, and MEM2-7, tracked as SRV-65; the undo and the 503 stand; on local `main` since `a787dbf`). Undone in its own operation (a step rolled back, a load reset) and 503 `memory_pressure`, `retry: unknown`, with `suspension`; every session suspended (fill jobs stop, status error; kept runs reset); a suspended session refuses calls that add text while memory is critical; the caller's next call ends it; running steps finish. Re-audit (2026-11-21): wrong on its trigger (H1) and incomplete on fill jobs; see SRV-58 to SRV-61, FILL-17, FILL-18. | `c887678` | `tests/test_round2_decisions_memory.py` | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| SRV-55 | Med | The memory answers prescribed a wait (`retry: after_seconds`, `Retry-After: 5`, "try again later") though the server cannot know whether a retry helps, and a session create re-read memory up to 3 times, 2 s apart, before refusing (owner decision 3: "it is up to the caller whether to retry, so no automatic retry should be allowed") | `errors.py` (`Retry.UNKNOWN`), `services/memory_policy.py`, `sledgehammer_slots.py`, `build_verify.py`, `session_manager.py`, `core/config.py`, `api/v1/schemas/answer_fields.py`, `client/_base.py` | **fixed in part** (`0cb4d8d`; reviewed: `2026-11-20-review-round2/REAUDIT.md` R3a, done, and R3b (`7be00ad`), done with residue; the re-audit found MEM2-10 (Low), tracked as SRV-66, and BIG2-6 (Low), tracked as SRV-64; on local `main` since `a787dbf`). A new `retry` word `unknown`: 503 `memory_pressure`, `pool_full`, `bigstep_time_cut` say it, with their facts and no wait; one memory reading decides a create (`ISABELLE_MEMORY_ADMISSION_RETRIES` gone). Round 2 fixes: `bigstep_busy`'s memory reason too (SRV-64); the R3b reading after a close (SRV-66). | `0cb4d8d`, `7be00ad` | `tests/test_round2_decisions.py` R3 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| SRV-56 | Low | B3's setup allowance was a fixed 1 s, so a 600 s build that waited 2 s for a slot and timed out was called a server error, not a verdict (owner decision 2 (b)) | `services/build_verify.py` (`setup_allowance`), `core/config.py`, `errors.py`, `answer_fields.py` | **fixed** (`67c02ba`; reviewed: `2026-11-20-review-round2/REAUDIT.md` R2, done; on local `main` since `a787dbf`). Cut short only past max(1 s, 5% of the timeout). | `67c02ba` | `tests/test_round2_decisions.py` R2 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| SRV-57 | Low | The heap route's first memory check ran on the default thread pool with no bound (round 2 left it; owner decision 4 (b)) | `api/v1/routes/heaps.py`, `core/config.py` (`Heap.ADMISSION_WAIT_S`) | **fixed in part** (`5e80c43`; reviewed: `2026-11-20-review-round2/REAUDIT.md` R4, done with residue; the re-audit found BIG2-6 (Low), tracked as SRV-64; on local `main` since `a787dbf`). On the admission threads, bounded by 30 s: past it 409 `heap_busy`, `retry: unknown`, nothing built. | `5e80c43` | `tests/test_round2_decisions.py` R4 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| EVAL-6 | Med | A failed arbiter answer with no `retry` (a server older than the caller contract, such as `main` at c723e06, or a proxy's page) was "no verdict", so a run against such a server dropped every failure out of pass@1 and counted only successes (owner decision 9 (b)) | `evaluation/MCP-comparison/common/arbiter.py` (`verdict_of`, `ArbiterStop`, `run_until_stopped`), the four runners' `__main__`, its README | **fixed in part** (`adb4f5c`; reviewed: `2026-11-20-review-round2/REAUDIT.md` E9, done with residue; the re-audit found EVAL2-3 (Medium), tracked as EVAL-10, and EVAL2-2 (High, older), tracked as EVAL-8; on local `main` since `a787dbf`). Such an answer stops the run (exit 2, `STOPPED: …`, naming the HTTP status); `retry: unknown` is no verdict; no answer at all stays no verdict. Round 2 fixes: the stop narrowed to setup faults, with resume (EVAL-9, EVAL-12). **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `adb4f5c` | `tests/test_round2_decisions_eval.py` E9 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| EVAL-7 | Med | The evaluation harnesses repeated refused or failed IPS calls on their own: acquire/create and cold builds 12 times after Retry-After, a refused close for 60 s, T6's advance once at 600 s, the LSP runner's arbiter 4 x 15 s, memscale's recovery start every 5 s for 300 s (owner decision 3) | `evaluation/training_metrics/trainmetrics/` (`replay`, `t5_core`, `t6_core`, `run_t3`, `run_t4`), `MCP-comparison/run_isabelle_pool_server_lsp.py`, `memory_scaling/memscale/`, three READMEs | **fixed in part** (`f74d582`; reviewed: `2026-11-20-review-round2/REAUDIT.md` E3, done with residue; the re-audit found EVAL2-4 (Medium), tracked as EVAL-13, and EVAL2-8 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Each call is sent once; a refusal is recorded with the server's status, error, detail, state and retry and the harness goes on; the retry count fields stay, always 0. T6 and memscale's recovery changed design (recorded). Round 2 fixes: memscale's recovery and T6's try come back, gated by the memory facts (EVAL-14). **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `f74d582` | `tests/test_round2_decisions_eval.py` E3 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| MCP-15 | Low | Both MCP pools held the caller's MCP session object strongly (binding keys, registry owners, the failure streak); D2 dropped them only when the MCP session ended (owner decision 7 (b): weak references as a second safety) | `mcp_servers/common/connections.py` (`Conn`, `Connections`), `lsp/pool.py`, `stepwise/pool.py` | **fixed** (`2bc19d7`; reviewed: `2026-11-20-review-round2/REAUDIT.md` M7, done; on local `main` since `a787dbf`). Every record is keyed by a `Conn` handle that holds the session object weakly; one collected without its end is released on its own loop, else dropped and recorded as residue. | `2bc19d7` | `tests/test_round2_decisions_mcp.py` M7 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| MCP-16 | Med | A streamable-HTTP client that stopped without DELETE kept its prover sessions leased until the server's reaper (7200 s) (owner decision 8 (b)) | `mcp_servers/common/connections.py` (the timer), `common/guard.py`, both `config.py`, READMEs | **fixed in part** (`7d92df5`; reviewed: `2026-11-20-review-round2/REAUDIT.md` M8, done with residue; the re-audit found MCP2-1 and MCP2-3 (Medium), recorded in PENDING.md with decision 8's soft release, no row, and MCP2-9 (Low, tests), tracked as TEST-4; on local `main` since `a787dbf`). Each MCP server releases a connection with no call for `ISABELLE_MCP_[LSP_]IDLE_RELEASE_S` (1800 s; 0 disables) by its own timer; its next call is told (`mcp_note`) and starts fresh. Round 2 fixes: off by default (MCP-20). | `7d92df5` | `tests/test_round2_decisions_mcp.py` M8 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| MCP-17 | Med | The MCP servers repeated a caller's call by themselves (the LSP scratch call after a 404; a file binding's rebind-and-repeat after a 404; a read again after the fill job ended), and their memory advice named a wait the server could not know (owner decision 3) | `mcp_servers/common/memory_advice.py`, `common/guard.py`, `lsp/pool.py`, `lsp/scratch.py`, `lsp/app.py`, `lsp/fill_tools.py`, `stepwise/app.py`, READMEs | **fixed in part** (`01e3ff1`; reviewed: `2026-11-20-review-round2/REAUDIT.md` M3, done with residue; the re-audit found MCP2-2 (Medium), tracked as MCP-18, and MCP2-6, MCP2-7 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). No repeat (a lost session answers `session_gone`, the next call takes a fresh one; `fill_ended_during_call`); `retry: unknown` names no time; the memory answer's `state` is what the call left (the tier is `memory_state`); `bigstep_time_cut` keeps its word; a memory 503 a tool answers itself keeps the failure streak. | `01e3ff1` | `tests/test_round2_decisions_mcp.py` M3 | owner's decisions on round 2, 2026-11-20 (PENDING); `claude-work/2026-11-20-impl-round2-decisions/` |
| SRV-58 | High | Any client's ordinary text started the server-wide suspension: the classifier matched a pattern anywhere in an error text (a printed goal quoting `Out of memory`, a constant named `interrupt_*` at critical), and the suspension ran at any tier (re-audit H1 = MEM2-1, BIG2-1, FILL2-4; owner 1 (a)) | `services/success_checker.py` (`classify_error_kind`, `message_head`, `log_memory_line`), `memory_suspension.py` (`on_memory_error`), `import_coverage.py`, `fill_sorries.py` | **superseded** by the memory round, SRV-105, and the memory fix round, SRV-116 (`cb9a1d5`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` A1, incomplete; on local `main` since `a787dbf`). The server-wide part runs only when the tier, read once when the error is seen, is critical; a memory message is told by its own head (case-sensitive, after an optional marker and position prefix), `Interrupt` only as the whole message at critical. | `cb9a1d5` | `tests/test_round2_fixes_memory.py` A1 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-59 | Med | A `report: false` load and `enter_theory` lost the classifier's timeout exclusion: a timed-out call whose error said `Interrupt` at critical answered memory_pressure and suspended every session (MEM2-2) | `memory_suspension.py` (`load_undone`, `report_line`), `import_coverage.header_failure`, `errors.SessionError.timed_out`, `routes/execution.py` | **superseded** by the memory fix round, SRV-116 (`8a3a7a5`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` A2, done, with residue; on local `main` since `a787dbf`). Every classifier call passes the call's own `timed_out`. | `8a3a7a5` | `tests/test_round2_fixes_memory.py` A2 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-60 | Low | A session's suspension mark survived a new lease (MEM2-3; owner 1-ii (a)) | `services/clean_start.py` (`new_lease`), `session_manager.py` | **superseded by the memory round (SRV-105, 2026-11-25; design (B))**: the fix (`4d9506b`) was reviewed (`2026-11-23-review-round2-fixes/REAUDIT.md` A3, done) and is on local `main` since `a787dbf`. A new lease clears the mark; a new session has none. | `4d9506b` | `tests/test_round2_fixes_memory.py` A3 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| FILL-17 | Med | A suspension's stop read terminal while the job's last step still ran (its late proof then changed the rows and `patched_text`), and a job stopped before its task ran stayed `queued` for ever (FILL2-1, FILL2-3) | `services/fill_sorries.py` (`cancel_job`, `stopping`), `fill_stages.close_rows`, `memory_suspension._stop_job` | **superseded by the memory round (SRV-105, 2026-11-25; design (B))**: the fix (`a2927a0`) was reviewed (`2026-11-23-review-round2-fixes/REAUDIT.md` A4, A6, done, with residue) and is on local `main` since `a787dbf`. A suspension stops each job as DELETE does: the status turns terminal only once its steps left; a job that never ran ends `error` with every row's reason. Second fix round: cancelled at once again (FILL-21). | `a2927a0` | `tests/test_round2_fixes_fill.py` A4, A6 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| FILL-18 | Med | A fill POST whose load ran when a suspension began started its job after it (FILL2-2) | `routes/fill.py`, `memory_suspension.post_stopped` | **superseded by the memory round (SRV-105, 2026-11-25; design (B))**: the fix (`b56bdf6`) was reviewed (`2026-11-23-review-round2-fixes/REAUDIT.md` A5, done, with residue) and is on local `main` since `a787dbf`. No job starts: 503 memory_pressure, `state: kept`. | `b56bdf6` | `tests/test_round2_fixes_fill.py` A5 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-61 | Med | A build the OOM killer stopped (exit 137) answered 200 change_input, and a memory line past the 4000-character log tail was missed (BIG2-2) | `services/build_memory.py` (new), `build_verify.py` | **fixed in part** (`abb6cc1`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` A7, wrong on its log-text trigger; the re-audit found MEM3-1 (High), tracked as SRV-72; on local `main` since `a787dbf`). An exit by signal 9, or a memory line anywhere in the whole log, is no verdict: 503 memory_pressure. Second fix round: process facts only, never the log's text (SRV-72). | `abb6cc1` | `tests/test_round2_fixes_memory.py` A7 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-62 | Med | A memory answer did not say which memory ran out (decision 3, M1) | `memory_suspension.py` (`SCOPES`, `scope_of`), `memory_monitor.oom_kills`, `errors.py`, `routes/heaps.py` | **fixed in part** (`dd7e630`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` B1, done, with residue; the re-audit found MEM3-6 and MEM3-7 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). `memory_scope`: prover_cap, container or unknown, on every memory answer. | `dd7e630` | `tests/test_round2_fixes_memory.py` B1 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-63 | Low | A memory answer did not say what the prover used or where to look (M2) | `memory_suspension.probe_facts`, `errors.MEMORY_CHECK` | **fixed in part** (`e3e1d9a`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` B2, incomplete; the re-audit found MEM3-4 (Low), tracked as SRV-77; on local `main` since `a787dbf`). `heap_mb`, `rss_mb`, `probe_age_s` and `check`. | `e3e1d9a` | `tests/test_round2_fixes_memory.py` B2 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-64 | Low | `bigstep_busy` for the memory check said after_seconds and "retry later" (BIG2-6; owner 3-i (a)) | `errors.BigStepBusy(memory=True)`, `build_verify._busy` | **fixed** (`c0c6e78`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` B5, done; on local `main` since `a787dbf`). `retry: unknown`, its scope and `check`, no wait; the slot and lock reasons keep after_seconds. | `c0c6e78` | `tests/test_round2_fixes_memory.py` B5 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-65 | Med | A caller could not tell whether the server would admit a call now, nor see a suspension (M3, MEM2-7) | `memory_policy.admission_facts`, `memory_monitor.headroom_bytes`, `memory_suspension.suspension_facts`, `routes/memory.py` | **superseded by the memory round (SRV-105 (its suspension half) and SRV-107 (its headroom), 2026-11-25; design (B))**: the fix (`310321e`) was reviewed (`2026-11-23-review-round2-fixes/REAUDIT.md` B3, done, with residue) and is on local `main` since `a787dbf`. `GET /api/v1/memory`: `admission` (per field and build: admit, headroom), `suspension` and each row's `suspended`. Second fix round: a dry run of the create path (SRV-74); `suspended` on every row (SRV-77). | `310321e` | `tests/test_round2_fixes_memory.py` B3 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-66 | Low | A create right after a close was refused on a stale cgroup reading (M5, MEM2-10) | `memory_policy` (`note_release`, `admission_snapshot`), `session_manager_helpers.pop_ended_locked`, `core/config.py` | **superseded** by SRV-93, the replacement round (`fd60b0f`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` B4, done, with residue; on local `main` since `a787dbf`). A closed session's last RSS counts as freed until the reading shows it, at most `ISABELLE_MEMORY_RELEASE_LEDGER_S` (20 s). Second fix round: partial credit, nothing for a dead prover (SRV-73). Superseded in the replacement round: the release ledger is removed (SRV-93). | `fd60b0f` | `tests/test_round2_fixes_memory.py` B4 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-67 | Med | The project's client timed out before a timed-out build's answer arrived, so B3's 200 and 503 never reached the arbiter (BIG2-4; owner 2 (a)) | `client/execution.py` (`BIGSTEP_ANSWER_GRACE_S`) | **fixed in part** (`e0e058d`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` C1, done, with residue; the re-audit found EVAL3-8 and EVAL3-9 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). The read waits the request's timeout plus 60 s. | `e0e058d` | `tests/test_round2_fixes_client.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-68 | Med | No GC ran in idle sessions: a prover kept its grown heap (decision 8, L1) | `services/memory_gc.py` (new), the backend's `full_gc`, `session_manager_helpers.cleanup_once` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`2b552f7`) was reviewed (`2026-11-23-review-round2-fixes/REAUDIT.md` F1, incomplete) and is on local `main` since `a787dbf`. A full GC by `ML_Heap.full_gc` in sessions with no operation: idle 60 s at ok, every one at warning and above, largest first, once per idle period, under the session's lock. Second fix round: release and close wait, the probe settles, the pass is last and bounded, an owed reset is skipped (SRV-78 to SRV-80). | `2b552f7` | `tests/test_round2_fixes_gc.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-69 | Med | Poly/ML's out-of-store line reached no one: a prover that died of it said only prover_died (decision 8, L9; EVAL_D8b M1) | Scala `Repl_Session` (a `syslog_messages` listener, `store_lines_since`), `session_memory.store_lines_since`, `memory_suspension.store_line`, `routes/execution.py` | **fixed in part** (`2aa747b`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` F2, done, with residue; the re-audit found NET3-4 (Low), tracked as SRV-81, NET3-7 (Low), tracked as FILL-41, FILL-53, SRV-113 and SRV-117, NET3-8 (Low), tracked as TEST-5, and NET3-5, NET3-6, NET3-9 and NET3-12 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). The line is the preferred memory signal; a prover that died after it answers 503 memory_pressure, `discarded`, `new_session`, `prover_cap`. Second fix round: `retry: unknown` (SRV-75); the lines in the safety net's facts (SRV-81). | `2aa747b` | `tests/test_round2_fixes_memory.py` F2 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-70 | Med | The kernel's OOM killer did not follow the ladder (decision 8, L10) | `services/oom_ranking.py` (new) and hooks | **fixed in part** (`564cdd6`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` F3, done, with residue; the re-audit found NET3-11 (Low), tracked as SRV-81; on local `main` since `a787dbf`). Linux, best effort: solvers 1000, builds 900, unleased 800, leased idle 500, leased running 300; raise-only after a refused lowering. | `564cdd6` | `tests/test_round2_fixes_net.py` F3 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-71 | Low | The safety net's actions were not visible (decision 8, F6) | `services/safety_net.py` (new), `routes/memory.py` | **fixed in part** (`0fc137a`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` F6, incomplete; the re-audit found NET3-4 and NET3-11 (Low), tracked as SRV-81; on local `main` since `a787dbf`). `safety_net` in `GET /api/v1/memory`. Second fix round: L9's lines recorded, no pid (SRV-81). | `0fc137a` | `tests/test_round2_fixes_net.py` F6 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| TEST-4 | Low | Surviving mutants (ISO2-2, FILL C1c, P2, S2, MCP D1, D2) and timing-sensitive tests (FILL2-9) | `tests/` | **fixed in part** (`a6d9f14`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` E2, done, and E3, done, with residue; the re-audit found FILL3-5 (Low), tracked as FILL-28; on local `main` since `a787dbf`). Each mutant now fails a test; the deadline tests run on a fake clock (10 runs under load, no failure). | `a6d9f14`, `9a4d564`, `a46c450`, `93a31b6` | the tests named in the commits | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| DEPLOY-2 | Low | `.env.example` set `ISABELLE_MAX_LEASE_AGE=600`: a thinking agent's session ended after 10 minutes (F5) | `.env.example` | **fixed in part** (`7a4f569`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` F5, done, with residue; the re-audit found NET3-10 (Low), tracked as DEPLOY-3; on local `main` since `a787dbf`). 7200, the code default. Second fix round: the turnkey image too (DEPLOY-3). | `7a4f569` | — | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| MCP-18 | Med | A load reset by a memory error left the LSP's text cache on the old text (MCP2-2) | `mcp_servers/lsp/pool.py` | **fixed** (`eed4d3a`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` A8, done; on local `main` since `a787dbf`). A failed load not marked `unchanged` clears the cache. | `eed4d3a` | `tests/test_round2_fixes_mcp.py` A8 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| MCP-19 | Med | Under stdio a session still busy at the end stayed leased until the reaper (MCP2-4) | `mcp_servers/common/connections.py` (`run_stdio`), both `app.py`, READMEs | **fixed in part** (`f6ee08c`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` E1, done, with residue; the re-audit found MCP3-1 (Medium) and MCP3-3 (Low), tracked as MCP-22; on local `main` since `a787dbf`). SIGTERM releases first (at most 1.5 s); a session busy past the grace still stays leased, and the READMEs say so. Second fix round: the scratch sessions too, every release at once (MCP-22). | `f6ee08c` | same file, E1 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| MCP-20 | Low | The idle release defaulted to 1800 s, called "the server's idle timeout" (MCP2-8; decision 8 re-decided) | both MCP `config.py`, READMEs | **fixed in part** (`e32c77f`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` F4, done; the re-audit found MCP3-5 (Low), tracked as MCP-24; on local `main` since `a787dbf`). Off by default (0); the code stays until D5. | `e32c77f` | same file, F4 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| MCP-21 | Med | The MCP memory answers lacked the scope, the probe and the admission facts (decision 3, MCP side) | `mcp_servers/common/memory_advice.py`, `memory_facts.py` | **fixed in part** (`1828423`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` B1–B3 MCP side, done, with residue; the re-audit found MCP3-2 (Medium), tracked as MCP-23, and MCP3-4 (Low), tracked as MCP-24; on local `main` since `a787dbf`). Passed through, the advice worded by scope. Second fix round: the answer follows `state` (MCP-23); the admission wording (MCP-24). | `1828423` | same file, B1–B3 | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| EVAL-8 | High | A crashed attempt was scored from an earlier run's proof file (EVAL2-2) | the four MCP-comparison runners, `analyze.py` | **fixed in part** (`d948414`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` D1, done, with residue; the re-audit found EVAL3-7 (Low), tracked as EVAL-20; on local `main` since `a787dbf`). The final file is deleted when an attempt starts; a crash before the first round is `setup_failed`, out of pass@1. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `d948414` | `tests/test_round2_fixes_eval_d1.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| EVAL-9 | Med | A 422 on the arbiter's own input scored every attempt unsolved (EVAL2-1) | `common/arbiter.py` | **fixed** (`55bb8d6`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` D2, done; on local `main` since `a787dbf`). The stop is narrowed to setup faults: no `retry`, non-JSON, `never`, a 422 on the arbiter's own input, `theory_name_refused`. | `55bb8d6` | `tests/test_round2_fixes_eval_d2.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| EVAL-10 | Med | A stopped run left no mark, its prefix scored and a rerun counted it twice (EVAL2-3, EVAL2-5) | the runners, `analyze.py`, README | **fixed in part** (`cd0aa89`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` D3, done, with residue; the re-audit found EVAL3-6 (Low), tracked as EVAL-20; on local `main` since `a787dbf`). One folder per run with a manifest; `analyze.py` refuses an incomplete run; rows carry `run_id` and the rule. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `cd0aa89` | `tests/test_round2_fixes_eval_d3.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| EVAL-11 | Med | No check before a run: an old server, a wrong path, a timeout above the cap or a header that cannot build wasted the run (EVAL-D9-1) | `common/preflight.py` (new), the runners | **fixed in part** (`9d9ea78`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` D4, done, with residue; the re-audit found EVAL3-5 (Low), tracked as EVAL-20, and EVAL3-10 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). A preflight refuses the run (exit 3). **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `9d9ea78` | `tests/test_round2_fixes_eval_d4.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| EVAL-12 | Low | A stopped run could not continue (decision 9, resume) | the runners | **fixed in part** (`bf7b375`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` D5, done, with residue; the re-audit found that a resume skips setup-failed attempts (EVAL.md choice 3), tracked as EVAL-17; on local `main` since `a787dbf`). `--resume <run_id>` scores the unscored attempts once and runs only the missing ones. Second fix round: setup-failed attempts run again (EVAL-17). **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `bf7b375` | `tests/test_round2_fixes_eval_d5.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| EVAL-13 | Med | T4 read a 200 check_unavailable as a cold rejection (EVAL2-4) | `trainmetrics/run_t4.py` | **fixed in part** (`ee6cb13`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` D6, done; the re-audit found EVAL3-3 (Low), tracked as EVAL-19; on local `main` since `a787dbf`). T4's cold verdict reads `retry` as the arbiter does. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `ee6cb13` | `tests/test_round2_fixes_eval_d6.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| EVAL-14 | Low | memscale's recovery and T6's larger-budget try were removed with the retries (decision 3, M6) | `memscale/admission.py` (new), `experiments.py`, `t6_core.py` | **fixed in part** (`135ed29`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` B6, wrong (T6) and incomplete (memscale); the re-audit found EVAL3-1 (Medium), tracked as EVAL-15, EVAL3-2 (Medium), tracked as EVAL-16 and SRV-74, and EVAL3-4 (Low), tracked as EVAL-16; on local `main` since `a787dbf`). They come back, gated by `GET /api/v1/memory`'s admission facts (poll every 5 s, at most 600 s), then one try. Second fix round: the gates read the right facts (EVAL-15, EVAL-16, EVAL-18). **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `135ed29` | `tests/test_round2_fixes_eval_b6.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| FILL-19 | High | A fill row, or an interactive sledgehammer answer, said `proved` for a proof that rests on a lemma still containing `sorry` (the reviewer's M2 run 1: `using m2_false by auto`; FILL2-10; owner: "a lemma should never be proven by some lemma that contains sorry", i (a), ii (a)) | `server/repl/src/ml/REPL.ML` (`isabelle_pool_server_fill_check`, `del:`), Scala `fill_check_at_command`, `services/fill_checks.py` (new), `fill_sorries.py`, `fill_stages.py`, `fill_splits.py`, `success_checker.py`, `routes/automation.py`, `routes/positional.py`, `schemas/automation_models.py` (new), `mcp_servers/lsp/fill_tools.py` | **superseded** by design A in the replacement round, FILL-54 and FILL-55 (`fe2caeb`; reviewed: `2026-11-23-review-round2-fixes/REAUDIT.md` E4, incomplete; on local `main` since `a787dbf`). Every found proof is checked by Isabelle's record of its dependencies in the step's own operation: one resting on sorry is not used (`rests_on_sorry`, `rests_on` names the lemmas); one resting only on targets the job proved is used with `depends_on` and dropped when they are; sledgehammer gets `del:`; interactive suggestions resting on sorry are listed apart, never a success. Second fix round: the closed theorem, the final check, no credit by name, candidates (FILL-22 to FILL-25); resting suggestions out of the printed lists (FILL-26). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `fe2caeb`, `0be4465`, `0481aac`, `9bb89f4`, `e77a511`, `d5053a3`, `926dc0a` | `tests/test_fill_sorry_check.py`, `tests/live/test_fill_sorry_check_live.py` | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| FILL-20 | Low | The fill check's open edges (E4's residues): nitpick does not run for a target whose try0 proof was refused; a `sorry`-closed local fact used only through the simpset cannot be named, so it gets no `depends_on` credit (refused, the conservative side); a proof ending in `.`, `..` or `qed <method>` counts as unchecked; the check's cost on a large session (HOL-Analysis) and `parallel` > 1 live are not measured | `services/fill_checks.py`, `fill_stages.py` | **open** (recorded, after the merge) Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | — | — | re-audit of round 2 and the decisions, 2026-11-21 (`claude-work/2026-11-20-review-round2/`); `claude-work/2026-11-21-impl-round2-fixes/` |
| SRV-72 | High | Big-step's memory decision read client-shaped log text: `KILL SIGNAL` anywhere in the log, any line as a message head, so a theory's own output could make its failed build read as no verdict (MEM3-1) | `services/build_memory.py`, `build_verify.py`, `success_checker.py` (`log_memory_line` removed), `routes/execution.py` | **fixed in part** (`0b3624d`; reviewed: `2026-11-23-review-round2-fixes2/MEM.md` B1, done, with residue; the re-audit found MEM4-3 (Low) and MEM4-8 (Low), tracked as TEST-9, and MEM4-7 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Process facts only: the build's exit by signal 9 (137 or −9), or Isabelle's own record of the session's return code 137 in the build log database (`isabelle_session_info.return_code`, read only when written after the build started). | `0b3624d` | `tests/test_round2_fixes2_memory.py` B1 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-73 | Med | The release ledger credited a closed session's whole last RSS though the reading already showed part of it freed, and credited a dead prover's session (MEM3-2) | `services/memory_policy.py` (`pending_release_bytes`, `discard_dead`) | **superseded** by SRV-93 in the replacement round (`37cb054`; reviewed: `2026-11-23-review-round2-fixes2/MEM.md` B2, done, with residue; on local `main` since `a787dbf`). Only the part the reading does not show freed; nothing for a dead prover. Superseded in the replacement round: the release ledger is removed (SRV-93). | `37cb054` | `tests/test_round2_fixes2_memory.py` B2 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-74 | Med | The admission facts said `refuse` where a create would evict idle sessions and be admitted, and ignored the pool size (MEM3-3, the root of EVAL3-2) | `services/memory_policy.admission_facts`, `session_manager_helpers` (`would_admit_session`, `_relief_loop`) | **superseded by the memory round (SRV-107, 2026-11-25; design (B))**: the fix (`cbb3c01`) was reviewed (`2026-11-23-review-round2-fixes2/MEM.md` B3, done, with a regression: MEM4-1, tracked as SRV-82) and is on local `main` since `a787dbf`. A dry run of the create path's own rule, the relief's evictions and the pool size included. Third fix round: the dry run no longer rewrites the ledger (SRV-82). Superseded in the replacement round: the release ledger is removed (SRV-93). | `cbb3c01` | `tests/test_round2_fixes2_memory.py` B3 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-75 | Low | A prover that died at its own cap answered `retry: new_session`, while its scope says the same text fails again (owner Q4 (a)) | `routes/execution.py` (`_died_of_memory`) | **fixed** (`004bbdd`; reviewed: `2026-11-23-review-round2-fixes2/MEM.md` B4, done; on local `main` since `a787dbf`). `retry: unknown`; `state: discarded` says the session is gone. | `004bbdd` | `tests/test_round2_fixes2_memory.py` B4 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-76 | Low | With memory management off, a memory error at a critical reading still suspended every session (owner Q8) | `services/memory_suspension.py` (`Suspension.enforced`, `on_memory_error`, `admit`) | **superseded by the memory round (SRV-105, 2026-11-25; design (B))**: the fix (`8808758`) was reviewed (`2026-11-23-review-round2-fixes2/MEM.md` B5, done, with residue) and is on local `main` since `a787dbf`. No suspension; the 503 concerns the call alone. | `8808758` | `tests/test_round2_fixes2_memory.py` B5 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-77 | Low | `suspended` was missing on the leased and evictable rows of the memory facts, and one `probe_age_s` covered two readings of different ages (MEM3-4, MEM3-5) | `memory_policy.session_facts_row`, `memory_suspension.probe_facts`, `session_memory.record_mem_stats` | **superseded by the memory round (SRV-105 (its `suspended` half), 2026-11-25; design (B))**: the fix (`5ae17ba`) was reviewed (`2026-11-23-review-round2-fixes2/MEM.md` B6, done, with residue) and is on local `main` since `a787dbf`. `suspended` on every row; `probe_age_s` from the heap reading's own time, `rss_age_s` for the RSS. | `5ae17ba` | `tests/test_round2_fixes2_memory.py` B6 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-21 | Med | A suspension's stop no longer marked the job cancelled at once, so its loop took the next target and probed an open goal after the job's own memory error (FILL3-1, a regression of A4) | `services/memory_suspension.suspend_all` | **superseded by the memory round (SRV-105, 2026-11-25; design (B))**: the fix (`b8f766b`) was reviewed (`2026-11-23-review-round2-fixes2/FILL.md` C1, done) and is on local `main` since `a787dbf`. `cancelled` with `error`, at once; the stop task keeps the wait and the final close. | `b8f766b` | `tests/test_round2_fixes2_c1.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-78 | Med | Release and close answered 409 while the idle GC held the session (1–10 s), and the GC held it for a fixed sleep of 1 s per GB (NET3-2) | `services/memory_gc.py` (`held_off`, `gc_bound_s`), `routes/sessions.py` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`35e2292`) was reviewed (`2026-11-23-review-round2-fixes2/NET.md` F1, done, with residue) and is on local `main` since `a787dbf`. They wait, bounded by the GC's own bound, and no GC starts meanwhile; the GC settles by the next memory probe, which Isabelle2026's protocol loop runs after it. | `35e2292` | `tests/test_round2_fixes2_net.py` F1 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-79 | Med | The sweep's memory relief and gateway recovery waited for every GC of the pass, with no bound (NET3-3) | `session_manager_helpers.cleanup_once`, `memory_gc.sweep` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`d24fca2`) was reviewed (`2026-11-23-review-round2-fixes2/NET.md` F2, done, with residue) and is on local `main` since `a787dbf`. The GC pass runs last and starts no GC after half the sweep interval. Third fix round: the GC pass now runs before the relief (SRV-83, owner). | `d24fca2` | `tests/test_round2_fixes2_net.py` F2 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-80 | Low | The idle GC's operation ran a new lease's owed document reset (NET3-1) | `services/memory_gc.py` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`d9cde03`) was reviewed (`2026-11-23-review-round2-fixes2/NET.md` F3, done) and is on local `main` since `a787dbf`. A session that owes a reset is skipped, checked again under its lock. | `d9cde03` | `tests/test_round2_fixes2_net.py` F3 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-81 | Low | L9's out-of-store lines were not in the safety net's facts, and the facts showed process ids (NET3-4, NET3-11) | `memory_suspension.store_line`, `session_memory.StoreLine`, `oom_ranking.py`, `safety_net.py` | **fixed in part** (`8c0785a`; reviewed: `2026-11-23-review-round2-fixes2/NET.md` F4, done, with residue; the re-audit found NET4-3 (Low), recorded in PENDING.md, no row, and NET4-5 (Low), tracked as TEST-9; on local `main` since `a787dbf`). Each line a call reads is recorded once with its own time; the entries name the class and value, never a pid. | `8c0785a` | `tests/test_round2_fixes2_net.py` F4 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| DEPLOY-3 | Low | The turnkey image kept `ISABELLE_MAX_LEASE_AGE=600` (NET3-10) | `deploy/Dockerfile.export` | **fixed** (`468f414`; reviewed: `2026-11-23-review-round2-fixes2/NET.md` F5, done; on local `main` since `a787dbf`). 7200, the code default. | `468f414` | `tests/test_round2_fixes2_net.py` F5 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| TEST-5 | Low | F2's seven mutants survived the host suite; the sweep's GC call and the rows' `last_gc_at` were untested (NET3-8, NET3-13's tests) | `tests/` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`1d0fef4`) was reviewed (`2026-11-23-review-round2-fixes2/NET.md` F6, done) and is on local `main` since `a787dbf`. Each named mutant fails a test (17 run, 17 killed). | `1d0fef4` | `tests/test_round2_fixes2_net.py` F6 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| TEST-6 | Low | No live check of L1 or L9 on an Isabelle2026 prover (brief F7) | `tests/live/test_safety_net_live.py` | **superseded by the memory round (SRV-104 (its L1 half), 2026-11-25; design (B))**: the fix (`d13c2f7`) was reviewed (`2026-11-23-review-round2-fixes2/NET.md` F7, done, with residue) and is on local `main` since `a787dbf`. The idle GC drops a grown heap; a stderr line reaches the listener (permissive pass). | `d13c2f7` | `tests/live/test_safety_net_live.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| EVAL-15 | Med | T6's step gate read a flag the server never put in those rows and waited on the server-wide suspension (EVAL3-1) | `memscale/admission.py` | **superseded by the memory round (SRV-105, 2026-11-25; design (B))**: the fix (`4c37c43`) was reviewed (`2026-11-23-review-round2-fixes2/EVAL.md` D1, done) and is on local `main` since `a787dbf`. The session's own row and the tier: it waits only for a suspended session at critical. | `4c37c43` | `tests/test_round2_fixes2_eval_d1.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| EVAL-16 | Med | memscale's recovery gate never opened after release_half; a heap with no estimate row read as "no facts" (EVAL3-2, EVAL3-4) | `memscale/admission.py`, `experiments.py` | **superseded by the memory round (SRV-107 (its estimate-row half), 2026-11-25; design (B))**: the fix (`b268e3d`) was reviewed (`2026-11-23-review-round2-fixes2/EVAL.md` D2, done, with residue) and is on local `main` since `a787dbf`. Reads `admission.sessions[<heap>]`, else the `HOL` row, else `build`, and names the row; the server side is SRV-74. | `b268e3d`, `cb614f4` | `tests/test_round2_fixes2_eval_d2.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| EVAL-17 | Low | `--resume` never ran an attempt that failed in setup (owner Q6 (i)) | `common/run_driver.py` | **fixed in part** (`17ccc4a`; reviewed: `2026-11-23-review-round2-fixes2/EVAL.md` D3, done, with residue; the re-audit found EVAL4-3 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Setup-failed rows move to `setup_failed.jsonl` and the attempts run again. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `17ccc4a` | `tests/test_round2_fixes2_eval_d3.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| EVAL-18 | Low | T6 and E3 tried with no word on an IPS server without the facts; the preflight let such an arbiter in (owner Q6 (ii) (a)) | `memscale/admission.py`, `run_t6.py`, `experiments.py`, `common/preflight.py` | **fixed** (`7c5e048`; reviewed: `2026-11-23-review-round2-fixes2/EVAL.md` D4, done; on local `main` since `a787dbf`). Refused; a system with no memory endpoint gets one try, recorded `ungated`. | `7c5e048` | `tests/test_round2_fixes2_eval_d4.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| EVAL-19 | Low | T4 counted a cold `larger_timeout` as a rejection (EVAL3-3, owner Q6 (iii)) | `run_t4.py`, `metrics_t4.py`, `analyze_t4.py` | **fixed in part** (`ed2b371`; reviewed: `2026-11-23-review-round2-fixes2/EVAL.md` D5, done, with residue; the re-audit found EVAL4-4 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Its own column, `cold_timed_out`. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `ed2b371` | `tests/test_round2_fixes2_eval_d5.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| EVAL-20 | Low | The preflight judged the build host by the runner's OS and no heap's existence; the config hash missed the prompt variant and the MCP launch; D1's delete had no test (EVAL3-5, -6, -7) | `common/preflight.py`, `rundir.py`, the runners | **fixed in part** (`892211d`; reviewed: `2026-11-23-review-round2-fixes2/EVAL.md` D6, done, with residue; the re-audit found EVAL4-1 and EVAL4-2 (Low), recorded in PENDING.md, no row, and EVAL4-5 (Low), tracked as EVAL-21; on local `main` since `a787dbf`). The build host's heap listing (`ARBITER_LIGHT_HOST` overrides); both in the hash; a resume test for the delete. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `892211d` | `tests/test_round2_fixes2_eval_d6.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-30 | High | A row resting on the job's own proofs (`depends_on`) or a candidate read `proved`, sat in `patched_text` and counted in `filled` before the final check confirmed it, and a discard froze that state in the 404 `fill_job` (FILL4-1, root SORRY4-1; owner SORRY4-1 = (a)) | `services/fill_checks.py`, `fill_stages.py`, `fill_results.py`, `fill_final.py` (`ended_record`, `after_end`), `fill_sorries.py` (`_close_job`), `memory_policy.discard_dead` | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`e0fb1d5`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` A1, incomplete: FILL5-1 and FILL5-2 (High), tracked as FILL-39 and FILL-40; on local `main` since `a787dbf`). `awaiting_check` while the job runs (no `method`, not in `filled` or the `patched_text` shown); `proved` only when the final check confirms it; every end with no check leaves it `rests_on_sorry`, `confirmed: false`, with the reason, the 404 record included; an externally cancelled task ends as `_end_fill` (FILL4-5's `ended`). Fourth fix round: a split leaf on such a proof waits too (FILL-39); a late result is not confirmed (FILL-40). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `e0fb1d5`, `3eed9ec` | `tests/test_round2_fixes3_a1.py`, `tests/test_round2_fixes3_join.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| FILL-31 | Med | The final check read the memory state only before its first load, called no `on_memory_error` on its own out-of-memory, ran past `max_total_s` (the ETA did not count it), read the tier with management off, and stopped when a helper session was lost (FILL4-2, -3, -4, -8; owner decision 4) | `services/fill_final.py` (`why_not` under the lock, `eta_s`, `helper_lost`), `fill_sorries.py`, `fill_patch.py` | **fixed in part** (`0bc8e91`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` A4, done, with residue; the re-audit found FILL5-3 (Medium), tracked as FILL-41; its suspension half superseded by the memory round (SRV-105), its `max_total_s` gate kept; on local `main` since `a787dbf`). `why_not` before each load under the session's lock (suspended, critical with management on, past `max_total_s`); the load's line and `on_memory_error`; the ETA counts the check; the job's own session after a lost helper. Fourth fix round: the re-reads keep `max_total_s` too (FILL-43); the split reload's memory error (FILL-41). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `0bc8e91` | `tests/test_round2_fixes3_a4.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| FILL-32 | Med | `lemma_rests_on` named sorries the job proved for rows the final check did not re-check, and missed rules that entered an enclosing goal; a `consider … sorry` case fact was not refused (SORRY4-3, S8; owner decision 4) | `server/repl/src/ml/REPL.ML` (`enclosing_goals`, case premises), `fill_final.py` | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`5e0c629`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` A3, done, with a regression: SORRY5-1 and SORRY5-2 (Medium), tracked as FILL-35 and FILL-36; on local `main` since `a787dbf`). `prior` walks every enclosing goal after `solve_constraints` (a probe closes each inner goal); a case fact a sorry rule states is `sorry_hyp`; every kept row is re-read in the final check; the ML harness re-recorded. Fourth fix round: a failed sibling no longer makes the check fail (FILL-35); decision 4 for every rule (FILL-36). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `5e0c629` | `tests/test_round2_fixes3_a3.py`, `tests/test_fill_check_walk.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| FILL-33 | Med | A5 hid every interactive `apply` suggestion (two or more subgoals), with `retry: safe`; an assumption was named as a lemma that still contains sorry (SORRY4-2, a regression of A5; owner SORRY4-2 = (a)) | `REPL.ML` (`closing`, interactive), `success_checker.py`, `routes/automation.py`, `routes/positional.py` | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`1d602af`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` A2, done, with residue: SORRY5-1, SORRY5-6, SORRY5-7, R-1, tracked as FILL-35, MCP-35, TEST-10, FILL-37; on local `main` since `a787dbf`). A last `apply` and `prefer i apply` are checked on the subgoal; `assumptions` beside `lemmas`; "could not be checked" apart, `retry: unknown` (`change_input` when every proof rests on sorry). Fourth fix round: a method prover's status line too (FILL-37). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `1d602af` | `tests/test_round2_fixes3_a2.py`, `tests/live/` (both modes) | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| TEST-8 | Low | Surviving mutants of the final check (A3d, A3e) and FILL's F1, F2, F5, F6, F8, F12, F13, F16, S2; the docs said SORRY3-4 does not reproduce in 2026 (SORRY4-5, SORRY4-6, FILL4-10) | `tests/`, `REPL.ML`, `client/execution.py` | **fixed in part** (`d876bc6`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` A5, done, SORRY part with residue; the re-audit found SORRY5-5 (Low), corrected in the fourth fix round (FILL-34), and SORRY5-7 (Low), tracked as TEST-10; on local `main` since `a787dbf`). Each named mutant fails a test; SORRY3-4 reproduces in 2026 for `rule`, `fact` and the classical reasoner (`thm.ML:2556-2558`), so mutant A1a is not equivalent. | `d876bc6` | `tests/test_round2_fixes3_a5.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| SRV-82 | Med | The admission dry run rewrote the real release ledger: every `GET /api/v1/memory` and memory 503 could erase an ended session's credit, so a build the rule had admitted was refused, and one answer said `build: admit false` beside the room it showed (MEM4-1, a regression of B3) | `services/memory_policy.py` (`pending_release_bytes`, `prune_release_ledger`, `admission_facts`), `session_manager_helpers.would_admit_session`, `session_manager.py` | **superseded** by SRV-93 (the replacement round removed the release ledger) (`5abf198`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` B1, done, with residue: MEM5-1 (Low) and MEM5-6, tracked as SRV-86 and SRV-88; on local `main` since `a787dbf`). The ledger's read is pure; only a real reading prunes (the create path, a build's admission, the facts before their dry runs); one answer takes the credit once for every dry run in it. Fourth fix round: the prune in one lock hold (SRV-86); each drop taken once (SRV-88). Superseded in the replacement round: the release ledger is removed (SRV-93). | `5abf198`, `cc01124` | `tests/test_round2_fixes3_memory.py` B1 | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| SRV-83 | Low | The relief's evictions ran before the idle GC in each sweep, against the ladder's L1 before L2 (NET4-4; owner) | `session_manager_helpers.cleanup_once` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`4df17cf`) was reviewed (`2026-11-23-review-round2-fixes3/REAUDIT.md` B2, done, with residue: MEM5-2 and MEM5-7, tracked as SRV-87 and TEST-11) and is on local `main` since `a787dbf`. The bounded GC pass first, then the relief on a fresh reading; no GC pass when the gateway is dead. Fourth fix round: the relief waits for the pass at most its budget (SRV-87). | `4df17cf` | `tests/test_round2_fixes3_memory.py` B2 | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| SRV-84 | Low | With memory management off the sweep never read the tier, so L1 kept its ok rule and the sweep its normal interval at any pressure (NET4-2 = MEM4-9; owner Q8: L1 and L10 stay) | `session_manager_helpers.cleanup_once` | **superseded by the memory round (SRV-104 (its L1 half), 2026-11-25; design (B))**: the fix (`d4d1dac`) was reviewed (`2026-11-23-review-round2-fixes3/REAUDIT.md` B3, done, with residue: MEM5-3 (Medium), tracked as SRV-85) and is on local `main` since `a787dbf`. The tier is read once per sweep whatever the setting; only the relief depends on management. Fourth fix round: with management off a slot wait is never a park (SRV-85). | `d4d1dac` | `tests/test_round2_fixes3_memory.py` B3 | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| TEST-9 | Low | Surviving mutants N3, N4, N8, N10, B1d, B1e, B3f; a B5 test that asserted a fake's default; a stale docstring; CLAUDE.md did not say that a build at its own heap cap is a failed build (NET4-5, MEM4-8, MEM4-3) | `tests/`, `oom_ranking.py`, CLAUDE.md | **fixed in part** (`964d99a`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` B4, done, with residue; the re-audit found MEM5-7 (Low), tracked as TEST-11; on local `main` since `a787dbf`). Each named mutant fails a test (b_mutants.txt); a build at its own prover's cap answers 200 `change_input`, only a kernel kill 503. | `964d99a` | `tests/test_round2_fixes3_memory.py` B4 | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| MCP-27 | Med | A 200 answer with `state: discarded` (a prover found dead with no out-of-store line, as after a kernel OOM kill) did not drop the session; a fill status or cancel that answered 404 `session_gone` kept the binding (MCP4-1) | `common/client.is_discarded`, `lsp/pool.py`, `lsp/scratch.py`, `lsp/app.py`, `lsp/fill_tools.py`, `stepwise/app.py` | **fixed in part** (`b7bb88c`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` C1, done, with residue; the re-audit found MCP5-1 (Low), tracked as MCP-33, MCP5-7 (Low), tracked as MCP-35, and MCP5-5 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Any answer that says `discarded` drops the LSP binding, the scratch session and stepwise's theory; `isabelle_run_code` passes the contract's words. Fourth fix round: only the session the answer was about (MCP-33). | `b7bb88c` | `tests/test_round2_fixes3_mcp_c1.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| MCP-28 | Med | A stdio end while a stepwise `verify_batch` item or `enter_theory` ran left that session leased until the reaper (MCP4-2) | `stepwise/pool.py` | **fixed** (`646f7f6`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` C2, done; on local `main` since `a787dbf`). The session stays recorded for the connection until its close is seen; the end release closes the rest at once. | `646f7f6` | `tests/test_round2_fixes3_mcp_c2.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| MCP-29 | Low | An HTTP LSP MCP's end left its warm scratch sessions leased (MCP4-4; owner) | `common/connections.py` (`http_app`, `run_http`), `lsp/app.py` | **fixed** (`7ec9946`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` C3, done; on local `main` since `a787dbf`). The app's shutdown closes the scratch pool after every run ended. | `7ec9946` | `tests/test_round2_fixes3_mcp_c3.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| MCP-30 | Low | LSP wording: "call again" after a memory stop, lemma advice for lemmas the job proved, a refused read naming only the split pass, a scratch call's `discarded` line naming the file call; mutants E1-m5b, A2-m3, A2-m4 survived (MCP4-5, MCP4-6) | `lsp/fill_tools.py`, `lsp/pool.py`, `lsp/server.py`, `lsp/app.py` | **fixed in part** (`09c0695`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` C4, done, with a regression (Low); the re-audit found MCP5-3 (Low), tracked as MCP-34, MCP5-4, tracked as MCP-32 and FILL-41, and MCP5-6, tracked as MCP-35; on local `main` since `a787dbf`). Worded by case; the named mutants fail a test. Fourth fix round: a refused row's advice (MCP-34). | `09c0695` | `tests/test_round2_fixes3_mcp_c4.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| MCP-31 | High | The LSP could advise a row resting on the job's own proofs as proved before the final check confirmed it (the LSP side of FILL4-1) | `lsp/fill_tools.py`, LSP README | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`b7c1908`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` A1, LSP side, done, with residue: MCP5-2 (Low), recorded in PENDING.md; on local `main` since `a787dbf`). An `awaiting_check` row is never counted or advised as proved: the advice says it waits for the final check; checked against a real job's status (`tests/test_round2_fixes3_join.py`). Fourth fix round: the end advice from the server's fields (MCP-32). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `b7c1908`, `7ed0d1e` | `tests/test_round2_fixes3_mcp_a1.py`, `tests/test_round2_fixes3_join.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| EVAL-21 | Low | On a light build host the preflight skipped a problem whose heap was absent, so its first scoring built the heap (EVAL4-5; owner) | `evaluation/MCP-comparison/common/preflight.py`, README | **superseded** by EVAL-22 (`04c01eb`; reviewed: `2026-11-23-review-round2-fixes3/REAUDIT.md` C5, done, with residue: EVAL5-1 and EVAL5-4, tracked as EVAL-22; on local `main` since `a787dbf`). Such a problem refuses the run (exit 3) before any probe. Superseded by EVAL-22 (owner Q4: a light host leaves out each problem, it does not refuse the run). | `04c01eb` | `tests/test_round2_fixes3_eval_c5.py` | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| FILL-34 | Low | The final check's remaining edges: a DELETE that meets the job's own end answers `cancelled: true` for a job that ends `done` (FILL4-6); in the permissive mode the final load's own errors are not read, a clean row whose proof fails there gets `confirmed: false` through its re-check only (FILL4-7); release, close and reap give one reason; an assumption equal to a sorry rule's case premise counts as resting on it; a later sibling's sorry is not in `prior` (an earlier one is; corrected in the fourth fix round, SORRY5-5); the climb stops at 16 levels | `services/fill_final.py`, `REPL.ML` | **open** (recorded). Fourth fix round: the release/close/reap reasons (FILL-42); the case-premise limits now in FILL-38. FILL4-6 still holds: a DELETE that meets the job's own end answers `cancelled: true` (`fill_sorries.py` `cancel_job`, the `job.ending` wait); the fourth fix round did not handle it (corrected in the fifth fix round, EVAL6-3) Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | — | — | re-audit of the second fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes2/`); `claude-work/2026-11-23-impl-round2-fixes3/` |
| FILL-35 | Med | One failed earlier sibling (a forked `by`) made the check of every proof in a later case fail: the fill row read `error`, the interactive answer hid every suggestion with `retry: unknown`, and an obtain whose proof failed read as an unnamed sorry (SORRY5-1, a regression of FILL-32) | `server/repl/src/ml/REPL.ML` (`sorry_parts`, `check_proof`) | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`cf6f3fa`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A3, incomplete; regression: SORRY6-1 (High), tracked as FILL-47; on local `main` since `a787dbf`). The goals around the proof are walked guarded, node by node; a failure is `prior` "a proof that failed", never a sorry; the interactive check reads no `prior`; the harness reproduces the fork. Corrected in the fifth fix round (SORRY6-1, SORRY6-2): Isabelle2026 reads a derivation only as a whole, so the guard works per theorem, not per node, and a level with a failed proof hides a sorry there (FILL-47); "reports both" was wrong. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `cf6f3fa` | `tests/test_round2_fixes4_a3.py`, `tests/live/test_sorry_rule_round4_live.py` (both modes) | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-36 | Med | Decision 4 missed a case fact behind a raw `{ … }` block, a rule stated with ∀/⟶ and apply-style `subgoal premises`, and its case-premise match used the rule's variables as wildcards (SORRY5-2, SORRY5-3, S2; owner Q2 (a)) | `REPL.ML` (`enclosing_goals`, `case_instance`) | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`7ab5a4f`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A4, done, with residue: SORRY6-4 (Medium) and RV6-1 (Low), tracked as FILL-45 and FILL-46; on local `main` since `a787dbf`). The climb closes raw blocks; each level's case premises as instantiated in its goal, read rulified; an assumption must equal one. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `7ab5a4f` | `tests/test_round2_fixes4_a4.py`, `tests/live/test_sorry_rule_round4_live.py` (both modes) | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-37 | Low | A method prover's status line ("simp found a proof...") still named the method of a suggestion that rests on sorry (R-1) | `success_checker.sledgehammer_fields` | **fixed** (`1d89f9a`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A6, R-1 holds live; on local `main` since `a787dbf`). The status lines of a prover that is the resting proof's method are not shown. | `1d89f9a`, `a09abe8` | `tests/test_round2_fixes4_a6_r1.py`, `tests/live/test_sledgehammer_apply_live.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-38 | Low | Decision 4's remaining limits: not seen: what an enclosing goal receives after the target (a later sibling), goals above the 16th enclosing one, an apply-style subgoal premise used without `subgoal premises`, a rule whose premise has not the case premise's shape; counted although unused: an assumption at an obtain's level, a same-shaped fact given by `using` before `proof` | `REPL.ML`; the one list is REPL.ML's ("Known limits: the ONE list"; fifth fix round EVAL6-4): CLAUDE.md and `client/execution.py` point to it, the LSP fill docstring copies it in short, numbered as there | **open** (recorded); fifth fix round: the list now has eleven items, (1) is FILL-47 Replacement round: the limits are Isabelle's own blind spots, one list in `client/fill_limits.py` (MCP-39). | — | — | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-39 | High | A split leaf found while the split pass's text held pass-1 proofs that waited for the final check stayed `proved` and in `patched_text` when an end with no check dropped those proofs (FILL5-1; owner Q1 (a)) | `fill_stages.py`, `fill_checks.py`, `fill_final.py` | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`e910054`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A1, done, with residue: FILL6-4 (Low), tracked as FILL-49; on local `main` since `a787dbf`). Such a leaf waits with them (`depends_on`, `awaiting_check`); no end without the check leaves it proved; a leaf whose re-check cannot run is not proved. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `e910054` | `tests/test_round2_fixes4_a1.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-40 | High | A step that ended during the final check's lock wait read `confirmed: true` without any check (FILL5-2) | `fill_final.py`, `fill_results.py` | **fixed** (`8c63869`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A2, done; on local `main` since `a787dbf`). Only rows the check planned and checked are confirmed; a later result is handled as `after_end` handles one. | `8c63869` | `tests/test_round2_fixes4_a2.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-41 | Med | The split reload read no memory error, and a step, probe, final load or POST whose prover died after Poly/ML's out-of-store line was neither a memory error nor ran the critical tier's server-wide part (FILL5-3, MCP5-4; the fill paths of NET3-7) | `fill_stages.py`, `fill_sorries.py`, `fill_final.py`, `fill_memory.py` (new), `routes/fill.py` | **fixed in part** (`c195a1d`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` B1, done, with residue; the re-audit found FILLEND6-1 (Medium), tracked as FILL-51, and FILLEND6-3, FILLEND6-4, FILLEND6-6 (Low), tracked as FILL-53; its `on_memory_error` half superseded by the memory round (SRV-105); on local `main` since `a787dbf`). Read as the final load is (`load_undone` with `since`, `on_memory_error`); the line is read before the hooks discard the session. | `c195a1d` | `tests/test_round2_fixes4_b1.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-42 | Med | No field said who stopped a fill job or why its final check did not run; the LSP matched three phrases; a release, a close and the reap gave one reason (owner Q4; EVAL5-3) | `fill_ends.py` (new), `fill_final.py`, `fill_sorries.py`, `routes/sessions.py`, `memory_suspension.py`, `session_manager_helpers.py`, the status model, `client/execution.py` | **fixed in part** (`0a6a871`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` C1, done, with residue; the re-audit found FILLEND6-2 (High), tracked as SRV-91, FILLEND6-5 (Low), tracked as SRV-92, and RV6-2 (Low), tracked as FILL-50; on local `main` since `a787dbf`). `stopped_by` and `final_check.cause`, words defined once; each end its own reason; the reaper's 404 carries the job's last state (`0ffe533`); the LSP's reading checked on real bodies for each cause. | `0a6a871`, `aec8728`, `0ffe533` | `tests/test_round2_fixes4_c1.py`, `tests/test_round2_fixes4_join.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-43 | Low | The final check's re-reads ran past `max_total_s` (SORRY5-4) | `fill_final.py` | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`4dd5444`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A5, wrong in one path; regression: FILL6-1 (High), tracked as FILL-48; on local `main` since `a787dbf`). No re-read starts past it; a waiting row it did not reach is not proved; a clean row keeps its first-pass `lemma_rests_on` with a note. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `4dd5444` | `tests/test_round2_fixes4_a5.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| FILL-44 | Low | A dropped candidate read `awaiting_check` under a terminal status; `per_subgoal` showed waiting or dropped steps as proved; a cancel during the job's own end left `ended` unset (FILL5-4, FILL5-5, FILL5-6) | `fill_final.py`, `fill_checks.py`, `fill_sorries.py` | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`07762f2`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A6, done, with residue: FILL6-2 and FILL6-3 (Low), tracked as FILL-49; on local `main` since `a787dbf`). Each settled. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `07762f2` | `tests/test_round2_fixes4_a6.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| TEST-10 | Low | Survivors A2-8, A3-2, A3-7, six record lines no test asserted (SORRY5-7), and mutant A1m (`stages` counts awaiting rows as settled; FILL5-7) | `tests/` | **fixed in part** (`6479189`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` A7, done, with residue; the re-audit found SORRY6-2 (Low, docs), tracked as FILL-47; on local `main` since `a787dbf`). Each named mutant fails a test; the six lines are asserted. | `6479189`, `f4a59d2` | `tests/test_round2_fixes4_a7.py`, `tests/test_round2_fixes3_a1.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| SRV-85 | Med | With memory management off a queued fill step read "parked (critical)" (MEM5-3, a regression in reach of the third round's B3) | `services/sledgehammer_slots.py` (`parked_reason`) | **fixed** (`5fd5368`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` B2, done; on local `main` since `a787dbf`). With management off a wait for a slot is a queue, never a park. | `5fd5368` | `tests/test_round2_fixes4_memory.py` B2 | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| SRV-86 | Low | The ledger's prune read and wrote in two lock holds, so a close noted between them was lost (MEM5-1, a regression of the third round's B1) | `services/memory_policy.py` | **superseded** by SRV-93 (the replacement round removed the release ledger) (`538a4b9`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` B5, done; on local `main` since `a787dbf`). One hold for the read and the write. Superseded in the replacement round: the release ledger is removed (SRV-93). | `538a4b9` | `tests/test_round2_fixes4_memory.py` B5 | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| SRV-87 | Low | Eviction (L2) at critical waited for one GC past the pass budget, up to the GC's own bound (MEM5-2; owner Q3 (a)) | `session_manager_helpers.py` (`_await_gc_pass`), `memory_gc.py` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`1af123c`) was reviewed (`2026-11-24-review-round2-fixes4/REAUDIT.md` B3, done, with residue: MEM6-2 and MEM6-3 (Low), tracked as SRV-90) and is on local `main` since `a787dbf`. The relief waits for the pass at most its budget; a GC still running goes on and the relief skips its session. Fifth fix round (SRV-90, MEM6-3): no longer one pass at a time: each sweep starts its own pass over the due sessions not in a GC, at most two. | `1af123c` | `tests/test_round2_fixes4_memory.py` B3 | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| SRV-88 | Med | Each ledger entry took the reading's whole drop, so two ends claimed one drop (MEM4-4), and a create that evicted read its own eviction out of an earlier credit while the facts kept it: the facts admitted where the create refused (MEM5-6; owner: before the merge) | `services/release_ledger.py` (new), `memory_policy.py` | **superseded** by SRV-89 (the fifth fix round's liveness rule) and SRV-93 (the release ledger removed) (`5affbb7`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` B4, incomplete; unsafe direction: MEM6-1 (Medium), tracked as SRV-89; on local `main` since `a787dbf`). One rule: the drop taken once, first-ended first; the prune folds a dropped entry's later drop into the next entry's base. Superseded in the fifth fix round by the liveness rule (SRV-89, owner Q4): a credit counts while the prover lives, with no drop splitting. | `5affbb7` | `tests/test_round2_fixes4_memory.py` B4 | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| TEST-11 | Low | Survivors R1b, R1g, R5_B3c, R3c; no host test of MEM4-3's 200; the harness README listed a build at its own cap as no verdict (MEM5-7) | `tests/`, `evaluation/MCP-comparison/README.md` | **fixed in part** (`9e3b481`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` B6, done, with residue; the re-audit found MEM6-4 (Low, test gaps), tracked as TEST-12; on local `main` since `a787dbf`). Each named mutant fails a test (10 of 10 with B's own); the README says a build at its own cap is unsolved. | `9e3b481` | `tests/test_round2_fixes4_memory.py` B6 | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| MCP-32 | Low | The LSP chose its fill wording by three phrases, and "memory is critical" alone read as a memory error (owner Q4; the LSP half of MCP5-4) | `mcp_servers/lsp/fill_advice.py` (new), `fill_tools.py`, LSP README | **fixed in part** (`bd757a7`; reviewed: `2026-11-24-review-round2-fixes4/MCP.md` C1, LSP side, done, with residue; the re-audit found MCP6-3 (Low), tracked as FILL-52, and MCP6-4 (Low), tracked as MCP-37; on local `main` since `a787dbf`). The advice reads only `stopped_by` and `final_check.cause`. | `bd757a7` | `tests/test_round2_fixes4_mcp_c1.py`, `tests/test_round2_fixes4_join.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| MCP-33 | Low | A late `discarded` answer dropped a stepwise theory entered after the call began (MCP5-1, a regression of MCP-27) | `common/client.py`, `common/guard.py`, `stepwise/app.py`, `stepwise/pool.py` | **fixed** (`6dcbc7b`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` C2, done; on local `main` since `a787dbf`). The drop names the session that answered. | `6dcbc7b`, `2eb6e1d` | `tests/test_round2_fixes4_mcp_c2.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| MCP-34 | Low | A row the final check refused got "call again" and no lemma advice (MCP5-3, a regression of MCP-30) | `lsp/fill_advice.py` | **fixed in part** (`755cd36`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` C3, done, with residue; the re-audit found MCP6-1 (Low), tracked as FILL-52; on local `main` since `a787dbf`). A refused row keeps the lemma advice; a cancelled job's "not tried" list leaves out tried rows. | `755cd36` | `tests/test_round2_fixes4_mcp_c3.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| MCP-35 | Low | The advice named no `assumptions`; the fill docstring kept the old `consider` limit; six mutants survived (SORRY5-6, MCP5-6, MCP5-7) | `lsp/fill_advice.py`, `lsp/fill_tools.py`, `stepwise/app.py` | **superseded** by design A, the replacement round (FILL-54, FILL-55) (`433299a`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` C5, done, with residue: MCP6-2, MCP6-3 and MCP6-4 (Low), tracked as MCP-36, FILL-52 and MCP-37; on local `main` since `a787dbf`). Named; the docstring carries REPL.ML's known limits; each mutant fails a test. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `433299a`, `7fae355`, `85e9757`, `af2fc15` | `tests/test_round2_fixes4_mcp_c5.py`, `tests/test_round2_fixes4_mcp_mutants.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| EVAL-22 | Low | A light host refused the whole run for one absent heap, so a default run on the Mac's container was refused; a readable listing without HOL refused a `Main` problem; the docs said "before any probe" (owner Q4; EVAL5-1, EVAL5-2, EVAL5-4) | `common/preflight.py`, `common/run_driver.py`, `analyze.py`, README | **fixed in part** (`2306642`; reviewed: `2026-11-24-review-round2-fixes4/REAUDIT.md` C4, done, with residue; the re-audit found EVAL6-1 (Medium) and EVAL6-2 (Low), recorded in PENDING.md by the owner (Q6, Q7), no row; on local `main` since `a787dbf`). Each such problem is left out, recorded and counted apart; exit 3 only when no problem is left. **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | `2306642` | `tests/test_round2_fixes4_eval_c4.py` | re-audit of the third fix round, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes3/`); `claude-work/2026-11-23-impl-round2-fixes4/` |
| EVAL-23 | Med | The MCP-comparison arbiter strips comments with its own regular expression before it looks for `sorry`, `oops` and the target theorem, and the stripper does not know string or cartouche literals, so a `(*` inside a literal can hide a later `sorry` from it (permissive mode only; residue R1 of `AUDIT_G1_G6.md`, Bug 56) | `evaluation/MCP-comparison/common/arbiter.py` (`strip_comments`) | **open** (owner, 2026-11-27: Bug 56 stays resolved and this residue gets its own row). Fix direction, by the owner's core rule "we do not rebuild what is already provided by Isabelle": the arbiter asks Isabelle (the server's `Thy_Header`-based parse of sheet 2.8, or the build's own verdict) instead of its own stripper; the evaluation track or 2.8's round **Moved to the evaluation repository** (round E, 2026-11-27): its `ISSUES.md` carries the row from here on. | — | — | `claude-work/2026-11-20-verify-findings/AUDIT_G1_G6.md` (R1) |
| MCP-22 | Med | A stdio end left the LSP's warm scratch sessions leased, and file releases ran one after another (MCP3-1) | `common/connections.py`, `lsp/scratch.py`, `lsp/pool.py`, LSP README | **fixed in part** (`3c53b05`; reviewed: `2026-11-23-review-round2-fixes2/MCP.md` E1, done, with residue; the re-audit found MCP4-2 (Medium), tracked as MCP-28, MCP4-4 (Low), tracked as MCP-29, and MCP4-6 (Low), tracked as MCP-30; on local `main` since `a787dbf`). The stdio end and SIGTERM close every scratch session with the file releases, all at once; a session busy past the grace still goes to the reaper (Q5). Third fix round: stepwise's batch items and an HTTP app's scratch pool too (MCP-28, MCP-29). | `3c53b05` | `tests/test_round2_fixes2_mcp.py` E1 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| MCP-23 | Med | The memory answer said "Nothing ran" for `state: discarded` and `kept`, and kept the dead session, so only the third call worked (MCP3-2) | `common/memory_advice.py`, `common/client.py`, `common/guard.py`, `lsp/pool.py`, `lsp/scratch.py`, `stepwise/` | **fixed in part** (`b53fe91`; reviewed: `2026-11-23-review-round2-fixes2/MCP.md` E2, done, with residue; the re-audit found MCP4-1 (Medium), tracked as MCP-27; on local `main` since `a787dbf`). The first line follows `state`; a lost or discarded session is dropped. Third fix round: a 200 that says `discarded` too (MCP-27). | `b53fe91` | `tests/test_round2_fixes2_mcp.py` E2 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| MCP-24 | Low | The scope lines sent a step's caller to admission facts about new sessions; an unused constant (MCP3-4, MCP3-5) | `common/memory_facts.py`, `connections.py`, READMEs | **superseded in part** by the memory round, SRV-105 (its `suspended` half; the `admission` facts stay) (`e21c8c0`; reviewed: `2026-11-23-review-round2-fixes2/MCP.md` E3, done; on local `main` since `a787dbf`). The tier and the session's `suspended` for a held session; `admission` for a new session or a build only. | `e21c8c0` | `tests/test_round2_fixes2_mcp.py` E3 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| MCP-25 | Low | The MCP sledgehammer tools and stepwise's prompt could offer a proof that rests on `sorry` (SORRY3-6, MCP side) | `common/proof_search.py` (new), `lsp/app.py`, `stepwise/app.py`, READMEs | **fixed in part** (`01741ac`; reviewed: `2026-11-23-review-round2-fixes2/MCP.md` A5 (MCP side), done, with residue; the re-audit found MCP4-3 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). Dropped from `suggestions`/`results`/`raw_output` (also for an older server); the advice says what `rests_on_sorry` is. | `01741ac` | `tests/test_round2_fixes2_mcp.py` A5 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| MCP-26 | Low | While a job was being stopped the LSP said it keeps running, gave an ETA and said "ended with an error" (FILL3-2, LSP side) | `lsp/fill_tools.py`, `lsp/pool.py`, LSP README | **fixed in part** (`3a93e01`; reviewed: `2026-11-23-review-round2-fixes2/MCP.md` C2 (LSP side), done; the re-audit found MCP4-5 (Low, one wording part), tracked as MCP-30; on local `main` since `a787dbf`). It reads `stopping`: the job is ending, poll until it is over. | `3a93e01` | `tests/test_round2_fixes2_mcp.py` C2 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-22 | High | The fill check read the goal before the proof closed, so an `obtain … sorry` (its facts are assumptions until the export) and an `instance … sorry` (a sort constraint) under a found proof were missed, and the proof read as proved (SORRY3-2, SORRY3-4; SORRY3-4 reproduces in Isabelle2026 for `rule`, `fact` and the classical reasoner (`thm.ML:2556-2558`), A1's `solve_constraints` catches it (corrected in the fourth fix round, SORRY5-5)) | `server/repl/src/ml/REPL.ML` (`isabelle_pool_server_fill_check`), Scala `document_utils.scala` (`sorry_hyp`, `prior`), `services/fill_checks.py` | **superseded** by design A, FILL-54 and FILL-55 (`3bc916f`; reviewed: `2026-11-23-review-round2-fixes2/SORRY.md` A1, done, with residue; on local `main` since `a787dbf`). The closed theorem is walked: the host goal as a hypothesis, `Thm.solve_constraints`, each used assumption looked up in the proof's open blocks (`sorry_hyp`); an offline harness records the walk's answers on Isabelle2026. Third fix round: SORRY3-4 does reproduce in Isabelle2026 for `rule`, `fact` and the classical reasoner (`thm.ML:2556-2558`); the round's `solve_constraints` is needed, and mutant A1a is not equivalent (TEST-8). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `3bc916f`, `c56487f` | `tests/test_fill_sorry_fix2.py` A1, `tests/test_fill_check_walk.py`, `tests/live/test_fill_sorry_check_live.py` (both modes) | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-23 | High | No check of the text the caller is given: a row credited on the job's own proofs was never re-checked in `patched_text` (owner Q1 = (a)) | `services/fill_final.py` (new), `fill_stages.reload_call`, `fill_results.py`, `fill_sorries.py`, `routes/fill.py` | **superseded** by design A, FILL-54 and FILL-55 (`a3ee00c`; reviewed: `2026-11-23-review-round2-fixes2/FILL.md` A2, incomplete; on local `main` since `a787dbf`). When the job ends (done, its split reload's error, a DELETE) `patched_text` is loaded in the job's session and the dependent proofs are checked there; a sorry found drops the row and its dependants, a second load follows; a load that fails leaves the rows unconfirmed with the reason; `pass` says 2 from that load on. Third fix round: a row waiting for it is not proved (FILL-30); its memory and time rules (FILL-31). Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `a3ee00c`, `f35995a`, `326b3eb` | `tests/test_fill_sorry_fix2.py` A2, `tests/test_round2_fixes2_final_pass.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-24 | High | A proof was credited by a lemma's name: a target proved in this job lent its credit to a lemma that still had another `sorry` in it, and what the goal already rested on was subtracted by label (SORRY3-1; owner Q2 (i), (ii)) | `REPL.ML` (a schematic host that rests on sorry: cannot tell), `fill_checks.py`, `fill_final.py` | **superseded** by design A, FILL-54 and FILL-55 (`a642043`; reviewed: `2026-11-23-review-round2-fixes2/SORRY.md` A3, incomplete; on local `main` since `a787dbf`). Credit only what `patched_text` confirms; `lemma_rests_on` names what the lemma still rests on; a check that cannot tell is not proved. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `a642043` | `tests/test_fill_sorry_fix2.py` A3 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-25 | Med | A clean proof through an unnamed `have … sorry` the job proved, a `calculation`, or a lemma whose sorries sit in `proof … qed` was refused (SORRY3-3) | `fill_checks.py` (candidates), `fill_final.py` | **superseded** by design A, FILL-54 and FILL-55 (`2d839d1`; reviewed: `2026-11-23-review-round2-fixes2/FILL.md` A4, done, with residue; on local `main` since `a787dbf`). Held as a candidate and used once the final check confirms it; a sorry from another theory still refuses it. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `2d839d1` | `tests/test_fill_sorry_fix2.py` A4 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-26 | Low | Interactive `/sledgehammer` and `/sledgehammer_at` kept a suggestion resting on sorry in the printed lists the prompts quote (SORRY3-6; owner Q3) | `success_checker.sledgehammer_fields`, `routes/automation.py`, `routes/positional.py` | **fixed in part** (`db64e4a`; reviewed: `2026-11-23-review-round2-fixes2/REAUDIT.md` A5, done, with a regression; the re-audit found SORRY4-2 (Medium), tracked as FILL-33, and SORRY4-4 (Low), recorded in PENDING.md, no row; on local `main` since `a787dbf`). A resting or unchecked proof is only in `rests_on_sorry`. Third fix round: `apply` suggestions are checked, not hidden (FILL-33). | `db64e4a` | `tests/test_fill_sorry_check.py` A5 | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| TEST-7 | Low | E4's surviving mutants (M6, M11, M14, the walk's M15, M16) and the docs' overclaim "no sorry is proved from a lemma that still contains sorry" (SORRY3-5, SORRY3-8) | `tests/`, `client/execution.py`, `mcp_servers/lsp/fill_tools.py`, READMEs, CLAUDE.md | **fixed in part** (`2675475`, `113b651`; reviewed: `2026-11-23-review-round2-fixes2/SORRY.md` A6, done, with residue; the re-audit found SORRY4-5 and SORRY4-6 (Low), tracked as TEST-8, and, on the MCP side (`MCP.md` A2/A6), MCP4-5 and MCP4-6 (Low), tracked as MCP-30; on local `main` since `a787dbf`). Each named mutant fails a test (M15, M16 through the recorded walk); the docs state what the check holds and its known limits; the LSP passes `final_check` through. | `2675475`, `113b651` | `tests/test_fill_sorry_fix2.py` A6, `tests/test_round2_fixes2_mcp_final.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-27 | Med | While a job was being stopped its status said `running` with an ETA, and a second cancel, a release or a close did not wait for the same end (FILL3-2, FILL3-4; owner Q7) | `services/fill_sorries.py` (`job.ending`, `job.ended`, `_end_fill`), `fill_results.py` | **fixed in part** (`c08f5a5`; reviewed: `2026-11-23-review-round2-fixes2/FILL.md` C2, done, with residue; the re-audit found FILL4-5 (Low), addressed in FILL-30 (`ended`), and FILL4-6 (Low), tracked as FILL-34; on local `main` since `a787dbf`). `stopping: true` with ETA 0 until the steps and helpers left; one closer per job, the others wait. | `c08f5a5` | `tests/test_fill_stopping.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-28 | Low | A fill POST during a suspension lost its load's own answer when it would start no job, and a probe's try0 proof seen as the job stopped was lost (FILL3-3, FILL3-5) | `routes/fill.py`, `fill_stages.run_target`, tests on the fake clock | **superseded by the memory round (SRV-105 (its suspension half), 2026-11-25; design (B))**: the fix (`2f5eb5d`) was reviewed (`2026-11-23-review-round2-fixes2/FILL.md` C3, done) and is on local `main` since `a787dbf`. The mark is read only where a job would start; the probe's proof counts as `late_probe`'s does. | `2f5eb5d` | `tests/test_fill_c3.py` | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| FILL-29 | Low | The final check's open edges: it does not run after a memory error's stop or on the job's own exception path (the brief's A2 named a suspension's stop: a load at the critical tier against decision 1's hold on adding calls; waits for the owner), nor after a release, a close or an idle reap (the lease ends with the job), so dependent rows are unconfirmed and not proved; a candidate whose owner never ran a check costs a second final load; a host cannot be mapped when two replacements share a submitted line (that row is unconfirmed); its cost is bounded by its own operation budget, not `max_total_s` | `services/fill_final.py` | **open** (recorded). Third fix round: the memory stop decided (owner open item 1 = (a)); `max_total_s` and the ETA fixed and a lost helper no longer stops the check (FILL-31); the rest in FILL-34 Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | — | — | re-audit of the round 2 fixes, 2026-11-23 (`claude-work/2026-11-23-review-round2-fixes/`); `claude-work/2026-11-23-impl-round2-fixes2/` |
| SRV-89 | Med | The ledger credited a closed session for a fixed window, not while its prover lived; the relief read again after a fixed 2 s pause (MEM6-1; owner Q4: the common procedure) | `services/release_ledger.py`, `prover_exit.py` (new), `memory_policy.py`, `session_manager_helpers.py` (`evict_one`) | **superseded** by SRV-93 and SRV-94, the replacement round (`0d978ba`; reviewed: `2026-11-24-review-round2-fixes5/REAUDIT.md` B1, done, with residue; on local `main` since `a787dbf`). A credit counts while the prover process exists (a zombie or a reused pid counts as gone), at most `ISABELLE_MEMORY_RELEASE_LEDGER_S`; the relief waits for the evicted prover's exit, at most `ISABELLE_MEMORY_EVICTION_SETTLE_S` (10 s). Superseded in the replacement round: the ledger is removed (SRV-93). | `0d978ba` | `tests/test_round2_fixes5_memory.py` B1 | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| SRV-90 | Low | A sweep whose previous GC pass still ran got no L1 before its relief (MEM6-3); shutdown did not stop the GC pass (MEM6-2) | `session_manager_helpers.py` (`_await_gc_pass`), `memory_gc.py` (`stop_passes`), `session_manager.py` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`56b132a`) was reviewed (`2026-11-24-review-round2-fixes5/REAUDIT.md` B2, done, with residue) and is on local `main` since `a787dbf`. Each sweep starts its own pass over the due sessions not in a GC, at most two passes; shutdown cancels and awaits them. Superseded in the replacement round: one GC at a time (SRV-96). | `56b132a` | `tests/test_round2_fixes5_memory.py` B2 | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| TEST-12 | Low | Test gaps of the ledger (MEM6-4); three wrong code comments (RV6-3) | `tests/`, `config.py`, `sledgehammer_slots.py`, `memory_monitor.py` | **superseded** by SRV-93, the replacement round (`deda023`; reviewed: `2026-11-24-review-round2-fixes5/MEM.md` B3, done, with residue; on local `main` since `a787dbf`). Value tests of the liveness ledger; R3c with a RuntimeError; the comments corrected. Superseded in the replacement round: the release ledger is removed (SRV-93). | `deda023` | `tests/test_round2_fixes5_memory.py` B3 | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| DOC-5 | Low | The memory workflow had no one document; CLAUDE.md's memory statements and the code disagreed (owner, 2026-11-24; RV6-3) | `docs/MEMORY.md` (new), CLAUDE.md | **fixed in part** (`9e3dbac`; reviewed: `2026-11-24-review-round2-fixes5/REAUDIT.md` B3, B4, done, with residue; the re-audit found MEM7-4, REC7-2 and REC7-3 (Low), tracked as DOC-6; on local `main` since `a787dbf`). `docs/MEMORY.md` is the one source; CLAUDE.md keeps a short summary that points to it, with RV6-3's corrections; a test checks its variable names and its pointer. | `9e3dbac` | `tests/test_docs_memory.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| SRV-91 | High | The reaper judged a session idle, then cancelled its job and closed it later; a release and a new acquire in between gave lease A's job record to lease B and closed B's session (FILLEND6-2; owner Q8-1 (a)) | `services/reap.py` (new), `session_manager_helpers.py` (`cleanup_once`), `session_manager.py` (`close_session`'s `still`) | **fixed in part** (`66eac54`; reviewed: `2026-11-24-review-round2-fixes5/REAUDIT.md` C1, done, with residue; the re-audit found FILLEND7-1 (Medium), tracked as SRV-98, and FILLEND7-5 (Low), tracked as FILL-57; on local `main` since `a787dbf`). Under the pool's lock, before the cancel and in the close, the reaper acts only if the session still holds the lease it judged idle, or is still unleased and idle; otherwise it skips the session this sweep. | `66eac54` | `tests/test_round2_fixes5_c1.py` (the reviewer's T10 inverted) | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| SRV-92 | Low | A gateway restart's 404 carried no `fill_job` (FILLEND6-5) | `services/reap.py` (`ended_job`), `session_manager_helpers.py` (`_recover_gateway_locked`), `memory_policy.py` | **fixed in part** (`5aeaab4`; reviewed: `2026-11-24-review-round2-fixes5/FILLEND.md` C4 FILLEND6-5, done, with residue; the re-audit found FILLEND7-4 (Low), tracked as FILL-57; on local `main` since `a787dbf`). The restart records each job as a discard does (`ended_record`, `session_lost`), bound to the session's lease; one helper for both ends. | `5aeaab4` | `tests/test_round2_fixes5_c1.py` (the reviewer's T9 inverted) | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-45 | Med | A fact an `obtain` derived from an `obtain … sorry` fact read clean (SORRY6-4) | `server/repl/src/ml/REPL.ML`, `document_utils.scala`, `fill_checks.py` | **superseded** by design A, FILL-54 (`3003a7a`; reviewed: `2026-11-24-review-round2-fixes5/SORRY.md` A2 trace, done, with residue; on local `main` since `a787dbf`). The obtain's or consider's rule is followed through the assumptions its node holds: refused when not forked, named as unknown (`may_rest_on`) when forked. Superseded by design A: the obtain chain shows at the lemma (FILL-54). | `3003a7a` | `tests/test_round2_fixes5_a2.py`; live `test_sorry_rule_round5_live.py` (both modes) | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-46 | Med | A theorem Isabelle proved in parallel lists every assumption of its block, so a sorry assumption it never used made a clean proof unproved (RV6-1; owner Q8-3 (i): accept and say unknown) | `REPL.ML`, `document_utils.scala`, `fill_checks.py`, `fill_final.py`, `success_checker.py`, routes, client, MCP | **superseded** by design A, FILL-54 and FILL-55 (`3003a7a`, `8ec647a`, `77c72a9`; reviewed: `2026-11-24-review-round2-fixes5/REAUDIT.md` A2 `may_rest_on`, wrong in part (SORRY7-1, SORRY7-2, High); on local `main` since `a787dbf`). Such a link is named (`may_rest_on` on rows, `[{method, names, reason}]` on `/sledgehammer` and `/sledgehammer_at`), never refused; a direct use and an oracle are still refused; the final check re-reads it; the MCP keeps the proof offered and names the fact as unknown. Known limits (6) and (10) of REPL.ML's list. Superseded by design A: `may_rest_on` is removed (FILL-54, FILL-55). | `3003a7a`, `8ec647a`, `77c72a9` | `tests/test_round2_fixes5_a2.py`, `…_join.py`, `…_join_mcp.py`, `…_mcp_a2.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-47 | High | A goal or block that holds a proof that failed hides a sorry at that level: Isabelle2026 reads a derivation only as a whole, so the per-node guard of FILL-35 does not hold (SORRY6-1, SORRY6-2) | `REPL.ML` | **open by decision** (owner, 2026-11-24, Q1 (b): as Isabelle shows it). Known limit (1) of REPL.ML's one list; the statements corrected; the sorry is seen once the proof is fixed. Under design A a failed proof reads "could not be read" on a row and `cannot_be_read` on its lemma (FILL-54). | `938f5ef` | `tests/test_round2_fixes5_a1.py` (the harness's forked cases) | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-48 | High | A cut final load confirmed a candidate on a text it changed (a reverted split) (FILL6-1; owner Q3 (a)) | `services/fill_final.py` | **superseded** by design A, FILL-54 and FILL-55 (`e0187a6`; reviewed: `2026-11-24-review-round2-fixes5/REAUDIT.md` A3, done; on local `main` since `a787dbf`). A load that `max_total_s` cut confirms the rows it checked only when it put no proof back to `sorry`; otherwise every row resting on the job's own proofs is not proved. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `e0187a6` | `tests/test_round2_fixes5_a3.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-49 | Low | `per_subgoal` masked too much (FILL6-2); a poisoned job's own discard left the job open (FILL6-3); a reclosed split named the wrong untried cause (FILL6-4); test gaps A1-m4, A2-m3, A2-m5, A5-m3, A6-m1 and a citation | `fill_rows.py`, `fill_sorries.py`, `fill_splits.py`, `fill_results.py` (`row_body`), tests | **fixed in part** (`15323bf`, `189bc01`, `5131db4`, `92c6d62`; reviewed: `2026-11-24-review-round2-fixes5/FILL.md` A4, done (FILL6-4 done, with residue); the re-audit found FILL7-2 (Low), tracked as FILL-57; on local `main` since `a787dbf`). Each fixed; mutants killed. | `15323bf`, `189bc01`, `5131db4`, `92c6d62` | `tests/test_round2_fixes5_a4.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-50 | Low | An end with nothing to check read `not_run` (RV6-2) | `fill_final.py`, `fill_rows.py` (`check_needed`) | **fixed in part** (`53b5d40`; reviewed: `2026-11-24-review-round2-fixes5/FILL.md` A4 RV6-2, done, with residue; the re-audit found FILL7-3 (Low), tracked as FILL-57; on local `main` since `a787dbf`). Every end with nothing to check reads `final_check: not_needed`, cause null, except after a memory error. | `53b5d40` | `tests/test_round2_fixes5_a4.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-51 | Med | After a DELETE the job's own prover dying of memory read as another end, and a DELETE whose session was discarded during it answered as if nothing happened (FILLEND6-1; owner Q5) | `fill_memory.py`, `fill_final.py`, `routes/fill.py`, client docstring, LSP | **fixed in part** (`34b0a43`, `2d477a1`; reviewed: `2026-11-24-review-round2-fixes5/REAUDIT.md` C2, done, with residue; the re-audit found FILLEND7-2 (Low), tracked as FILL-56, FILLEND7-3 (Low), tracked as FILL-57, and MCP7-3 (Low), tracked as MCP-38; on local `main` since `a787dbf`). The job's own memory error sets `final_check.cause: memory_error` whatever `stopped_by` says; such a DELETE answers 404 `session_gone` with the job's record for its lease; the LSP advises no new job. | `34b0a43`, `2d477a1` | `tests/test_round2_fixes5_c2.py`, `…_mcp_c2.py`, `…_join_mcp.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-52 | Low | The LSP inferred a refused row and read two row phrases; "not tried" lists named tried rows (MCP6-1, MCP6-3; owner Q8-4: per-row fields now) | `fill_rows.py`, `fill_final.py`, `fill_cuts.py` (new), `mcp_servers/lsp/fill_advice.py` | **superseded in part** by design A, FILL-55 (`7f7f493`, `698f3b3`, `d90b3e3`; reviewed: `2026-11-24-review-round2-fixes5/REAUDIT.md` C3, done, with residue; `final_check_refused` is gone, `tried` and `cut_by` stay; on local `main` since `a787dbf`). Every row and leaf carries `tried`, `cut_by` and `final_check_refused`; `final_check.loads` is real on the exception path; a refused candidate's `rests_on` names what the check found; the LSP reads only the fields. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `7f7f493`, `698f3b3`, `d90b3e3` | `tests/test_round2_fixes5_c3.py`, `…_mcp_c3.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-53 | Low | A strict reload read its strict check before its memory error (FILLEND6-3); a store-out during the final check's re-checks was no memory error (FILLEND6-4); the NET3-7 wording overclaimed and the POST's `since` had no test (FILLEND6-6) | `fill_stages.py`, `fill_final.py`, `fill_memory.py` | **fixed in part** (`e55d774`; reviewed: `2026-11-24-review-round2-fixes5/FILLEND.md` C4 FILLEND6-3, 6-4, 6-6, done (6-6: docs in part); the re-audit found FILLEND7-3 and FILLEND7-5 (Low), tracked as FILL-57, and REC7-4 (Low), fixed in the replacement round, no row; on local `main` since `a787dbf`). Each fixed; `fill_memory`'s docstring states its limits; NET3-7 outside the fill job stays in PENDING. | `e55d774` | `tests/test_round2_fixes5_c4.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| MCP-36 | Low | The `assumptions` advice named only `obtain`/`consider` (MCP6-2) | `mcp_servers/common/proof_search.py` (`RULE_KINDS`), docstrings, README | **superseded** by design A, FILL-54 and FILL-55 (`eaf8c1d`; reviewed: `2026-11-24-review-round2-fixes5/MCP.md` MCP6-2, done; on local `main` since `a787dbf`). The advice and both sledgehammer docstrings name every rule from one constant. Superseded by design A in the replacement round: the mechanism is removed (FILL-54, FILL-55). | `eaf8c1d` | `tests/test_round2_fixes5_mcp_c4.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| MCP-37 | Low | Docs and tests: `session_of`'s docstring, README rows, "discarded" for a reaped session, the C1-n9 gap; four copies of the known-limits list (MCP6-4, EVAL6-4) | `mcp_servers/`, `lsp/fill_tools.py`, CLAUDE.md, `client/execution.py`, this file | **fixed in part** (`c7368f6`, EVAL6-4's commit; reviewed: `2026-11-24-review-round2-fixes5/MCP.md` MCP6-4, done, with residue; the re-audit found MCP7-4 (Low), tracked as MCP-38, and REC7-1 (Low), tracked as MCP-39; on local `main` since `a787dbf`). Corrected; REPL.ML holds the one list, CLAUDE.md, FILL-38 and the client point to it, the LSP docstring copies it in short, numbered as there, under a test. Replacement round: the LSP's copy is now generated (MCP-39). | `c7368f6`; EVAL6-4 in the commit "docs(round2 fixes5 C4, EVAL6-4 …)" | `tests/test_round2_fixes5_mcp_c4.py`, `tests/test_round2_fixes4_mcp_c5.py` | re-audit of the fourth fix round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes4/`); `claude-work/2026-11-24-impl-round2-fixes5/` |
| FILL-54 | High | The sorry check rebuilt from hypotheses a record Isabelle does not keep; every re-audit found a new High, the last two (SORRY7-1, SORRY7-2) where the record changes with parallel proofs (owner, 2026-11-24: "Adapte A"; the owner's first priority for the check: "stick to the behaviour match the Isabelle", moved here from `IPS_Sorry_Check.ML` on 2026-11-27) | `REPL.ML`, Scala, `success_checker.py`, routes, `fill_*.py`, client, MCP | **fixed in part** (`4d9e889` and the others named; reviewed: `2026-11-24-review-round2-fixes6/REAUDIT.md` A0-A4, done, with residue (A3, A4 incomplete); the re-audit found LEMMA8-1 and LEMMA8-2 (High) and ROW8-1, ROW8-2, LEMMA8-3, LEMMA8-4, LEMMA8-6 (Medium), tracked as FILL-58 to FILL-63; on local `main` since `a787dbf`). Design A: per row, Isabelle's oracles of the found proof's own closed theorem (no hypothesis read); per lemma, Isabelle's record after the final load plus the `sorry` lines left. The same answer in the three harness modes. SORRY3-2, decision 4, the obtain chain, `may_rest_on` and the waiting state move from the row to the lemma. Seventh round: FILL-58 to FILL-63. | `4d9e889`, `a152a6d`, `b480d84`, `c39901a`, `1bbbdc9`, `945d834`, `5b8789f`, `119c92e` | `tests/test_sorry_check_record.py` (the new record), `tests/test_round2_fixes6_a2.py`, `…_a3.py`, live `test_fill_lemmas_live.py` (both modes) | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| FILL-55 | Med | The old detection outlived its design (the removal gate; owner: "all the code for old unused detections are all removed") | everywhere | **fixed in part** (`4f07c3a` and the others named; reviewed: `2026-11-24-review-round2-fixes6/REAUDIT.md` A6, B7 removal, done (`RMV.md`: done, with residue, only Lows); the re-audit found RMV8-1, RMV8-2 (Low), tracked as FILL-60, and RMV8-3 to RMV8-7 (Low), tracked as TEST-13; on local `main` since `a787dbf`). Removed: the climb, case premises, obtain levels, the parallel recogniser, `may_rest_on`, `prior`, `ips_assm`, the waiting state, `depends_on`, candidates, the final re-read, `final_check_refused`, `keep`, the old record; REPL.ML 1477 → 821 lines. A grep list in the round's NOTES. | `4f07c3a`, `4b44e83`, `039fd92` | `test_the_old_detection_is_gone` (`tests/test_sorry_check_record.py`), `tests/test_round2_fixes6_a3.py` | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| FILL-56 | Low | A release or close by the same lease could make a DELETE lose the job's body (FILLEND7-2, a regression) | `routes/fill.py`, `fill_rows.py` | **fixed in part** (`e29f1b6` and the others named; reviewed: `2026-11-24-review-round2-fixes6/END.md` C2, done, with residue; the re-audit found END8-2 (Low, older than the round), tracked as TEST-13; on local `main` since `a787dbf`). Fixed. | `e29f1b6` | `tests/test_round2_fixes6_c2.py` | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| FILL-57 | Low | The fifth re-audit's FILL and FILLEND Lows where their code survived design A (FILL7-2, FILL7-4, FILL7-5, FILLEND7-3, FILLEND7-4, FILLEND7-5); FILL7-1, FILL7-3, FILL7-6 went with their code | `fill_*.py`, `reap.py` | **fixed in part** (`860ab36` and the others named; reviewed: `2026-11-24-review-round2-fixes6/END.md` C3, done, with residue; the re-audit found END8-4 and END8-5 (Low), tracked as TEST-13; on local `main` since `a787dbf`). Fixed or dropped as named in the round's NOTES. | `860ab36`, `d01200a` | `tests/test_round2_fixes6_c3.py`, `tests/test_round2_fixes6_c1.py` | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| SRV-93 | Med | The release ledger answered a lag that no longer existed (a close returns after its prover's exit since 2026-11-15); its five rules each inferred "freed" from the total reading (MEM7-1; owner: "remove it") | `release_ledger.py`, `memory_policy.py` (removed parts) | **fixed** (`48df4c5` and the others named; reviewed: `2026-11-24-review-round2-fixes6/MEM.md` B1, done; on local `main` since `a787dbf`). Removed; admission decides on the fresh reading. A create during an in-flight close may be refused (`retry: unknown`). | `48df4c5` | `tests/test_round2_fixes6_memory.py` (1) | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| SRV-94 | Low | The relief waited for an exit the close had already waited for, and past its bound closed a second session (MEM7-3) | `session_manager_helpers.py`, `prover_exit.py` (removed), `threaded_backend.py` | **fixed in part** (`f8c6477` and the others named; reviewed: `2026-11-24-review-round2-fixes6/MEM.md` B2, done, with residue; the re-audit found MEM8-4 (Low, tests), tracked as TEST-13; on local `main` since `a787dbf`). The relief waits for the close; a close that fails to stop its prover stops the relief (`relief_stopped`). | `f8c6477` | `tests/test_round2_fixes6_memory.py` (MEM7-3 inverted) | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| SRV-95 | Med | The admission facts and a real create computed the same decision in two code paths, differently in 11 places (D1-D11; MEM5-5) | `memory_plan.py` (new), `memory_policy.py`, `session_manager.py`, routes | **superseded by the memory round (SRV-107, 2026-11-25; design (B))**: the replacement (`fcc1a17` and the others named) was reviewed (`2026-11-24-review-round2-fixes6/REAUDIT.md` B3, done, with residue) and is on local `main` since `a787dbf`. One plan function: the pool before any prover starts, the host floor, the budget; the facts per field and any field asked for. Seventh round: an idle session with no RSS reading is unknown, and the relief at critical closes one at a time while critical (SRV-99). | `fcc1a17` | `tests/test_round2_fixes6_memory.py` (2)-(4) | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| SRV-96 | Low | "At most two GCs" counted operations, not provers' GCs: four ran at once (MEM7-2) | `memory_gc.py`, `session_manager_helpers.py` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the replacement (`85ee8b5` and the others named) was reviewed (`2026-11-24-review-round2-fixes6/REAUDIT.md` B4, done, with residue) and is on local `main` since `a787dbf`. One GC at a time, each ended by its prover's GC (a fresh post-GC probe); the RSS refreshed after it. Seventh round: a GC whose end was not seen ends the pass, and never stops L1 (SRV-100). | `85ee8b5` | `tests/test_round2_fixes6_memory.py` (5) and the settle tests | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| SRV-97 | Med | The gateway JVM kept about 3 GB of free heap committed for minutes after sessions closed, and its GC was not logged | `jvm_memory.scala` (new), `repl_backend_gateway.py`, `memory_gc.py` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the replacement (`38871be` and the others named) was reviewed (`2026-11-24-review-round2-fixes6/REAUDIT.md` B5, done, with residue) and is on local `main` since `a787dbf`. The JVM step in L1 (owner M5 = (b)): a short uncommit delay and the gateway's own GC log at launch; a full GC at warning or critical; the facts show the JVM's share. | `38871be` | `tests/test_round2_fixes6_memory.py` (6); live `test_jvm_step_live.py` | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| SRV-98 | Med | The reaper closed a session its judged lease used after the judgment (FILLEND7-1) | `reap.py`, `session_manager_helpers.py` | **fixed in part** (`d84f24c` and the others named; reviewed: `2026-11-24-review-round2-fixes6/END.md` C1, done, with residue; the re-audit found END8-1, END8-3 and END8-5 (Low), tracked as TEST-13 and SRV-101 (END8-3); on local `main` since `a787dbf`). The re-check also requires the activity time of the judgment (owner: the recommendation). Seventh round: every call under a lease is a use (SRV-101). | `d84f24c` | `tests/test_round2_fixes6_c1.py` (U1, U2 inverted) | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| MCP-38 | Low | The MCP read fields design A removed (MCP7-1, MCP7-2 went with them; MCP7-3..5) | `mcp_servers/` | **fixed in part** (`78a8f14` and the others named; reviewed: `2026-11-24-review-round2-fixes6/MCPREC.md` A5 and C3 MCP side, done, with residue; the re-audit found MCPREC8-1 (Medium), tracked as FILL-60, and MCPREC8-3 to MCPREC8-5, MCPREC8-7, MCPREC8-10 (Low), tracked as TEST-13; on local `main` since `a787dbf`). It reads the new row and lemma fields only; lemma advice added; MCP7-3..5 fixed. | `78a8f14`, `5ec03f2` | `tests/test_round2_fixes6_mcp_a5.py`, `…_mcp_c3.py`, `…_join_mcp.py` | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| MCP-39 | Low | The known-limits list was a hand-kept copy (REC7-1) | `client/fill_limits.py` (new), `lsp/fill_tools.py` | **fixed in part** (`5a8a907` and the others named; reviewed: `2026-11-24-review-round2-fixes6/MCPREC.md` A7, done, with residue; the re-audit found MCPREC8-2 (Low), tracked as TEST-13, and MCPREC8-6 (High), tracked as FILL-58; on local `main` since `a787dbf`). One list; the LSP's tool description is generated from it; no other copy. | `5a8a907` | `tests/test_round2_fixes6_fill_limits.py` | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| DOC-6 | Low | Memory designs were stated in several places, some wrong (RV6-3, MEM7-4, REC7-2, REC7-3, REC7-5; owner: one memory document for the website) | `docs/MEMORY.md`, CLAUDE.md, AGENTS.md | **fixed in part** (`62ee1f5` and the others named; reviewed: `2026-11-24-review-round2-fixes6/MEM.md` B6, B7, done, with residue; the re-audit found MEM8-5 (Low), no row (the seventh round's `92bcef8` fixed it in part), and MEM8-6 (Low), tracked as TEST-13; on local `main` since `a787dbf`). `docs/MEMORY.md` states every design with its rule and reason; CLAUDE.md and AGENTS.md point to it; the docs test checks defaults and removed names. | `62ee1f5`, `ea38169` | `tests/test_docs_memory.py` | the replacement round, 2026-11-24 (`claude-work/2026-11-24-review-round2-fixes5/`, `claude-work/2026-11-24-plan-sorry-check-rethink/`, `claude-work/2026-11-24-plan-memory-rethink/`); `claude-work/2026-11-24-impl-round2-fixes6/` |
| FILL-58 | High | An unused `have … \<proof>` left its lemma `proved`: the text's sorry check read the word `sorry` only (LEMMA8-2, MCPREC8-6) | `fill_lemmas.py` | **fixed in part** (`57a22b7`; reviewed: `2026-11-25-review-round2-fixes7/FILL.md` item 1, done, with residue; the re-audit found FILL9-4 (Medium, older than the round), recorded in PENDING.md, no row; on local `main` since `a787dbf`). A sorry left in a lemma's text is any of Isabelle's skip-proof commands (`sorry`, `\<proof>`; the list IPS_Strict.ML keeps). | `57a22b7` | `tests/test_round2_fixes7.py` item 1 | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| FILL-59 | High | The split pass reloaded the text with pass 1's proofs in, so a leaf could rest on a proof the final load then dropped (LEMMA8-1) | `fill_sorries.py`, `fill_splits.py`, `fill_stages.py`, `lsp/fill_advice.py` | **fixed in part** (`1a87c84`; reviewed: `2026-11-25-review-round2-fixes7/FILL.md` item 2, done, with residue; the re-audit found FILL9-3 (Medium) and CLOSE-5 (Medium), tracked as MCP-40; on local `main` since `a787dbf`). Owner D2: the split pass checks leaves against the submitted text with only the split skeletons in; the LSP says "this job proved X; call again to use it". | `1a87c84`, `b1936d9` | `tests/test_round2_fixes7.py` item 2, `…_mcp.py` | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| FILL-60 | Med | `cannot_be_read` gave one answer to five causes: a named lemma whose proof failed read "an unnamed lemma" with no name, and the LSP told an unnamed lemma's agent to fix a failed proof (LEMMA8-3, LEMMA8-5 = MCPREC8-1); a text-matching stand-in placed facts (RMV8-1); Scala wrote unread fields (RMV8-2) | `IPS_Strict.ML`, `REPL.ML` (`goal_names`), `document_utils.scala`, `fill_lemmas.py`, `fill_patch.py`, `lsp/fill_advice.py` | **fixed in part** (`2c8e30c`; reviewed: `2026-11-25-review-round2-fixes7/FILL.md` item 3, done, with residue; the re-audit found FILL9-5 (Medium, an owner question), recorded in PENDING.md, no row, and FILL9-6, FILL9-8, FILL9-9 (Low), not tracked; on local `main` since `a787dbf`). Owner D4: a `cause` (`failed_proof`, `unnamed`, `read_failed`); the name Isabelle's statement grammar reads; a fact placed only by the command that bound it; statements by `Keyword.THY_GOAL_STMT`; the LSP words each cause. | `2c8e30c` | `tests/test_round2_fixes7.py` item 3, harness record | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| FILL-61 | Med | A row or lemma resting on `eval` or `normalization` was refused, though Isabelle accepts it (ROW8-2, LEMMA8-4) | `fill_checks.py`, `fill_lemmas.py`, `fill_results.py`, client | **fixed in part** (`4cf7a52`; reviewed: `2026-11-25-review-round2-fixes7/FILL.md` item 4, done, with residue, and `ENDMCP.md` D3 in the LSP, wrong; the re-audit found ENDMCP9-1 (Medium), tracked as MCP-40, and FILL9-7, FILL9-9 (Low), not tracked; on local `main` since `a787dbf`). Owner D3: proved, the oracle named in `oracles`. | `4cf7a52` | `tests/test_round2_fixes7.py` item 4 | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| FILL-62 | Med | A late result set `lemmas: null` with no cause, also when it was no proof (LEMMA8-6) | `fill_final.py`, `fill_ends.py`, client | **fixed in part** (`2ddd039`; reviewed: `2026-11-25-review-round2-fixes7/FILL.md` item 5, incomplete; the re-audit found FILL9-1 and FILL9-2 (Medium), tracked as FILL-64; on local `main` since `a787dbf`). Only a late proof changes the lemmas: `cause: late_proof`, the reason names its line. | `2ddd039` | `tests/test_round2_fixes7.py` item 5 | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| FILL-63 | Med | Sledgehammer's `using <facts> prefer i apply m` line was never offered for subgoal ≥ 2 (ROW8-1, a regression of design A) | `REPL.ML` (`own_theorems`) | **fixed** (`2c8e30c`; reviewed: `2026-11-25-review-round2-fixes7/FILL.md` item 6, done; on local `main` since `a787dbf`). The leading `using` and `prefer` run at the host. | `2c8e30c` | harness record (three modes) | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| SRV-99 | High | At critical the sweep's relief closed nothing when one round could not end the pressure, and an idle session with no RSS reading counted 0 MB, so a create it would admit was refused (MEM8-1, MEM8-2) | `memory_plan.py`, `session_manager_helpers.py`, `memory_policy.py`, `common/memory_facts.py`, `docs/MEMORY.md` | **superseded by the memory round (SRV-107 (its unknown-size half; the relief's rule stays), 2026-11-25; design (B))**: the fix (`d069aa4`) was reviewed (`2026-11-25-review-round2-fixes7/MEM.md` item 7, done, with residue) and is on local `main` since `a787dbf`. Owner D1: at critical the relief closes idle unleased sessions one at a time, a reading after each, while critical (never against the host floor); an unsized session is unknown: a create may close it and decides on its reading after; the facts say `unknown`. | `d069aa4` | `tests/test_round2_fixes7_mem.py` | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| SRV-100 | Med | An unsettled GC held every later pass (no L1 for any session while one probe could not answer), its re-settle answered a release with 409 and could run a new lease's reset, and two provers could collect within a pass (MEM8-3) | `memory_gc.py`, `session_memory.py`, `docs/MEMORY.md` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: the fix (`e69a818`) was reviewed (`2026-11-25-review-round2-fixes7/MEM.md` item 8, done, with residue: MEM9-1, see SRV-102) and is on local `main` since `a787dbf`. A GC whose end was not seen ends its pass; the next pass waits for it once, as the GC's own operation, then goes on; a fresh heap sample clears the mark. | `e69a818` | `tests/test_round2_fixes7_gc.py` | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| SRV-101 | Low | The reaper's "use" left out reads, rollback and a DELETE (END8-3) | `api/v1/deps.py` | **fixed in part** (`32bdfd6`; reviewed: `2026-11-25-review-round2-fixes7/ENDMCP.md` item 9, done, with residue; the re-audit found ENDMCP9-4 (Low, an owner question in PENDING.md), ENDMCP9-5 and ENDMCP9-6 (Low), no row; on local `main` since `a787dbf`). Owner D5: every call under a lease moves the activity time. | `32bdfd6` | `tests/test_round2_fixes7_mem.py` item 9 | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| TEST-13 | Low | The replacement round's Lows: row reasons, records, dead test code, wording, mutants that lived (ROW8-4, ROW8-5, END8-4, END8-5, MEM8-4, MEM8-6, RMV8-3..7, LEMMA8-7..9, MCPREC8-2..5, MCPREC8-7, MCPREC8-10) | `fill_checks.py`, `routes/sessions.py`, `routes/fill.py`, MCP texts, tests, docs | **fixed in part** (`04a7a0b`; reviewed: `2026-11-25-review-round2-fixes7/FILL.md`, `MEM.md`, `ENDMCP.md`, `RMVREC.md` item 10, done or done with residue; the re-audit found ENDMCP9-7 to ENDMCP9-10 and RMVREC9-6 to RMVREC9-8 (Low; RMVREC9-6: not all of the rest is in PENDING), not tracked; on local `main` since `a787dbf`). Fixed as the round's NOTES name them; each new test killed its mutant. The rest is in PENDING with its reason (END8-1, END8-2, ROW8-6, LEMMA8-10, the JVM step's order, lemmas with no kept row). | `04a7a0b`, `3825092` | `tests/test_round2_fixes7*.py` | the seventh round, 2026-11-24/25 (`claude-work/2026-11-24-review-round2-fixes6/`; `claude-work/2026-11-24-impl-round2-fixes7/`) |
| FILL-64 | Med | A late proof during the final load's lock wait left `lemmas: null` with no cause (FILL9-1), and one after a final check that did not run replaced that check's cause with `late_proof` (FILL9-2, a regression of FILL-62) | `fill_final.py` (`after_end`, `_mark_late`, `_late_lines`) | **fixed in part** (`a6e7a81`, `ed6a0d8`; reviewed: `2026-11-25-review-round2-fixes7/CLOSE.md` FILL9-1, FILL9-2, done, with residue, and `RULE.md` CLOSE-1, CLOSE-2, done; the re-audit found CLOSE-4 and RULE-2 (Low), not tracked; on local `main` since `a787dbf`). A proof that lands while the load runs gives `cause: late_proof` with its line; when no load ran, the check's own cause stays; when none was needed, `late_proof` says no load checked it. Owner, 2026-11-25 ("a", after CLOSE-1 and CLOSE-2): one rule: a late proof always clears the lemma verdicts and the document flag, and is the cause only when the check had none. | (this commit) | `tests/test_round2_fixes7_close.py` | the seventh round's closing pass, 2026-11-25 (`claude-work/2026-11-25-review-round2-fixes7/`; owner: "a") |
| FILL-65 | Med | When two fill workers (`parallel` > 1) fail in the same event-loop turn, the job's `error` names one of the two errors, chosen by the order of a set (measured: either one, depending on the Python version and run), and the other error is neither answered nor logged: `run_pass` collects the stopped workers with `gather(return_exceptions=True)` and raises only one (`claude-work/2026-11-27-study-taskgroup/case4_repeat.txt`). By reading, a step whose session became unknown (`SessionPoisoned`) never reaches this point: the memory hooks discard that step's own session and stop the job (`run_with_memory_hooks`, `_run_step`'s override), so no discard is lost; what is lost is the second failure's cause | `fill/fill_stages.py` (`run_pass`) | **open** (owner, 2026-11-27: recorded, not fixed now; the fill job is another agent's work in development). Fix direction: log every stopped worker's error and choose the reported one by time, not set order | — | — | the TaskGroup study, `claude-work/2026-11-27-study-taskgroup/` (case 4) |
| MCP-40 | Med | The LSP said "no oracle" for a lemma proved on `eval` (ENDMCP9-1), and D2's advice matched `rests_on` to a statement's joined name, so a row resting on one name of a proved statement was told to prove it first; a local `have` or a locale name was told so too (RMVREC9-1, FILL9-3) | `mcp_servers/lsp/fill_advice.py`, `fill_tools.py` | **fixed in part** (`a6e7a81`, `ed6a0d8`; reviewed: `2026-11-25-review-round2-fixes7/CLOSE.md` ENDMCP9-1, RMVREC9-1, done, FILL9-3, done, with residue, and `RULE.md` CLOSE-5, done, with residue; the re-audit found RULE-3 and CLOSE-6 (Low), not tracked; on local `main` since `a787dbf`). The proved line names another oracle; D2's advice matches each name; a name no lemma verdict carries gets what the row shows and both ways on. A split leaf gets the same line (CLOSE-5). | (this commit) | `tests/test_round2_fixes7_close.py` | the seventh round's closing pass, 2026-11-25 (`claude-work/2026-11-25-review-round2-fixes7/`; owner: "a") |
| SRV-102 | Med | A kept-run session whose holder kept calling got a new idle GC every pass at warning/critical; its end was never seen, so it ended every pass and the sessions after it got no GC, and its holder's reads met 409 (MEM9-1, a regression of SRV-100) | `services/memory_gc.py` (`candidates`), `docs/MEMORY.md` | **superseded by the memory round (SRV-104, 2026-11-25; design (B))**: **open: the fix awaits review**. A session whose document still runs (`background_since`) gets no GC until its run ends. | (this commit) | `tests/test_round2_fixes7_gc.py` (MEM9-1) | the seventh round's re-audit, decision 2, 2026-11-25 (`claude-work/2026-11-25-review-round2-fixes7/`; owner: "a") |
| SRV-103 | Low | A create whose plan held idle sessions of unknown size closed every planned session before its one reading: four closed where one made room (MEM's Q1, scratch S2) | `services/memory_plan.py` (`admit_create`), `docs/MEMORY.md` | **superseded by the memory round (SRV-107, 2026-11-25; design (B))**: **open: the fix awaits review**. Such a create closes the planned sessions one at a time, in the plan's order, with a reading and a decision after each, and stops when admitted, as the relief does. | (this commit) | `tests/test_round2_fixes7_mem.py` (decision 3) | the seventh round's re-audit, decision 3, 2026-11-25 (`claude-work/2026-11-25-review-round2-fixes7/`; owner: "b") |
| SRV-104 | Med | The GC lever (the idle GC pass L1 and the JVM step) had 15 findings in seven audits, six of them regressions, and no record of acting at warning or critical | `memory/` (was `services/memory_gc.py`), Scala `memory/jvm_memory.scala`, `routes/sessions.py` | **fixed in part** (`9a1ac55`; reviewed: `2026-11-25-review-memory-round/REMOVED.md` item (2), residue; the re-audit found REMOVED11-2 (Medium), tracked as TEST-15; on local `main` since `11ad37b`). Owner, sub-decision ② "accept a, remove it": the server asks no prover and no JVM to collect; the launch-time uncommit delay stays. | `9a1ac55` | `tests/test_memory_round_no_gc.py` | the memory round, 2026-11-25 (`claude-work/2026-11-25-impl-memory-round/`) |
| SRV-105 | Med | A memory error at critical suspended every session, stopped every fill job and reset every kept run | `memory/memory_error.py` (was `services/memory_suspension.py`), `smallstep/session_ops.py`, `api/v1/deps.py`, `fill/`, the MCP's memory advice, the T6 gate | **fixed in part** (`f7c1af2`, `502daf7`; reviewed: `2026-11-25-review-memory-round/CORE.md` items 13-14, ok; the re-audit found CALLERS11-5 (Medium), tracked as SRV-113 and SRV-115, and left the message classifier to the owner, replaced by SRV-116; on local `main` since `11ad37b`). Owner, sub-decision ① "a": a memory error answers its own call only (503 `memory_pressure`, its facts, `retry: unknown`); `final_check.cause: memory_critical` is gone with the final load's critical gate, and `cancel_job`'s `why` with the job stop that passed it. | `f7c1af2`, `502daf7` | `tests/test_memory_round_error.py` | the memory round, 2026-11-25 |
| SRV-106 | Low | The memory modules sat in the flat `services/` (restructure step 9) | `server/app/memory/`, `fill/fill_queries.py`, `services/session_class.py`, `pyproject.toml` (the layers) | **fixed in part** (`cd3946d`; reviewed: `2026-11-25-review-memory-round/REMOVED.md` item (5), ok; the re-audit found REMOVED11-9 (Low), recorded in `2026-11-26-impl-memory-round-fixes/PENDING.md` 11, no row; on local `main` since `11ad37b`). `memory_suspension.py` renamed `memory_error.py`; `session_memory.py` split by function; the suspension's two `ignore_imports` crossings gone; `docs/MOVED_PATHS.md`. | `cd3946d` | `tests/test_import_layers.py` | the memory round, 2026-11-25 |
| SRV-107 | Med | Admission added per-field size estimates and reserved work to the reading (2.3–3.2 times the measured cost, so it refused early), and a plan of counted closes with an `unknown` path corrected it | `memory/memory_plan.py`, `memory/memory_policy.py`, `memory/memory_monitor.py`, `core/config.py`, the MCP's admission wording | **fixed in part** (`05ae790`; reviewed: `2026-11-25-review-memory-round/CORE.md` items 1-9, ok with residue; the re-audit found CORE11-2 (Medium), tracked as SRV-112, CORE11-5 (Low), tracked as TEST-15, CALLERS11-3 (Medium), tracked as DOC-7, and CORE11-12 (Medium), deferred to the restructure's step 10, no row; on local `main` since `11ad37b`). Owner, sub-decision ③ "a": a create or a build is admitted on a fresh reading alone; creates one at a time; the pool by count; one relief procedure for a refused create and for the sweep at critical; the facts' rows `{admit, reason}`. | `05ae790` | `tests/test_memory_round_admission.py` | the memory round, 2026-11-25 |
| SRV-108 | Low | The Sledgehammer slots shrank with the tier (1 at warning, 0 at critical or external pressure), and a second critical refusal ran before them | `automation/sledgehammer_slots.py`, `api/v1/deps.py`, `memory/memory_policy.py` | **fixed in part** (`4473e74`; reviewed: `2026-11-25-review-memory-round/CORE.md` items 10-12, item 11 wrong; the re-audit found CORE11-3 (High) and CORE11-7 (Low), tracked as SRV-111, and REMOVED11-1 = CALLERS11-2 and CALLERS11-1 (Medium), tracked as DOC-7; on local `main` since `11ad37b`). A fixed slot count; no new solver while a fresh reading says critical, in the slots only. | `4473e74` | `tests/test_memory_round_slots.py` | the memory round, 2026-11-25 |
| SRV-109 | Med | A session's heap came from an overlay probe that needed a begun theory and a free prover worker, so a session without a theory had no size | Scala `memory/heap_watch.scala`, `REPL.ML`, `memory/session_memory.py`, `gateway/repl_backend_gateway.py`, `gateway/backend_waits.py` | **fixed in part** (`c1db787`, `4f99b12`; reviewed: `2026-11-25-review-memory-round/CORE.md` items 15-20, ok; the re-audit found CORE11-1 (High), tracked as SRV-110, REMOVED11-3 (Medium), tracked as TEST-15, and CORE11-4 (Low), recorded in `2026-11-26-impl-memory-round-fixes/PENDING.md` 10, no row; on local `main` since `11ad37b`). Owner, sub-decision ④ "a": the fork's `Heap_Watch` on `Session.runtime_statistics`; the pid asked once at the prover's start (an IPS protocol command); RSS read at the create. The harness record re-recorded (answers unchanged). | `c1db787`, `4f99b12` | `tests/test_memory_round_heap.py` | the memory round, 2026-11-25 |
| TEST-14 | Low | No live check of the memory design on a real cgroup and an Isabelle2026 prover (the brief's pressure test, sub-decision ⑤) | `tests/live/test_memory_pressure_live.py` (opt-in, `ISABELLE_LIVE_PRESSURE=1`) | **fixed in part** (`5aa27a1`; reviewed: `2026-11-25-review-memory-round/CALLERS.md` item 7, residue (its re-run: 7 passed); the re-audit found CALLERS11-6 (Medium), tracked as TEST-16, and CALLERS11-7 (Low), recorded in `2026-11-26-impl-memory-round-fixes/PENDING.md` 11, no row; on local `main` since `11ad37b`). At a 5 GB limit (threshold 70 %, the gateway JVM's heap capped at 1 GB for the test): a create refused on the reading starts no prover (P1); of two creates at once near the threshold the second waits for the first and is refused (P2); the sweep closes the largest idle unleased session at critical and stops once admitted, the leased one kept (P3); a memory error at critical answers its own call only (P4); the kernel ranking 500/800 with the JVM and the server unwritten (P5); a held idle session keeps its heap with no GC request (P6, recorded: 276 → 496 MB, flat for 180 s). 7 passed, no kernel kill; the container restored. Runs 1–3 found that at 85 % of 4.5–5 GB a session's start outgrows the room above the threshold and the launcher's 4 GB JVM heap fills the container (`docs/MEMORY.md` §4, §13). | (this commit) | the test itself | the memory round, 2026-11-25 (`claude-work/2026-11-25-impl-memory-round/`, `run4_*`) |
| SRV-110 | High | A create cancelled after its prover started (the reads of its pid, heap and RSS before the registration) left the prover running outside the pool until the server stopped, its tag counted as a creation in flight (CORE11-1; trigger: a fill job with `parallel > 1` cancelled while it creates a helper) | `services/session_manager.py` (`_admit_and_create`), `gateway/backend_reaper.py` (`close_unregistered_soon`) | **fixed in part** (`927d903`; reviewed: `2026-11-26-review-memory-round-fixes/CONC.md` F1, ok; the re-audit found CONC12-2 (a) (Low, a rule no test asserts), recorded in its PENDING.md 10, no row; on local `main` since `11ad37b`). Any exit from the two reads hands the unregistered session to a closing daemon thread with no await, then re-raises: the cancel returns at once and is never replaced by the close's error; the tag stays a creation in flight until the close returns. | `927d903` | `tests/test_memory_fix_create_cancel.py` | the memory round's fix round, 2026-11-26 (`claude-work/2026-11-26-impl-memory-round-fixes/`) |
| SRV-111 | High | An interactive Sledgehammer at critical waited out its budget and answered 409 `sledgehammer_slots_busy` (`retry: after_seconds`) behind a parked fill step or with every slot running: the memory check ran only for the head waiter with a free slot (CORE11-3); the parked reason could stay `critical` after the parked step left (CORE11-7) | `automation/sledgehammer_slots.py` | **fixed in part** (`f736493`; reviewed: `2026-11-26-review-memory-round-fixes/CONC.md` F2, residue; the re-audit found CONC12-1, CONC12-2 (b)-(d) and CONC12-3 (Low), recorded in its PENDING.md 10, no row; on local `main` since `11ad37b`). An interactive call reads on arrival, before the queue's lock (no thread with memory management off): at critical 503 `memory_pressure` at once; again at the head with a free slot; once more when its wait ends (at critical the memory answer). The reading's verdict and snapshot apart; the 503 carries the reading that refused. The parked reason is a fact about the queue: `critical` while a step is parked because its own reading said so. | `f736493` | `tests/test_memory_fix_slots_refusal.py`; `tests/test_round2_fixes4_memory.py::test_b2_with_management_on_critical_still_parks` parks a real step | the memory round's fix round, 2026-11-26 |
| SRV-112 | Med | Two reliefs at once closed two idle sessions where one close admitted: the sweep's relief took no lock beside a create's, a cancelled create's admission thread ran on beside the next create's, and a skipped candidate got no new reading (CORE11-2) | `memory/memory_plan.py`, `services/session_manager.py`, `services/session_manager_helpers.py` | **fixed** (`9a2d648`; reviewed: `2026-11-26-review-memory-round-fixes/CONC.md` F3, ok; on local `main` since `11ad37b`). One admission or relief at a time: `relief_lock` (a reentrant lock of the manager) held by the worker thread that runs an admission (its whole run) or a relief; the sweep skips its relief while it is taken; a fresh reading after a skipped candidate; a create cancelled while its thread waits for the lock does nothing once it holds it. Lock order: `relief_lock`, then the pool's lock. Residual, recorded: a close by another path whose prover has not exited yet is still in the reading (ADV-2). | `9a2d648` | `tests/test_memory_fix_one_relief.py` | the memory round's fix round, 2026-11-26 |
| TEST-15 | Med | Three kept memory rules had no test: shutdown cancels the sweep (REMOVED11-2), a closed session's prover is not read (REMOVED11-3), a session leased or in an operation between the relief's choice and its close is kept (CORE11-5); each mutant passed the whole host suite | `tests/` | **fixed** (`f78fb2c`; reviewed: `2026-11-26-review-memory-round-fixes/CONC.md` F4, ok; on local `main` since `11ad37b`). Each rule has a test; each named mutant fails it (shutdown's cancel removed: 1 fails; the closed-session guard removed: 1 fails; `close_one`'s lease and operation re-check removed: 2 fail). | `f78fb2c` | `tests/test_memory_fix_kept_rules.py` | the memory round's fix round, 2026-11-26 |
| SRV-113 | High | A prover killed by signal 9 (what the kernel's OOM killer sends) with no Poly/ML line answered `prover_died`, "out of memory or killed": the caller had to guess; the gateway restart's and the sweep's discards said the same (CALLERS11-5's condition, NET3-7 for a prover killed with no Poly/ML line; owner decision 2b) | Scala `document/repl_session.scala`, `queries/backend_probes.scala` (`prover_return_code`, `return_code_text`); `memory/prover_records.py` (new: the store-line read moved from `memory_error`, `ProverDeath`), `memory/memory_hooks.py`, `memory/memory_error.py` (`died`), `memory/memory_policy.py` (`discard_dead`), `memory/session_memory.py` (`prover_end`), `fill/fill_memory.py`, `fill/fill_sorries.py` (`mark_job_memory_error`), `routes/execution.py`, `automation.py`, `fill.py` | **superseded** by the prover-death round (SRV-117, SRV-118) (`1310c54`; reviewed: `2026-11-26-review-memory-round-fixes/DEATH.md` F5, the Scala read ok, every Python path wrong (DEATH12-1, DEATH12-2, High); on local `main` since `11ad37b`). Isabelle's own record of the prover's end (`Process_Result.rc` of its `Terminated` phase; settled live: a prover killed with `kill -9` reads "Return code: 137 (KILL SIGNAL)"), read by the hooks before the discard: 137 is a memory error (503 `memory_pressure`, `state: discarded`, `retry: unknown`; `memory_scope: container` when the cgroup's OOM-kill count rose during the call or at critical, else `unknown`); another code is `prover_died` with Isabelle's words; an unreadable end says so. The discard's `why`, a fill job's `stopped_by`/`final_check.cause` (`memory_error`) and its 404 record carry the same cause. Its kill rule (a bare 137 is memory) is replaced by SRV-118 (owner, decision 1, 2026-11-26). | `1310c54` | `tests/test_memory_fix_prover_death.py`; live `tests/live/test_prover_kill_live.py` | the memory round's fix round, 2026-11-26 |
| SRV-114 | Med | A replaced gateway told every ended session "out of memory or unresponsive", though the server knew which (owner decision 2b) | `gateway/repl_backend_gateway.py` (`death_cause`, `exit_cause`), `services/session_manager_helpers.py` (`_recover_gateway_locked`) | **fixed in part** (`3368d9c`; reviewed: `2026-11-26-review-memory-round-fixes/DEATH.md` F6, ok with residue; the re-audit found R12-M7 = CALLERS12-5 (Medium) and DEATH12-16 (Low), both answered by the owner's Q2 and tracked as SRV-119; on local `main` since `11ad37b`). The liveness check records the cause it saw: the JVM ran out of memory (its own `fatal_error` line), it answered the probe false (its Event_Timer wedged), it did not answer within the probe's bound, or its process exited with code N (a signal named; signal 9 "as the kernel's OOM killer does"). Each ended session's `why` (the next call's 404) and a fill job's 404 record carry it; the job's `stopped_by` stays `session_lost` (its own prover did not die). A gateway's memory end now ends a job `memory_error`, scope `gateway`, and its kill follows the kill rule (SRV-119, owner decision 3). | `3368d9c` | `tests/test_memory_fix_gateway_cause.py` | the memory round's fix round, 2026-11-26 |
| SRV-115 | Med | A timed-out answer said "timed out" and `retry: larger_timeout` with no memory fact, though a slow run can be memory pressure (the fourth row of the final-load question; owner decision 3) | `memory/timeout_facts.py` (new), `routes/execution.py` (step, chunk, document, big-step), `routes/inspection.py` (diagnostic), `routes/automation.py` (tip sledgehammer), the response models, `client/execution.py`, both MCP servers (`memory_facts.timeout_line`, `memory_advice.timeout_advice`, the stepwise chunk lines and batch rows, the LSP's load verdict), `examples/features.ipynb` §3b | **fixed in part** (`c073fa0`; reviewed: `2026-11-26-review-memory-round-fixes/CALLERS.md` item 1 (F7), residue; the re-audit found R12-M6 = CALLERS12-3 (Medium), tracked as SRV-120, and CALLERS12-7 (Low), recorded in its PENDING.md 10, no row; on local `main` since `11ad37b`). Every answer whose `retry` is `larger_timeout` keeps its words and adds `memory_state` (a fresh reading of the tier when the call ended) and the session's latest heap reading with its age (`heap_mb`, `probe_age_s`; None for a big-step build); every other answer has them None and reads nothing. The MCP servers pass them through and add one line when `memory_state` is critical; nothing repeats the call. | `c073fa0` | `tests/test_memory_fix_timeout_facts.py`; the tour's §3b (live) | the memory round's fix round, 2026-11-26 |
| SRV-116 | Med | A memory error was also read from a message's text (`ISABELLE_MEMORY_ERROR_PATTERNS`, its head only) and from an `Interrupt` at a cached critical tier, which a client's text or another cause can print; a fill step or probe whose prover lived read no Poly/ML line; an unreadable Poly/ML record read as "no memory error" (the memory round builder's PENDING 3, CORE11-9; owner decision 4) | `core/config.py`, `smallstep/success_checker.py`, `smallstep/import_coverage.py`, `memory/memory_hooks.py`, `memory/memory_error.py` (`Reading`, `with_unread`), `memory/prover_records.py` (`StoreRead`, `read_store`), `memory/session_memory.py`, `routes/execution.py`, `routes/fill.py`, `fill/fill_memory.py`, `fill/fill_stages.py`, `fill/fill_sorries.py`, the API models' `error_kind` text | **fixed in part** (`935fb78`; reviewed: `2026-11-26-review-memory-round-fixes/DEATH.md` F8, ok with residues; the re-audit found R12-M1 and R12-M3 (Medium), tracked as SRV-117, R12-M2 and R12-M5 (Medium), tracked as SRV-120, R12-M4 (Medium), fixed by the prover-death round (`db4d6d1`: the Isar retry's own memory error is the row's and the row is not split; `tests/test_prover_death_fill.py::test_the_isar_retrys_memory_error_is_the_rows_and_the_row_is_not_split`), and DEATH12-13 (Low), recorded in its PENDING.md 10, no row; on local `main` since `11ad37b`). Only Poly/ML's out-of-store line since the call began, or a prover killed by signal 9 (SRV-113; that kill rule is replaced by SRV-118), is a memory error; `exception Size raised`, "Out of memory" in a message and `Interrupt` are ordinary failed calls (`retry: change_input`). The read is three-way: a line, none, or unreadable, which the answer's `note` (a header's 422 detail, a fill POST's load error, a fill row's reason) says. A fill step or probe whose prover lives and printed the line is that row's memory error (`outcome: error`, `cut_by: memory_error`); a proof Isabelle checked stands; the job goes on. Removed (the gate lists them): `Memory.ERROR_PATTERNS`, `ISABELLE_MEMORY_ERROR_PATTERNS`, `classify_error_kind`, `is_memory_head`, `message_head`, `kind_for`, `report_line`, `header_error_text`, `memory_error.memory_error`, `memory_line`, `matched`, `_texts`. | `935fb78` | `tests/test_memory_fix_records_only.py`; `tests/test_memory_round_removed.py`; the undo/503 tests now give Poly/ML's line | the memory round's fix round, 2026-11-26 |
| DOC-7 | Med | Statements left false by the memory round, some read by agents: the slots "2 at ok, 1 at warning" (the `isabelle_fill_sorries` description, the LSP README, `.env.example`; REMOVED11-1 = CALLERS11-2), "a call on a session you hold is never refused for memory" (CALLERS11-1), "`warning` is a label" and the MCPs' memory mechanisms missing from the one source (CALLERS11-4), E3's "create rule run dry" with no series note (CALLERS11-3); `docs/MEMORY.md` did not state the fix round's rules (ADV-6) | `mcp_servers/lsp/fill_tools.py`, `mcp_servers/common/memory_facts.py`, `mcp_servers/lsp/memory_tools.py`, `mcp_servers/stepwise/app.py`, the three MCP READMEs, `.env.example`, `README.md`, `CLAUDE.md`, `fill/fill_sorries.py`, `docs/MEMORY.md` (§1, §4–§8, §11, §14 new), `docs/DESIGN_CHOICES.md` §2.10, `evaluation/memory_scaling/README.md`, `memscale/admission.py`, `tests/test_docs_memory.py` | **fixed in part** (`df93cb1`; reviewed: `2026-11-26-review-memory-round-fixes/CALLERS.md` item 2 (F9), residue; the re-audit found CALLERS12-3 and CALLERS12-4 (Medium: claims the code did not meet yet), tracked as SRV-120, CALLERS12-6 (Low; R12-M10 in the review), tracked as MCP-41, and CALLERS12-9 (Low), recorded in its PENDING.md 10, no row; on local `main` since `11ad37b`). Each statement says what the code does: a fixed slot count whatever the tier, no new solver at critical; the Sledgehammer exception; what `warning` drives; §14 the MCPs' mechanisms with their rules and reasons, which §2.10 and the READMEs point to; the E3 facts read the reading alone, with a series note from `memory-round` on; `docs/MEMORY.md` states one admission or relief at a time, the interactive refusal on arrival, the parked reason as a queue fact, the records-only memory error, a prover's death and the gateway's cause, the timed-out facts and the final load at critical with the owner's condition. | `df93cb1` | `tests/test_docs_memory.py` (now also the MCP settings §14 names), `tests/test_memory_round_removed.py` | the memory round's fix round, 2026-11-26 |
| TEST-16 | Med | The pressure test's driver lived in a git-ignored folder the test named, and could leave the 1 GB gateway JVM cap in the persistent settings volume and the container at 5 GB when the server did not start or the run was interrupted (CALLERS11-6) | `tests/live/pressure.sh`, `tests/live/pressure_sample.sh`, `tests/live/compose_pressure.yml` (new), `tests/live/test_memory_pressure_live.py` | **fixed in part** (`bd09fee`; reviewed: `2026-11-26-review-memory-round-fixes/CALLERS.md` item 3 (F10), ok with residue; the re-audit found CALLERS12-8 (Low), recorded in its PENDING.md 10, no row; on local `main` since `11ad37b`). The guarded driver beside its test: a trap on EXIT, INT and TERM restores the normal container and removes the marked settings line on every exit (also a server that does not start); its sampler loop is bounded; its records go to the git-ignored `logs/memory_pressure/`. | the commit `memory fixes F10` | the gate run (NOTES) | the memory round's fix round, 2026-11-26 |
| SRV-117 | High | The answer for a dead prover was built in 19 places (5 detectors, 4 line windows, 5 shapes): the hooks' raise path answered "like the next call would" with an unreadable record (R12-H1, NET3-7's raise path), the theory entry a 404 `session_not_found` (R12-H2), the fill POST a 404 `prover_died`, the tip Sledgehammer `outcome: error`, and the 13 read routes "Timeout waiting …" or the dead prover's old content | `memory/prover_judge.py` (new), `memory/prover_records.py`, `memory/memory_hooks.py`, `memory/memory_error.py`, `memory/memory_policy.py`, `memory/session_memory.py`, `services/session_manager_helpers.py`, `services/reap.py`, `fill/fill_memory.py`, `fill/fill_stages.py`, `fill/fill_sorries.py`, `fill/fill_final.py`, the routes (`execution`, `fill`, `automation`, `inspection`, `positional`, `checkpoints`), `api/v1/outcomes.py`, `errors.py` | **fixed in part** (`db4d6d1`, `8e5e104`, `8c3d505`, `b38a811`, `3c31bc0`; reviewed: `2026-11-26-review-prover-death-answer/REVIEW.md` R1, R3, R4 ok; R10 one breach; R11 incomplete; the re-audit found R-6 and R-7 (Medium), tracked as TEST-17, R-9 (Low), tracked as SRV-122, and R-12 (Low), tracked as SRV-123; on local `main` since `11ad37b`). Owner, the compromise "a" and decisions 0 and 5 ("all 13"): detection stays in the hooks right around each backend call; one record per death, read once (the end first, then Poly/ML's lines, read again after 0.5 s for a code 1 with no exit line) and kept on the session's required `prover_end_state`; one pure judge; three shapes (503 memory; 200 `prover_died` on step, chunk, load; else 404 `session_gone`), each with `killed_by`, `gateway_killed_by`, `memory_cause`, `memory_record`, `call_ran`; every route that reaches the prover hooked; the sweep asks the gateway first, then the death scan, then the reaper and the kept-run bound. A fill helper that dies in its own load is dropped and the job goes on (ATK3-1 of the prototype). `docs/MEMORY.md` §8. | `db4d6d1`, `8e5e104`, `8c3d505`, `b38a811`, `3c31bc0` | `tests/test_prover_judge.py`, `tests/test_prover_death_routes.py` (the matrix), `test_prover_death_{answers,sweep,fill,organisation}.py`, `tests/test_prover_records.py`, `tests/test_memory_round_removed.py` | the prover-death round, 2026-11-26 (`claude-work/2026-11-26-impl-prover-death-answer/`) |
| SRV-118 | Med | A kill by signal 9 with no kernel record was a memory error (decision 2b), and the OOM-kill count was compared with the current call's start, so a kernel kill between calls (the usual victim under the `oom_score_adj` ranking) showed no rise and the sweep's discard compared nothing | `memory/prover_judge.py`, `memory/prover_records.py` (`ProverEndState.oom_seen`), `memory/memory_hooks.py`, `memory/memory_policy.py`, `services/session_manager.py` | **fixed in part** (`db4d6d1`, `2b9ce2d`; reviewed: `2026-11-26-review-prover-death-answer/REVIEW.md` R2, wrong in one race; the re-audit found R-1 (Medium) and R-11 (Low), tracked as SRV-121; on local `main` since `11ad37b`). Owner, decision 1 "Take the common procedure": a memory death only when the count rose since the prover was last seen alive (each sighting's count kept: the session's start, each hooked call's start and end, each sweep); else a death with `killed_by: signal_9`, `memory_cause: unknown` and words that say the sender is unknown (or that no count could be compared). It replaces SRV-113's kill rule. | `db4d6d1`, `2b9ce2d` | `tests/test_prover_death_oom_window.py`, `tests/test_memory_fix_prover_death.py`, the judge's table | the prover-death round, 2026-11-26 |
| SRV-119 | Med | After a gateway kill, a call or a running fill step before the next sweep was told as its own prover's death with an unreadable record, and the job ended `session_lost` whatever the kernel recorded; the replacement put `killed_by: signal_9` on every session and named a kill `gateway_out_of_memory` (prototype ATK3-2, ATK3-3, ATK3-4) | `memory/memory_hooks.py` (`gateway_ended`), `memory/memory_policy.py`, `services/session_manager_helpers.py`, `memory/prover_judge.py` | **fixed in part** (`ec49ccb`, `29696d2`; reviewed: `2026-11-26-review-prover-death-answer/REVIEW.md` R5 ok in code, not tested; R6 ok; the re-audit found R-4 (Medium), tracked as TEST-17, and R-10 (Low), tracked as SRV-123; on local `main` since `11ad37b`). Owner, decision 3 "scope gateway": the hooks, the poisoned discard and the replacement judge each session's end as the gateway's (a kill against the session's last sighting, the same kill rule); a gateway memory end (its JVM's own record, or a kill with the count risen) ends a fill job `memory_error`, `memory_scope: gateway`; the kill is `gateway_killed_by`, never the prover's `killed_by`. It replaces the fix round's builder choice `session_lost` for a gateway's memory end (SRV-114). | `ec49ccb`, `29696d2` | `tests/test_prover_death_gateway.py` | the prover-death round, 2026-11-26 |
| SRV-120 | Med | A timed-out fill load said its memory facts in words only (the POST's load, `final_check`, the split pass's end); the theory entry's timed-out header answered 500, then a 504 decided by its error text and carrying no facts (prototype ATK3-8); a kept run whose prover reached its cap and exited between calls read as a code 1 | `fill/fill_final.py`, `fill/fill_stages.py` (`split_end`), `fill/fill_results.py`, `routes/fill.py`, `smallstep/import_coverage.py`, `errors.py` (`HeaderTimedOut`), `routes/execution.py`, `memory/prover_judge.py` | **fixed in part** (`db4d6d1`, `54a6db3`, `076f2b9`; reviewed: `2026-11-26-review-prover-death-answer/REVIEW.md` R7 ok for the theory entry; R8 ok on the server; the re-audit found R-3 (Medium), tracked as SRV-122, and R-2 (Medium), tracked as MCP-42; on local `main` since `11ad37b`). Owner, decision 4 "fields": `memory_state`, `heap_mb`, `probe_age_s` on the POST's answer (with `state`, `retry: larger_timeout`), `final_check` and `split_end`; `memory_record: "unreadable"`. The header's own `timed_out` flag decides its 504, which carries the facts (the load's header too). Owner, decision 2: Poly/ML's memory exit over the prover's life, with the switch-back rule (`DEAD_PROVER_WINDOW`; not fired). | `db4d6d1`, `54a6db3`, `076f2b9` | `tests/test_prover_death_fill.py`, `tests/test_prover_death_answers.py`, `tests/test_import_coverage.py` | the prover-death round, 2026-11-26 |
| MCP-41 | Med | The MCP's words for a dead prover: a memory death found before the call ran said the text "needs no change" and dropped the `prover_cap` advice, though a kept run's own text was the cause (prototype ATK3-5); the memory 503's line said "as its records say" for a kill (ATK3-10); the 200 shapes passed none of the judge's fields | `mcp_servers/common/memory_facts.py`, `memory_advice.py`, `client.py`, `mcp_servers/stepwise/app.py`, `mcp_servers/lsp/app.py`, `lsp/pool.py`, the LSP README | **fixed in part** (`3d9ed56`; reviewed: `2026-11-26-review-prover-death-answer/REVIEW.md` R9, ok in the shared code; the re-audit found R-2 (Medium) and R-14 (Low), tracked as MCP-42, and R-4 (Medium, `NOT_RAN_SCOPE` unpinned), tracked as TEST-17; on local `main` since `11ad37b`). Every shape (503, 200 `prover_died`, 404) words the fields; a bare kill gets no line that claims memory; `call_ran: false` says the call's own text never ran, and a memory death found before the call keeps its scope's advice, said of the text that ran then; the `gateway` scope has its words. | `3d9ed56` | `tests/test_prover_death_mcp.py` | the prover-death round, 2026-11-26 |
| SRV-121 | Med | A sighting of a dying prover hid its kernel kill: the kernel raises the cgroup's OOM-kill count before its SIGKILL, and a killed prover stays listed while it exits, so a sighting then took the risen count and the death was told "the kernel recorded no OOM kill" (R-1, JUDGEPD-1); a call's start with the pid unknown was taken as a sighting (R-11, JUDGEPD-5) | `memory/memory_monitor.py` (`proc_running`), `memory/session_memory.py` (`prover_running`), `memory/memory_hooks.py` | **fixed** (`6877899`; reviewed: `2026-11-27-review-prover-death-fixes/REVIEW.md` P4, ok; on local `main` since `11ad37b`). A sighting reads the count first and counts only a prover the kernel does not record as dying (state `Z`/`X`, `PF_EXITING`, SIGKILL pending in `SigPnd`/`ShdPnd`), through one session method beside `prover_alive`; only a sighting sets the baseline. The gap inside the kernel's two statements is a known limit (`docs/MEMORY.md` §8). | `6877899` | `tests/test_prover_sighting.py`; the routes matrix's `E1o_oom_kill_during` cells | the prover-death fixes round, 2026-11-26 |
| SRV-122 | Med | Second decision paths: a document load's server-built header never read Poly/ML's record (504 or 422 for a memory error the theory entry answered 503; R-3, PATHSPD-1); the discard judged the hooks' record again and could name another cause than the call (R-9); a death 200 said `used_sorry: false`, `oracles: []` for a run nobody checked (R-13) | `routes/execution.py` (`header_answer`), `smallstep/import_coverage.py`, `smallstep/session.py`, `memory/prover_records.py` (`ProverEndState.verdict`), `memory/memory_hooks.py`, `memory/memory_policy.py`, `api/v1/outcomes.py`, the API models | **fixed** (`600e67b`; reviewed: `2026-11-27-review-prover-death-fixes/REVIEW.md` P3, ok; on local `main` since `11ad37b`). One function answers a failed header for both routes; the hooks' verdict is kept beside the record and the discard reuses it; a death 200's `used_sorry`, `oracles` and `failed_proofs` are null. | `600e67b` | `tests/test_header_answer.py`, `tests/test_prover_death_answers.py` | the prover-death fixes round, 2026-11-26 |
| SRV-123 | Low | A call in flight during the gateway's replacement was told "state unknown" while the next 404 named the gateway (R-10, PATHSPD-5); `killed_by` was null for Poly/ML's line in the call followed by a kill (R-12, JUDGEPD-6) | `memory/memory_hooks.py` (`ended`), `gateway/backend_waits.py` (`discard_state_unknown`), `memory/prover_judge.py`, `mcp_servers/common/memory_facts.py` | **fixed** (`0ba0d58`, `f18bb23`, `9d9cfb8`; reviewed: `2026-11-27-review-prover-death-fixes/REVIEW.md` P5 ok; P6 with RF-1 (Medium), fixed in `9d9cfb8` (owner: "fix it"); on local `main` since `11ad37b`). A call whose session the server already ended answers that end, on every branch (the rule in `ended`); `killed_by` is the record's code, with the MCP's words "during the call that found its end". The read-only window stays a known limit. The review found that this answer told a call that ran `call_ran: false` and "nothing was done", which the MCP worded as "this call's own text never ran" (RF-1, 2026-11-27, owner: "fix it"): it now keeps the call's own `call_ran` and says its result was lost (`SessionManagerHelpers.missing(ran=)`). | `0ba0d58`, `f18bb23`, the review's RF-1 commit | `tests/test_prover_death_gateway.py`, `tests/test_prover_judge.py`, `tests/test_prover_death_mcp.py` | the prover-death fixes round, 2026-11-26 |
| SRV-124 | Med | A reset whose new prover did not start (a kill at its start, 4 of 4 live) answered `session_poisoned`, "the backend connection failed" (R-8) | `errors.py` (`ResetStartFailed`), `strict/strict_steps.py`, `memory/memory_hooks.py`, `memory/prover_records.py` (`Record.start_failed`), `memory/prover_judge.py` | **fixed** (`e906d31`; reviewed: `2026-11-27-review-prover-death-fixes/REVIEW.md` P7, ok; on local `main` since `11ad37b`). Inside the memory hooks it is the prover's death: `prover_died`, "the reset's new prover did not start", `memory_cause: unknown` (owner D3), `discarded`, `new_session`, the OOM-kill count's rise as a fact; the gateway is asked first. The resets outside the hooks, the 609 s wait and code 127 are known limits. | `e906d31` | `tests/test_prover_reset_start.py`, `tests/test_prover_judge.py` | the prover-death fixes round, 2026-11-26 |
| MCP-42 | Med | The LSP fill tools dropped the round's fields (a job's `memory_scope: gateway`, `split_end`, a timed-out POST's `state`, `retry` and memory facts, the 404's judge fields) and told a timed-out POST "fix it and try again" (R-2, CALLERSPD-1); wording: a helper lost at a gateway end said "your own session is intact", the gateway's exit words named the OOM killer, the scratch 404 said "nothing ran" for an end found during the call, the 504 `header_timed_out` got no critical-memory line (R-14) | `mcp_servers/lsp/fill_advice.py` (`HIDDEN`), `lsp/fill_tools.py`, `lsp/scratch.py`, `common/memory_advice.py`, `common/memory_facts.py`, `stepwise/pool.py`, `fill/fill_stages.py`, `gateway/repl_backend_gateway.py` | **fixed** (`13593b4`, `9a9c04a`; reviewed: `2026-11-27-review-prover-death-fixes/REVIEW.md` P8, ok; on local `main` since `11ad37b`). Every server field passes but a named set; the fill 404 goes through `contract_answer` with one advice source; a timed-out fill load says the tool's fixed budget (owner D4); the stepwise batch item passes the same way. | `13593b4`, `9a9c04a` | `tests/test_mcp_lsp_fill_fields.py`, `tests/test_prover_death_mcp.py`, `tests/test_prover_death_fill.py`, `tests/test_prover_death_gateway.py` | the prover-death fixes round, 2026-11-26 |
| MCP-43 | Med | The LSP's load tools passed on only the fields two hand-kept lists named (`lsp/pool.py` `LOAD_FIELDS`, kept as the binding's last load; `lsp/app.py` `_verdict`'s keys, at its five call sites), so a field the server adds to its load answer never reached the agent from `isabelle_open`, `isabelle_sync`, `isabelle_diagnostic_messages`, `isabelle_multi_attempt` or `isabelle_run_code` (the same class as MCP-42; recorded in the prover-death fixes round's PENDING) | `mcp_servers/lsp/app.py` (`LOAD_HIDDEN`, `_verdict`), `lsp/pool.py` | **fixed** (`c010801`; reviewed: `2026-11-27-review-round1-mcp-fields/REVIEW.md`, no finding; on local `main`). The binding keeps the load's whole answer; `_verdict` passes every field the server set (null, an empty text or list left out) but `LOAD_HIDDEN` (`report`: each tool reshapes it), the load's value winning over the report's, as before. Additions only, but one value: `isabelle_run_code`'s `used_sorry` is now the load's (the walk), not the report's own scan, as `isabelle_multi_attempt` already showed. The contract test reads the server's `DocumentLoadResponse`. | `c010801` | `tests/test_mcp_lsp_load_fields.py` | `claude-work/2026-11-27-impl-round1-mcp-fields/` (owner: "1 and 2 seems fixable is one round", 2026-11-27) |
| MCP-44 | Med | A fill job's `memory_scope` `prover_cap` and `container` reached the agent through `isabelle_fill_status` (and a status poll's or a cancel's 404 `fill_job`) with no words of their own: the common words (`memory_facts.SCOPE_TEXT`) say "this call", false on a poll, which ran nothing; only `gateway` was worded (recorded in the prover-death fixes round's PENDING) | `mcp_servers/lsp/fill_advice.py` (`JOB_SCOPE_TEXT`, `_ran_out`) | **fixed** (`ac2f9ad`; reviewed: `2026-11-27-review-round1-mcp-fields/REVIEW.md`, no finding; on local `main`). Each scope is worded as the job's own work, chosen by the fields only: a memory end in `stopped_by`, `final_check.cause` or a row's `cut_by` (as for `gateway`), the scope, and which work ran out (a load of the whole text when `split_end.cause` is `memory_error` or the final load ran, `final_check.loads`, with cause `memory_error`; else a step on one sorry). `prover_cap`: change or split the sorry's goal, or the theory, before a new job tries it, no release advice; `container`: the work may succeed once memory frees, read `isabelle_memory_status()` first. `unknown` still has no job words (the round's PENDING.md). | `ac2f9ad` | `tests/test_mcp_lsp_fill_scope.py` | `claude-work/2026-11-27-impl-round1-mcp-fields/` (owner: "1 and 2 seems fixable is one round", 2026-11-27) |
| TEST-17 | Med | The round's rules had no test that failed without them (R-4), a mixin cross-reference was added unchecked (R-6), and the removal gate was a hand copy that missed named items (R-7) | `tests/test_mixin_declarations.py`, `tests/removed_gate.py`, `tests/removed_names_derived.json`, `tests/test_memory_round_removed.py`, the mixins | **fixed** (`7e99a63`, `8c66327`; reviewed: `2026-11-27-review-prover-death-fixes/REVIEW.md` P1, P2, ok; on local `main` since `11ad37b`). The groups' tests brought in by function; an AST check over every `*Mixin` (5 unused declarations removed); the removal list derived from the range's own deletions, with a short hand list for wordings. | `7e99a63`, `8c66327` | the files named | the prover-death fixes round, 2026-11-26 |
| TEST-18 | Med | The heavy live test `tests/live/test_preferences_live.py` writes the account's real `$ISABELLE_HOME_USER/etc/preferences` (`skip_proofs = "true"`) for the time it runs, so on a shared account any Isabelle of that account (a running IPS server, a user's jEdit) would read it meanwhile; and it finds the HOL image only under the container's paths (`/root/.isabelle/…`, `/opt/isabelle/…`), so on another host it stops at "no HOL image found" | `tests/live/test_preferences_live.py` | **open, deferred** (owner, 2026-11-27: "defer R4 as a whole and record"). Fix and run together with sheet 2.4's round (direct `Session_Start`, which moves the `preferences = ""` start path this test guards): the test's own gateway with a temporary `HOME`, so the preferences file, the component registration and the default theory live in a throwaway folder; the heaps found through `isabelle getenv`; then one run on the remote server with the owner's go-ahead (local `main` is not pushed: a bundle in a folder of its own) | — | — | the review of restructure step 13 (R4), 2026-11-27 |
| DOC-8 | Low | The docs said a 503 can carry `memory_scope: gateway` (R-5); the known limits were spread and incomplete (R-15); small gaps (the fill paragraph's `split_end`, the README "`discarded`" lines, a finding ID in code, owner decisions in test docstrings) | `docs/MEMORY.md` §7, §8, §14, `CLAUDE.md`, `client/execution.py`, the MCP READMEs, `mcp_servers/common/` | **fixed** (`2a6bbca`; reviewed: `2026-11-27-review-prover-death-fixes/REVIEW.md` P9, ok; on local `main` since `11ad37b`). One list of known limits, in `docs/MEMORY.md` §8; decision 1's rule stated precisely; `memory_cause: unknown`'s widened meaning (owner D3). | `2a6bbca` | — | the prover-death fixes round, 2026-11-26 |
| CR-2 | Low | The sweep's reset note stuck to later failed answers: after the sweep stopped a kept run, every failed step or chunk with no note of its own said "this load starts fresh" until the next load, naming a load that never happened (caller-reporting review, `REVIEW_CALLER_REPORTING.md`) | `smallstep/kept_runs.py`, `api/v1/outcomes.py`, `api/v1/routes/execution.py` | fixed 2026-11-19 (`4fca7bc`; Bug 55, confirmed by the full-operation review): the note holds the reason only and reaches one answer, worded for it: the first failed step or chunk ("the document is empty now; enter the theory again or load the document"), `enter_theory` (its `note`), or a load ("this load starts fresh"). Unit tests only: a live check needs a server with a short keep bound. Row added 2026-11-27 (history out of the code): the code named the ID | `4fca7bc` | `tests/test_review_caller_reporting.py` | `claude-work/2026-11-17-audit-caller-reporting/`, `claude-work/2026-11-19-impl-light-tests-and-cr-fixes/` |
| CR-3 | Low | Two failure answers were outside the caller contract: a restore of an unknown checkpoint answered 200 `success: false` with no `error`, `state` or `retry`, and a failed `/diagnostic` carried only `success` and `error` (caller-reporting review) | `api/v1/routes/checkpoints.py`, `api/v1/routes/inspection.py`, `smallstep/internal_models.py`, `smallstep/session.py`, `queries/backend_probes.scala` | fixed 2026-11-19 (`492f366`; Bug 55, confirmed by the full-operation review): a restore of an unknown checkpoint is 404 `checkpoint_unknown` (`unchanged`, `never`; the owner: a 404 through the contract); a restore the backend failed is 502 `backend_error` (`unknown`, `check_state`); a failed `/diagnostic` has `state: unchanged` and `retry` (`larger_timeout` when its budget expired: the transient probe sets `Repl_Result.timed_out`); the contract guard covers 2xx models. Row added 2026-11-27 (history out of the code): the code named the ID | `492f366` | `tests/test_review_caller_reporting.py`, `tests/live/test_caller_reporting_live.py` | `claude-work/2026-11-19-impl-light-tests-and-cr-fixes/` |
| FILL4-3 | Med | A memory error of the fill job's final check's own load at the critical tier suspended nothing and called no `on_memory_error` (re-audit of the second fix round) | `fill/fill_final.py` | fixed in part 2026-11-23 with FILL-31 (`0bc8e91`), tracked there: the final load reads Poly/ML's own out-of-store line from the load's start on and calls the memory hook; the suspension half was superseded by the memory round (SRV-105: a memory error answers its own call only). Row added 2026-11-27 (history out of the code): the code named the ID | `0bc8e91` | `tests/test_round2_fixes3_a4.py` | `claude-work/2026-11-23-review-round2-fixes2/FILL.md` |
| FILL4-4 | Med | The fill job's final check ran past `max_total_s`, and the job's ETA did not count it (re-audit of the second fix round; the builder had recorded it as FILL-29, Low) | `fill/fill_final.py`, `fill/fill_sorries.py`, `api/v1/routes/fill.py` | fixed 2026-11-23 with FILL-31 (`0bc8e91`), tracked there: no final load starts past `max_total_s` (`why_not`, read under the session's lock before each load); the ETA counts the check (`fill_final.eta_s`; the fill POST's first load is the check's typical load). Row added 2026-11-27 (history out of the code): the code named the ID | `0bc8e91` | `tests/test_round2_fixes3_a4.py` | `claude-work/2026-11-23-review-round2-fixes2/FILL.md` |
| IR-13a | Low | Phase reads timed out but were never cancelled, so a hung JVM pinned the pool, and a timeout read as "alive" (implementation review of the fix round, IR-13 (a)) | `memory/session_memory.py` | fixed + verified 2026-11-16 with SRV-31 (a) (`d0fea8c`), tracked there: the phase reads in flight are bounded by the pool's workers, a read that times out is cancelled if still queued and counted, and at the cap the death check answers "unknown". Row added 2026-11-27 (history out of the code): the code named the ID | `d0fea8c` | `tests/test_srv31_small_items.py` | `claude-work/2026-11-13-plan-scala-backend-findings/REVIEW_IMPL_ROUND2.md` |
| IR-13c | Low | Read calls had no Python wait (implementation review of the fix round, IR-13 (c)) | `gateway/backend_waits.py`, `smallstep/session.py` | fixed + verified 2026-11-16 with SRV-31 (c) (`d0fea8c`), tracked there: every read getter waits with a bound, its JVM budget plus the grace (`backend_waits.budget_wait_s`), and none gives up while the JVM is still within its own budget. Row added 2026-11-27 (history out of the code): the code named the ID | `d0fea8c` | `tests/test_srv31_small_items.py` | `claude-work/2026-11-13-plan-scala-backend-findings/REVIEW_IMPL_ROUND2.md` |
| IR-13e | Low | Sledgehammer's `preplay=timed_out` flag was set when any line timed out, not the reported method's own line (implementation review of the fix round, IR-13 (e)) | `server/repl/src/ml/IPS_Text.ML` (then `REPL.ML`) | fixed 2026-11-16 with REPL-37 (`3a5a0af`), tracked there: the flag comes from the first "Try this:" line that carries the reported method; with several provers another one's line may have timed out. Row added 2026-11-27 (history out of the code): the code named the ID | `3a5a0af` | `tests/test_repl37_reconstruction.py` | `claude-work/2026-11-13-plan-scala-backend-findings/REVIEW_IMPL_ROUND2.md` |
| IR-35 | Low | Strict-mode false positives: `fun eval :: …` is refused; `oops` sets `used_sorry: true` though nothing is stored; strict big-step refused a theory named like a library theory (`List`) with a raw "Duplicate theory name" (round 3 implementation review, reviewer B) | `strict/strict_check.py`, `server/repl/src/ml/IPS_Strict.ML` | library-name case fixed 2026-11-16 with IR-20 (`ebc60cc`): the check theory imports the submitted theory by its session-qualified name and asserts its long name; Isabelle allows one theory of a base name per ancestry (`Pure/context.ML`, `eq_thy_consistent`), so the strict check cannot check a theory named like one of its ancestors and says so in plain words, while the permissive build builds it. The `oops` flag stays (accepted by the round 3 re-review: without it an abandoned claim reads as proved). The `fun eval` refusal stays by the owner's S3f-D1 (the token `eval` is refused in every spelling; `claude-work/2026-11-13-plan-scala-backend-findings/REPLY_REVIEW_IMPL_ROUND3.md` §2.6). Row added 2026-11-27 (history out of the code): the code named the ID | `ebc60cc` | `tests/test_s3f_check_theory.py`, `tests/live/test_ir20_global_theory_live.py` | `claude-work/2026-11-16-audit-round3-implementation/`, `claude-work/2026-11-16-impl-round3-review-fixes/` |
| MCPREC8-4 | Low | The LSP's fill advice called `lemmas: null` after a final load that ran "did not run" (re-audit of the replacement round) | `mcp_servers/lsp/fill_advice.py` | fixed 2026-11-25 with TEST-13 (`04a7a0b`), tracked there: the advice reads the final check's status, a load that did not run apart from one that ran and gave no verdict. Row added 2026-11-27 (history out of the code): the code named the ID | `04a7a0b` | `tests/test_round2_fixes7_mcp.py` | `claude-work/2026-11-24-review-round2-fixes6/MCPREC.md` |

Closed since the audit (for reference): SEC-2, SEC-3 (Bug 12, Bug 13, 2026-09-22);
DOC-1, DEP-1 (MCP package merge + `mcp<2` pin installed in the image, 2026-09-27/29);
REPL-10 (stale `repl/python/` deleted, 2026-09-27). Medium/low findings (SRV-5…12,
REPL-5…9, MCP-5…7) stay in FINDINGS.md until promoted here.

---

## Summary of Changes

| File | Change | Status |
|---|---|---|
| `server/app/services/threaded_backend.py` | Queue `exit()` + configurable `EXIT_TIMEOUT`/`JOIN_TIMEOUT` | ✅ Done (Bug 1, Bug 2) |
| `server/app/services/session_manager.py` | `cleanup_idle_sessions()`: add `max_lease_age` force-eviction path | ✅ Done (Bug 3) |
| `server/app/services/session_manager.py` | `close_session()`: re-check `in_use` after `pop()` | ✅ Done (Bug 4) |
| (none — verification only) | Isabelle server/session OS processes confirmed to terminate on close (incl. mid-sledgehammer) | ✅ Verified not-reproducible (Bug 5); optional force-kill fallback remains |
| `server/app/core/config.py`, `session_manager.py`, `router.py` | Sledgehammer concurrency semaphore + gateway auto-restart | ✅ Done (Bug 6) |
| `server/app/services/memory_monitor.py` | `/proc/meminfo` fallback (native hosts read 0 → gate inert), tiers, RSS attribution, external pressure | ✅ Done (G7, G2, G8 — 2026-10-17) |
| `server/app/services/memory_policy.py`, `build_verify.py`, `routes/heaps.py` | Builds gated by memory with their own knob; budget admission with reservations; `discard_dead` | ✅ Done (G3, G1 — 2026-10-17) |
| `mcp_servers/common/{registry,memory_advice,guard}.py`, both pools/apps | Registration list, structured advice, reminders, release tools, scratch TTL | ✅ Done (G4, G5 — 2026-10-17) |

---

## Agent Work Log (dated)

Test/demonstration artifacts live in the internal working notes (one folder per task, each
with a `NOTES.md`). **Note:** those notes are gitignored (local only) and were pruned locally in
2026-09 — several pre-2026-09 entries below reference paths that no longer exist on
disk; the entries are kept as the historical record. Summary of work completed:

| Date | Task | What was done | Artifacts |
|---|---|---|---|
| pre-2026-06 (legacy) | **Early development — previously unlogged** | Foundational work that predates this log; one-liners from each folder's NOTES.md. `research-mcp-interaction`: MCP interaction design research (Lean/Isabelle SOTA → token-efficient design). `research-parallel-proof`: Isabelle parallel proof checking → parallel `have` chunks + granular error retrieval. `impl-verify-chunk`: `verify_chunk` — single-timeout, per-command status for a proof chunk. `transactional-verify-chunk`: auto-rollback on failure/timeout. `impl-parallel-sessions`: per-session parallelism + OOM testing. `impl-diagnostic-endpoint`: diagnostic-commands endpoint. `impl-mcp-server`: the (stepwise) MCP server over the earlier project name. `modularize-server`: split server files to ~500-line modules. `compare-mcps`: early cross-MCP comparison planning (COMPARISON_PLAN.md). `rearb`: arbitration spike scratch (ROOT + numbertheory problem). Scratch files `2026-1223.pdf`, `build_devnote_section.py`, `repro_sledgehammer_500.py`, `trash-imo-rep6-9/` are unarchived scratch, not logged work. | internal notes |
| 2026-06-03 | **Shutdown fix** | Two bugs: (1) `SessionManager.shutdown()` let `asyncio.CancelledError` escape (it's a `BaseException`, not caught by `except Exception`) → uvicorn "Application shutdown failed" + teardown skipped; (2) `ReplBackendGatewayProcess.terminate()` signalled only the launcher shell, leaving the JVM orphaned (4 GB-heap leak → container OOM `Exited 137`). Fixed: catch `CancelledError`; `killpg` the gateway process group. | internal notes |
| 2026-06-03 | **Memory-mgmt investigation** | Found the Scala memory management was dead three ways: never called by the server, wrong layer (per-backend, 1 session each), wrong metric (JVM heap, not the `poly` processes). | internal notes |
| 2026-06-03 | **Memory mgmt → Python** | Moved memory management into the Python `SessionManager`, measuring real container memory via cgroup v2 (`MemoryMonitor`). Under pressure: evict idle LRU sessions, then 503 (never kill busy/leased). Removed the dead Scala code (rebuilt `repl.jar`) and synced the Py4J layer. Also fixed `PoolExhausted` being mis-mapped to 500. | internal notes |
| 2026-06-04 | **Sledgehammer concurrency at scale** | Built an N-way isolation + throughput-scaling harness. Result: isolation PASS at N=6 (no crossed channels); throughput knee ≈ 4 on 32 cores; **surfaced Bug 6** (gateway OOM at W=16). | internal notes |
| 2026-06-04 | **Bug 6 fix** | Sledgehammer concurrency semaphore + gateway health-check/auto-restart (see Bug 6 above). Verified: W=16 no longer OOMs; killed gateway auto-recovers on next request. | internal notes |
| 2026-06-04 | **Bug 5 re-check** | Measured poly/prover process counts across create→close and close-during-sledgehammer. Both reap cleanly (≤2 s), so Bug 5 is not reproducible; marked resolved. Optional force-kill fallback for wedged ML processes noted. | internal notes |
| 2026-06-04 | **Phase 0 monitoring** | Added a Prometheus `/metrics` endpoint (HTTP histograms via instrumentator + `isabellegym_*` counters/gauges/histogram in `server/app/core/metrics.py`, fed by `get_lru_info()`/`MemoryMonitor`/gateway-recovery), `/healthz`+`/readyz` probes, and a Prometheus+Grafana+cAdvisor stack in `docker-compose.yml` with `mem_limit: 12g` and a starter dashboard. Verified end-to-end: all 3 Prometheus targets UP, Grafana dashboard provisioned, domain counters move, `memory_limit_mb` reflects the 12g cgroup. NB: image must be rebuilt (`docker compose build isabelle-gym`) to bake in the two new pip deps. | internal notes, `monitoring/` |
| 2026-06-10 | **Image rebuild + Bug 7** | Rebuilt the image with trimmed deps (removed `torch` — sole source of the multi-GB `nvidia-*-cu12` CUDA wheels, only imported by archival `previous works/` code — and unused `expecttest`, from `requirement.txt` + `pyproject.toml`; image 24.9 GB → ~2 GB). First server start after the rebuild failed with `Not found: py4j` in the gateway — surfaced **Bug 7** (pre-existing `isabelle_user_data` volume shadows the build-time `repl/Admin/init` registration). Worked around by re-running `./repl/Admin/init` in the container. | — |
| 2026-07-15 | **MCP-comparison harness fixes** | Fixed the harness bugs found by the MCP-comparison audit (internal notes). Headline: the DeepSeek "empty response" runs were `max_tokens: 4096` truncation of a reasoning model (output_tokens == 4096 exactly; hidden `reasoning_content` ate the budget), NOT a content filter — raised to 32768, `RoundResult` now carries `finish_reason`/`reasoning_text`, truncated rounds are counted and honestly labelled, and a no-tool-call round gets up to 2 nudges instead of silently ending the attempt. Also: removed the first-green-chunk early termination in the the earlier project name runner (it cut attempts at the first proved *helper* lemma — the devnote "fooled arbiter" rows); unparsable tool JSON no longer poisons the message history; `call_tool` stops swallowing `BaseException`; `isabelle_launch` gets a derived session name instead of a theory; I/Q auth token no longer routed through the model; `analyze.py` fixed (crash on zero-solved, wrong default dir, per-experiment subfolders) + error-class table. Tests: `tests/test_mcp_comparison_fixes.py`; full suite 20 passed. Verified offline only (no live model runs, per request). | internal notes |
| 2026-07-15 | **P1/P2 audit fixes (Phases 2–3)** | Fixed the P1/P2 findings of the server code audit (internal notes): A2 `_create_session` no longer closes a session while holding the manager lock; A3 base `SessionError` handler (500s now carry the real message, e.g. backend timeouts); A4 sledgehammer marks the session busy + refreshes activity; A5 client HTTP timeouts get grace beyond the server budget (`execute_command`/`diagnostic` +30 s, sledgehammer +120 s for semaphore queueing); B1 MCP `_begin_theory` closes the leased session on `enter_theory` failure; A6 memory gate subtracts `inactive_file` page cache, settles 2 s between evictions, and retries admission 3×2 s before 503; A7 a concurrently-closed session surfaces as 404 not 500; A8 empty `verify_chunk` chunks are 422 and the backend `error` (e.g. "theory not begun") is passed through; B2 MCP connection state keyed weakly by the session object (no id-recycling, auto-cleanup); B3 `close_theory` docstring says destroy, not release. Tests: `tests/test_phase2_phase3_fixes.py` (8) + existing (4), all green; in-container probes in internal notes. Also hardened the Dockerfile (Isabelle download layer before COPY, wget retries + Clarkson mirror fallback) after two silently-failed image builds traced to the unstable TUM dist server. | internal notes |
| 2026-07-15 | **Bug 8 fix (session teardown regression)** | Research into "deleted session doesn't release memory" (MCP-comparison failures) found `ThreadedBackend.close()` rejecting its own `exit` job since `e6c3869` — no session was ever torn down on the JVM side. Fixed via `_submit_unchecked()` bypass; added `tests/test_threaded_backend.py` (verified red on pre-fix code). Also produced full audits of the server/MCP layers and the comparison harness (incl. the DeepSeek "empty response" root cause: `max_tokens=4096` reasoning-truncation, not a content filter). | internal notes |
| 2026-08-08 | **Server prep for dual MCP support + legacy cleanup** | Prepared the server for the planned LSP-like read-only MCP (research: internal notes). New server surface: `GET .../facts/local` + `GET .../facts/global?limit=` (transient read-only probes; the Scala/ML chain already existed but had zero callers), `PUT .../document` (whole-document replace: backend `reset()` + re-enter theory + one edit — the file-sync primitive), `GET .../last_report` (retained report of the most recent `verify_chunk`; cleared by `load_document`, not by rollback/restore), and an optional observability `label` on session create echoed in session info/listings. Client methods in `async_client.py` for all four. Legacy cleanup: **Bug 7 permanent fix** (`repl/Admin/container_init.sh` entrypoint re-runs idempotent `./repl/Admin/init` on every container start); fixed `REPL.ML` `pretty_local_facts` returning only the first fact (`List.hd`); removed the dead `run_diagnostic` Protocol alias (Scala side renamed to `probe_transient` in `e6c3869`); dropped never-populated bigstep `diagnostics`/`failure_location` fields from API + internal models; deleted dead `server/app/api/v1/ws.py` and `repl/src/python/session_manager.py`; removed stale `--cov=gym` pytest addopts and `gym*` packaging refs from `pyproject.toml`. Tests: `tests/test_readonly_mode_server_prep.py` (8 new, all green in-container; the two `render_chunk` + `test_mcp_comparison_fixes.py` failures are pre-existing missing `mcp`/`openai` packages in the image, unrelated). **Known limitation surfaced during smoke-testing:** channel probes (`facts/local`, `facts/global`, `open_subgoals`, sledgehammer, `diagnostic`) time out when the document tip is past a trailing `end` — a probe command appended after `end` never executes, so the ML channel never answers (pre-existing backend behavior, also affects `probe_transient`; file-synced clients should be aware). Follow-up same day: closed the file-sync diagnostics gap — `PUT .../document` now accepts `report: bool`; with `report=true` the text runs through a new backend method `step_chunk_report` (Scala, mirrors `verify_chunk`'s report but NEVER rolls back ordinary failures, LSP-style; still discards on budget timeout to cancel runaway commands) and stores the report in `last_chunk_report`, so `last_report`/`last_diagnostics` works uniformly for both MCP flavors. `proof_open` probing is skipped when the text ends with theory `end` (the limitation above). Tests: 4 more in `tests/test_readonly_mode_server_prep.py` (13 total, green). Endpoint↔MCP-tool mapping: internal notes appendix. | internal notes |
| 2026-08-12 | **Docs consolidation + Stage 1: Scala backend reorganization** | Housekeeping: moved `DESIGN_CHOICES.md`/`devnote.md`/`ISSUES.md` into new `docs/` (entry points README/AGENTS/CLAUDE stay at root; all live references updated). Stage 1 of the LSP-mode plan: split the 340-line Py4J facade `repl_backend.scala` into self-typed traits, one file per consuming workflow — `backend_lifecycle.scala`, `backend_probes.scala` (transient read-only probes, both MCPs), `backend_chunk_ops.scala` (chunk-centric MCP surface), `backend_file_ops.scala` (LSP-like file-sync surface) — `repl_backend.scala` is now a 61-line class with the shared probe plumbing. Zero behavior change (27 public methods moved verbatim, verified by grep + full smoke: verify_chunk / load_document(report) / probes / lifecycle all work through Py4J). Compiler-forced details: trait-visible members widened to `protected`; new files must be listed in `repl/etc/build.props` (Isabelle component build compiles an explicit source list). Also: file-header comments on all 13 Scala files + section markers in REPL.ML stating which workflow each serves; Scaladoc gaps filled; Protocol regrouped by concern and the missing `in_proof` declaration added. Next: Stage 2 (line+col diagnostics, goals_at_line, probe-before-end) per internal notes. | internal notes |
| 2026-08-12 | **Stage 2: Phase-2 read-only features (lean-lsp-mcp symmetry)** | Three backend upgrades, all smoke-verified live in the container. **2.1 line+col diagnostics**: `node_status_report` now emits per-command `range {start{line,col},end{line,col}}` (1-based, UTF-16 cols) via `node.command_iterator` + `Line.Document`; message-level offsets provably don't exist for DRAFT nodes (PIDE spans are position-less), so diagnostics carry their owning command's range — jEdit's granularity. Flows through `verify_chunk`/`last_report`/`load_document(report=true)`; additive `CommandRange`/`Position` schema models. **2.2 `goals_at_line` + `command_at_line`**: read-only jEdit-style line queries (`snapshot.current_command` + retained per-command STATE_MESSAGE results — no ML probes); `goals_before`/`goals_after` symmetry with lean_goal. Required flipping `ISABELLE_SHOW_STATES` default to true (config comment notes the trade-off; `.env` had it pinned false — flipped). **2.3 probes on finished theories**: root cause of the post-`end` probe hang (from the 2026-08-08 entry) confirmed empirically — past `end`, probe commands parse against the Pure bootstrap keyword table ("missing theory context"), the ML payload never runs. Fixed: `open_subgoals`/`in_proof` short-circuit to `[]`/`false` when the document ends with `end` (definitional); `sledgehammer`/`get_proof_state` fail fast instead of 2× channel timeout; `local_facts`/`global_facts`/`probe_transient` insert the probe BEFORE the `end` command via a new `Repl_Session.with_probe_before_end` bracket (mid-document `Text.Edit.insert`, bypassing Thy_Info's append-only bookkeeping, always removed in `finally`; document verified byte-identical after probing); `step_chunk_report` hardcodes `proof_open=false` after an `ok` `end`. Smoke: `thm foo`/`find_theorems` on a finished theory answer in ~0.2s (previously 2× timeout → 500); normal-path regression clean. Tests: 3 new (range mapping + goals parsing); 31 passed in-container (2 pre-existing `mcp`-package failures). | internal notes |
| 2026-08-14 | **Design decisions + checkpoint verification** | Design work for the LSP-like mode: chose **static verified heaps in a task-group-scoped heap pool** for imports over live draft-node syncing (recorded as DESIGN_CHOICES.md §1.13; both options researched — internal notes — overlays validated but deferred). Task-group tenancy + heap manifests + `/admin` page folded into the plan (internal notes). Read Tom Milan's the earlier project name 1.0 thesis for precedent (imports as freeze/reuse boundary; editor-style access explicitly rejected for agents — supports the static-import call). **Legacy checkpoint machinery verified live** (`save_state`/`restore_state`): basic restore, multi-checkpoint history-tree restores (out-of-order A→B), branching after restore, and restore-undoes-kept-`verify_chunk` interplay — all pass; snapshots therefore planned for the new MCP surface. Housekeeping: the internal working notes reorganized into date-prefixed task folders (convention recorded in AGENTS/CLAUDE); Scala canned JSON responses centralized into `json_reports.scala`; `use_theories` spike (`2026-8-12(1)`): file-backed nodes load fine but reject interactive probe edits and lack the wrapper ML env — entry documents stay string-fed. | internal notes |
| 2026-08-15 | **Stage 3: heap-pool import system implemented** | Static verified imports per DESIGN_CHOICES.md §1.13 and internal notes. Scala: `Server_Utils.start_session` + `Session_Manager` thread `dirs` into `Session_Build.Args` (REPL sessions start on user heaps; heap sessions bypass the theories-only session cache; `load_document` resets preserve field+dirs). Python: new `services/heap_pool.py` — registry keyed by `(task_group, project)`, `isabelle build -b` orchestration (per-key lock + `ISABELLE_MAX_CONCURRENT_BUILDS` semaphore), persisted per-heap JSON manifests (ROOT text, per-file sha256/mtime, fingerprint, status) under `ISABELLE_HEAP_POOL_DIR` (in the `isabelle_user_data` volume; registry rebuilt at startup, interrupted builds come back failed). Endpoints: `POST /api/v1/heaps/build`, `GET /api/v1/heaps`, `GET/DELETE /api/v1/heaps/{group}/{project:path}` (full manifest), `GET/DELETE /api/v1/heap_groups...` (admin). Session tenancy: `task_group` (+`heap_session`/`project`) on create/acquire, 403 cross-group (namespace isolation, not security), staleness gate (source re-hash vs fingerprint → 422 with rebuild instructions), `dependency_key` gains group+fingerprint, wrapper states the qualified heap theories. Client methods for all of it. Tests: `tests/test_heap_pool.py` (10, fake-subprocess). Container smoke — ALL GREEN: build 2-theory heap → manifest with hashes → session proves with qualified import (`thm baz_lemma` unqualified works) → second session shares → beta group 403 → edit source → 422 stale → rebuild → new facts live; manifests survive server restart. Two bugs caught by the smoke: missing `HeapGroupInfo` router import (500 on /heap_groups), and rebuild without `session_name` re-derived the name from the project dir (renamed the heap) — now keeps the existing name, with a regression test. Follow-ups same day: **admin console + heap GC + metrics** — `GET /admin` serves a static heap-pool console (`server/app/static/admin.html`: groups, build/rebuild/delete, manifest viewer with per-file hashes and log tail); delete now GC's the on-disk heap image + build logs once no pool entry references the session name (`ISABELLE_HEAP_GC_IMAGES`, default true — caught that Poly/ML images are single FILES, not dirs); Prometheus gauges `isabellegym_heap_pool_heaps{task_group,status}` + `isabellegym_heap_build_seconds` via a per-scrape collector. 43 tests pass in-container (2 pre-existing mcp-package failures). | internal notes |
| 2026-08-15 | **Hover / go-to-definition / position-explicit sledgehammer** | Implemented per internal notes (spike-validated). **Hover + definition** (`GET .../hover?line=&col=`, `GET .../definition?line=&col=`): pure snapshot + `Rendering` reads on the DRAFT node (no evaluation, no edits, no overlays) — `hover_at` returns the tooltip contents (entity kind + type, e.g. `constant "List.list.hd" :: nat list ⇒ nat`); `definition_at` resolves entity markup def positions — heap/source entities to file positions (`~~/` expanded, symbol ranges decoded to 1-based UTF-16 line/col against the target file's text), the entry document's own entities to in-node line ranges via `snapshot.find_command_position`. **Position-explicit sledgehammer** (`POST .../sledgehammer_at` {line, subgoal?, timeout_s?}): first production use of the overlay machinery — new `Document_Utils.overlay_query` (attach print fn to an existing command with a full-perspective edit, poll for the instance's `finished` status marker, collect instance-tagged results, always remove) driving the new `isabellegym_sledgehammer` query op registered in REPL.ML (args [timeout_s, subgoal_i]). Key fix found by the pre-implementation spike: post-initial-method proof states are Forward mode, which `run_sledgehammer` rejects (`Proof.assert_backward`) — the op calls `Proof.enter_backward` first (read-only, safe), so any in-proof line works and subgoal selection (i=1/2 → distinct suggestions) holds. Shares the server-wide sledgehammer semaphore. Schemas (`HoverResponse`/`DefinitionResponse`/`DefinitionTarget`/`SledgehammerAt*`), Session wrappers (junk-tolerant json pass-through), client methods, Protocol synced. Tests: 7 new in test_readonly_mode_server_prep.py; 48 passed in-container (2 pre-existing mcp-package failures). Smoke: hover/def/sledgehammer_at pairs below the fold; tip sledgehammer regression clean. **Demo validation surfaced two more items** (see demo.ipynb new section): (1) KNOWN WART — the legacy tip `sledgehammer` (channel probe) fails with "Illegal application of proof command in state mode" when the tip state follows an initial-method `proof (...)` command (Forward-mode state); the overlay op's `Proof.enter_backward` normalization is the known fix if we want parity there — not applied yet (behavior change to a production path; pending decision). (2) Cosmetic: overlay sledgehammer result text concatenates writeln chunks without newlines (content complete; formatting polish if the MCP wants prettier lines). | internal notes |
| 2026-08-15 | **Stage 4: LSP-like MCP server (`mcp_lsp_server/`)** | New package implementing the file-sync MCP per internal notes + user amendments (lean-lsp-mcp tool naming, warm scratch pool, 1-based UTF-16 positions, positioned sledgehammer). 23 tools: lifecycle (`isabelle_open`/`close`/`sync`), read-only file tools (diagnostic_messages with severity filter, goal, command_at_line, proof_state, source, query, local/global_facts, hover_info, definition, sledgehammer (tip or line+subgoal), checkpoint/restore/rollback/history/last_report), scratch execution (`isabelle_multi_attempt` — file prefix + candidates fanned out bounded-parallel on warm scratch sessions; `isabelle_run_code`), heap tools (`isabelle_build_heap`, `isabelle_heap_status`). `pool.py`: bindings keyed by canonical file path, disk re-read + `load_document(report=true)` on change before every call (copied-buffer; MCP never writes files), 404 → transparent rebind, scratch pool keyed by (task_group, heap, imports, field) with cap `ISABELLE_MCP_LSP_SCRATCH_POOL_SIZE`. Config `ISABELLE_MCP_LSP_*` (streamable-http on :8849). Tests: `tests/test_mcp_lsp_server.py` (10: sync-cache, rebind-on-404, scratch keying/reuse/drop, prefix truncation, header parsing). Container `pip install "mcp<2"` (1.29.0 — mcp 2.0 removed `mcp.server.fastmcp`; with it installed the 2 pre-existing render_chunk test failures also resolve: full suite **60 passed**). Live smoke via a real streamable-http MCP client (internal notes): all 17 steps green on a fresh JVM (open with deliberate errors → per-line/col diagnostics; goal at a proof line; hover/def on a HOL constant (file position into `/opt/isabelle/src/HOL/List.thy`) and on an own lemma (in-node range); sledgehammer subgoal=1/2 distinct suggestions; multi_attempt per-candidate verdicts; run_code; checkpoint/restore; disk-edit → next query reflects it; build_heap → open with heap_session proves with heap facts; close). **NEW BUG surfaced (unfixed, needs its own investigation)**: the gateway JVM's shared `Event_Timer` got cancelled mid-smoke (twice, under scratch/session churn + a heap build) — every subsequent session create/reset then fails 500 with `java.lang.IllegalStateException: Timer already cancelled` at `Headless$Session.use_theories ← Event_Timer.request`, and the gateway liveness check (`gateway_alive` = process liveness) doesn't see it, so crash recovery never fires; only a container restart unwedges. Ruled out as triggers: simple close→create and reset→create cycles (both clean). Likely an eviction/teardown interleave cancelling the JVM-global `java.util.Timer`. | internal notes |
| 2026-08-15 | **Eval Level 0: LSP-MCP runner in the comparison harness** | New `MCP-comparison/run_isabellegym_lsp.py` driving `mcp_lsp_server` through the same OpenAI-compatible agent loop + neutral arbiter as the other runners (internal notes Level 0). Shape difference: the LSP MCP is read-only by design, so the runner adds LOCAL sandboxed `read_file`/`write_file` tools over a per-attempt workdir copy of the problem (`_safe_workdir_path` rejects escapes); setup is `isabelle_open(file_path)` + best-effort warmup (positioned sledgehammer on the sorry-holed theorem's statement line — a prove-mode state even with the sorry below); the DONE gate uses `isabelle_proof_state`/`isabelle_source`; verdict = arbiter on the final workdir file. System key `isabellegym_lsp`; `config.yaml` gains the stdio spawn entry, `analyze.py` the system + its sledgehammer log pattern. Runner keeps `mcp`/`openai` imports lazy so unit tests import without them. Tests: `tests/test_lsp_runner.py` (5: sandbox escape rejection, read/write roundtrip + validation, tool surface, and a mock-LLM smoke — scripted write_file(good proof)→DONE through the real stdio MCP + arbiter: `arbiter_solved=True`). Caveat surfaced: the mock smoke exposed that the server I had started via `bash -lc` lost the Docker ENV PATH (login shells reset it) so bigstep's bare `isabelle` spawn 500'd — server must be started with the container ENV PATH intact (`bash -c`); noted for the ops docs. Test env note: container now has `mcp` 1.29.0 + `openai` installed (mcp 2.0 dropped `mcp.server.fastmcp`); full suite: 84 passed, 4 failed — the 4 `test_phase2_phase3_fixes.py` failures are `ModuleNotFoundError: mcp_server` from the in-flight `mcp_server`→`mcp_stepwise_server` rename (host working tree), NOT this work; before the rename the suite was 83 passed 0 failed. | internal notes |
| 2026-09-04 | **Heaps discoverability + LSP imports fix** | `GET /api/v1/heaps/available` (base images from distribution + user heaps dirs with origin/size/mtime), admin console base-images section with image delete, `isabelle_heap_status` exposes the same to agents. Fixed the LSP MCP acquiring sessions without the file's own imports (theories-at-acquire): sessions are now acquired with the header imports parsed from the file, so non-`Main` parents resolve without the ~130 s doomed attempt. Full heap tutorial written (isabelle-humanize `isabellegym-heaps-tutorial(temp).md`). | commits on `2026-RC0`; `tests/test_mcp_lsp_heaps.py` |
| 2026-09-05 | **Bug 9 fix + Isabelle 2026-RC0 track** | RC0 migration (isabelle-humanize `.m0/rc0-migration/`): REPL Scala backend ported to Isabelle2026-RC0 (`a9e1683`), RC0 Dockerfile (`af14618`). Bug 9 (Event_Timer wedge): root-caused to upstream, fixed in RC0 (`88acf2619921`); our hardening (`d865f31`): bounded 5 s `alive()` probe (Event_Timer request + Console_Logger), 5 s-cached functional `gateway_alive()`, wedge recovery in `_ensure_gateway`. 12/12 stress rounds green. | `tests/test_gateway_wedge.py`; `Dockerfile.rc0` |
| 2026-09-08 | **Admin console: session management + base heaps** | Force-close from the console (lease-aware), theories column with full hover text, base-heap listing + delete. Follow-up gap fixed same week: released/unleased sessions were uncloseable — DELETE now accepts `X-Admin-Token` for unleased sessions (leased still require the matching lease). | `server/app/static/admin.html`, router |
| 2026-09-09 | **Bug 10 (lease-leak) + theory-parsing endpoint** | Bug 10: public `GET /api/v1/sessions` no longer returns `lease_id`; new token-gated `GET /api/v1/admin/sessions`; DELETE audit logging + `isabellegym_sessions_force_closed_total`; `isabelle_close(destroy?)` MCP tool. Header parsing: canonical `parse_theory_header` (nested-comment stripping + header anchoring) backing MCP `header_imports` and `build_verify.extract_imports`; endpoint `POST /api/v1/parse_theory_header`. It replaced three independent regex parsers (`mcp_servers/lsp/pool.py`, `core/config.py::RegularExp.IMPORT_RE`, external harnesses) that matched the first `imports` keyword anywhere in the file, comments included, giving garbage theory names and HTTP 500 at session creation (moved here from the module's docstring on 2026-11-27). Verified live on the Putnam q4 problem (4362 commands, no comment pollution). | `e2f89ae`, `0ae5e04`; `tests/test_lease_security.py` (8), `tests/test_theory_parsing.py` (10) |
| 2026-09-10 | **ML heap cap (issue 4)** | Container-level per-process ML memory bound: `ML_OPTIONS="--minheap 500 --enablegcsharing --maxheap 9216"` (9 GB) in the Isabelle user settings — the only working injection point, since the polyml component's `etc/settings` clobbers env/`.env` values. Builds capped immediately, sessions after next gateway restart. Owner decision: stay 32-bit `x86_64_32-linux` (no heap rebuild). | volume `etc/settings`; tutorial §5 |
| 2026-09-11 | **Packaging: one-command setup + turnkey export image** | `setup.sh` (env bootstrap with generated admin token → build → up → healthz wait → `--verify`/`--build-heaps`), annotated `.env.example`, `container_entrypoint.sh` (component re-register + idempotent ML-cap write + foreground API), compose now auto-starts the server. Turnkey RC0 image for reproduction: clean rebuild via `build_rc0_image.sh` (scripted assembly — the declarative BuildKit path is blocked by the JAVA_HOME quirk), lean bake (heaps+etc only, contribs verified byte-identical), cold-tested with no volume (healthz, HOL-Library acquire, small-step proof, strict bigstep), exported as 9.8 GB tar.gz with recipient runbook. Two-track branch model established: `main` = 2025-2 + features, `2026-RC0` = main + compat delta; feature backports by cherry-pick. | `setup.sh`, `repl/Admin/container_entrypoint.sh`, `.env.example`, `build_rc0_image.sh`, `Isabelle2026-RC0_version_docker_image_instruction.md` |
| 2026-09-11 | **Repo restructure + main backports** | `ba61e6c` restructure (MCP-comparison → evaluation/, bench JSONs → evaluation/, PDF → previous works/, deletions) applied to main minus the EXPORT.md rename (main never carries RC0 image instructions); test sys.paths + doc references fixed on both branches. | `760d514`, `c17ff81` on main |
| 2026-09-13 | **Issue 5 log dig + resilience recs 1–3 (Bug 11)** | Full server-log dig of the 2026-09-10 incident rewrote the handoff narrative: the 06:21 "JVM death" was a ~64 s accept stall with NO gateway restart (the IndexError deque cluster was misattributed from the 03:39 incident); the real gateway death hung an acquire 57 min because Py4J reads are unbounded and the cleanup loop's probe never fired; the 95-min slowdown was two heavy sessions contending — recovery the instant the lease reaper closed one (08:00:18). Implemented: durable JVM logs (`logs/gateway-jvm.log` + per-PID rotated GC logs `logs/isabelle-jvm-gc-<pid>.log` via user-settings `ISABELLE_TOOL_JAVA_OPTIONS`), Py4J `read_timeout` (`ISABELLE_PY4J_READ_TIMEOUT`, 900 s), acquire wall timeout (`ISABELLE_TIMEOUT_SESSION_CREATE`, 600 s → 503), probe-exception logging. **Bug 11** discovered and documented: `ISABELLE_SCALA_JAVA_OPTIONS` is dead config (nothing consumes it); gateway JVM runs ZGC at `-Xmx4g` — allocation stall is the prime suspect for the slow window. | `tests/test_gateway_resilience.py` (6); ISSUES.md Bug 11 |
| 2026-09-15 | **B1: incremental PIDE document edits (Option B)** | New channel aside the step path: `Repl_Session.replace_document` (spliff diff → `Text.Edit` list → `session.update`; PIDE re-processes only from the first changed command), Py4J `sync_document`, `load_document` fast path (same-theory `report=True` loads; header/theory-name change → reset fallback; checkpoints invalidated both sides; absolute line semantics). Key audit insight: append-only was a repo-side invariant, not PIDE — checkpoint restore already pushed mid-document spliff diffs through the same funnel. Benchmark on the 1059-line IMO file: **full load 137.6 s → tip edit 0.1 s (~1000×)**, mid-file edit 32.3 s, no-op 0.1 s, all success=True. Backported to main (`c86f79a`), merged both ways (`f32c6e7`); clean image rebuilt from the committed branch and the container recreated with entrypoint auto-start + `--restart unless-stopped` (Docker Desktop restarts no longer take the gym down). | `735e171` (RC0), `c86f79a` (main); `tests/test_document_sync.py` (12) |
| 2026-09-21 | **Full code audit + roadmap** | Read-only audit of server/, repl/, both MCP servers, client, docs/config, the `isabelle-humanize` harness's documented pain points, and a web survey of the Sept-2026 Lean/Isabelle MCP frontier. Ranked findings (3 critical: `/admin` token disclosure, unauthenticated ML execution, heap path traversal; 10 high incl. REPL probe double-insert, unbounded `stable_node_snapshot`, event-loop-blocking cleanup, LSP scratch-slot leak/hang, checkpoint soundness, dead `mcp_server` rename, `mcp<2` pin), 20-row frontier gap matrix, humanize asks with status, P0/P1/P2 roadmap. | internal notes |
| 2026-09-22 | **Bug 12 + Bug 13 fixes (audit SEC-2/SEC-3)** | New `server/app/core/input_guards.py`: code-execution guard on every text endpoint + heap sources (`ISABELLE_ALLOW_ML_COMMANDS`), import-name validation (header injection), safe-name validation for heap identifiers, `project` under `ISABELLE_HEAP_ALLOWED_ROOTS`, containment checks on manifest/image paths, admin token on destructive heap endpoints (build stays open). SEC-1 (`/admin` token) deferred by owner. Host tests: 128 passed (7 FastAPI-dependent skipped on host; container run pending Docker). | internal notes, `tests/test_input_guards.py` |
| 2026-09-27 | **Refactor: router.py → route package** | The 1,067-line `server/app/api/v1/router.py` split into `routes/{health,sessions,execution,inspection,positional,automation,checkpoints,heaps}.py` + `deps.py` (`LeasedSession` dependency replaces 25 copies of the lease/get_session/logging preamble; `sledgehammer_slot` shared by both sledgehammer endpoints) + `serializers.py`; `router.py` is an 88-line aggregate + compat facade. Largest file now 267 lines. Behaviour-preserving: OpenAPI diff 39/39 paths identical (tags aside). New `tests/test_source_limits.py` gate (600 lines, ratcheting allow-list for session.py/heap_pool.py/async_client.py). In-container: 235 passed; 1 pre-existing unrelated failure (`test_gateway_resilience` caplog vs non-propagating logger). Discovered: container `/app` is a WSL staging copy, not the working tree — uncommitted code must be `docker cp`'d in. | internal notes |
| 2026-09-27 | **Remove `server_gym/`** | `server_gym/success_checker.py` (a live server dependency mislabelled "legacy") moved to `server/app/services/success_checker.py`; dead `server_gym/isabelle_gym.py` deleted; importers repointed (`session.py`, `session_bigstep.py`, `eval_smallstep_isabellegym.py`); `pyproject.toml` now packages `server*` instead of `server_gym*`. Server/client/MCP packages have no `local_gym` dependency (verified). Also: `.gitignore` now ignores `.vscode/` and `.clinerules/` unconditionally (the old exception rules kept re-admitting editor files). | internal notes |
| 2026-09-27 | **Consolidate benchmark runs** | 42 raw run files (22 MB) + 4 orphaned `mcp_bench_results*.json` + derived `analysis_exports/` replaced by `evaluation/results/benchmark_runs.json` (2.3 MB, 46 runs, 1,525 theory rows, per-step timing vectors kept, command text dropped) + `.csv` + README; generator `evaluation/scripts/consolidate_runs.py --check` (157 recorded values recomputed, drift 7.6e-8); `runs_analysis.ipynb` repointed at the summary. Inspection outcome: server families are still regenerable; local-gym and qIsabelle baselines are not (archived in the summary only); the MCP bench script no longer exists. | internal notes |
| 2026-09-27 | **Repo restructure (steps 1–4)** | `archive/` (previous-works, the 2.0 in-process gym + its baseline scripts, install.sh); `deploy/` (Dockerfiles, setup.sh, RC0 scripts, monitoring; compose stays at root with `dockerfile: deploy/Dockerfile`); `demo/` → `examples/`; deleted stale `repl/python/`, the committed `server.log.1`, `repl/temp.txt`. Client independence: `client/pyproject.toml` (httpx only), LSP MCP header parsing now via `POST /parse_theory_header` instead of importing server code, `tests/test_dependency_rules.py` import-direction contract. `.gitignore` typo `ClAUDE.md` fixed and `AGENTS.md`/`CLAUDE.md` tracked again; `*.log.*` ignored. Root loose files 17 → 12. | internal notes |
| 2026-09-27 | **Repo restructure (step 5): MCP package merge + devnote split** | `mcp_lsp_server/` + `mcp_stepwise_server/` → `mcp_servers/{lsp,stepwise,common}/` (shared env helpers + `GymClientMixin`); the old packages stay as deprecated launch/import shims so `python -m mcp_lsp_server.app` (humanize) keeps working. `docs/devnote.md` split into three dated files under `docs/experiments/` with an index left behind. `repl/` intentionally left at the top level (component registration + Dockerfiles + RC0 build script hard-code `/app/repl`). | internal notes |
| 2026-09-27 | **Repo restructure (step 6): `repl/` → `server/repl/`** | Owner decision. `git mv`; Python imports `server.repl.src.python.*`; the gateway now locates its Scala source relative to its own file (it hard-coded `/app/repl` before) and `isabelle` via `ISABELLE_HOME`; `Admin/init` re-rooted and now REMOVES stale `/app/repl` + `/app/repl/Admin` component registrations so existing `isabelle_user_data` volumes migrate on the next container start (`container_init.sh` treats a stale `/app/repl` entry as "needs init"); Dockerfiles, compose entrypoint, RC0 build script, `.gitignore`, packaging (`server*` only) and docs updated. `demo_repl.py` archived. **Deployed containers must be recreated from a rebuilt image (or the working tree synced) — the running RC0 image still has `/app/repl`.** | internal notes |
| 2026-09-27 | **Container verification of the restructure + client fixes** | RC0 container: `Admin/init` migration removed the stale `/app/repl` + `/app/repl/Admin` registrations and registered `/app/server/repl` on the live volume; suite 260 passed (1 pre-existing caplog failure); server restarted onto the new layout with the gateway alive; route smoke green. The MCP stdio smoke caught a **pre-existing client bug**: `parse_theory_header` posted to `/api/v1/sessions/parse_theory_header` (matched `/sessions/{session_id}` → 405) — fixed to `/api/v1/parse_theory_header`; new `tests/test_client_paths.py` checks every client route against the server's OpenAPI. The size gate then flagged `client/async_client.py` (650 > 647), so the planned client split landed: `client/{_base,sessions,execution,inspection,heaps}.py` mixins composed into the unchanged `the earlier project nameAsyncClient`; allow-list entry removed. MCP smoke green through `mcp_servers.lsp.app` and the deprecated shim. | internal notes |
| 2026-09-27 | **Isabelle download mirror order + slow-mirror bail-out** | `docker compose build` sat on `dist.isabelle.cit.tum.de` at ~150 KB/s (2.5 h ETA) because a slow mirror never "fails" the wget fallback chain. Measured: Cambridge ~8–16 MB/s, Proofcraft ~0.9 MB/s, TUM refuses/trickles, Clarkson ~170 KB/s. `deploy/Dockerfile` now tries Cambridge → Proofcraft → TUM → Clarkson with `curl --speed-limit 1000000 --speed-time 30` so any mirror under 1 MB/s for 30 s is abandoned. Rebuild: tarball in ~73 s. | `deploy/Dockerfile` |
| 2026-09-30 | **RC2 image fix + findings tracker** | `deploy/Dockerfile`: `fontconfig fonts-dejavu-core` added — Isabelle 2026 `Build.build_store` calls `Isabelle_Fonts.init()` on every session start, and the slim `--no-install-recommends` rewrite had dropped the packages, so every session died with "Fontconfig head is null". Rebuilt `isabellegym-isabelle-gym:2026rc2`, cold-tested standalone (healthz, fresh-session step proofs). Docker disk moved to `D:`; 2025-2 image, hand-assembled `2026rc0`, scratch `isabelle-rc2-base` removed; `2026rc0-clean` kept until the Isabelle2026 release. Added the [Open Findings Tracker](#open-findings-tracker) section for the remaining audit P0 items. | internal notes |
| 2026-09-30 | **Bug 14 / REPL-1: state probes → PIDE overlay queries** | Owner decision (Option B): instead of patching `with_probe_settle`, the five stepwise state probes were migrated from `ML_val` insert-and-discard to overlay Query_Operations hosted on the document's last command (same machinery as the LSP `sledgehammer_at`, which now shares the operation). `repl_ml_communication.scala` + `Scala_Functions` service + the ML channel senders deleted (net −300 lines); `node_ends_with_end` made non-blocking; `probe_transient` is the only insertion probe left. Verified live on the RC2 image (27/27 + bounded-wait smoke), unit suite green. DESIGN_CHOICES.md gained 1.14 and was reviewed for stale claims. | internal notes |
| 2026-09-30 | **Bug 15 / REPL-2: wall-bounded waits, small-step rollback on timeout** | `stable_node_snapshot`'s unbounded consolidation loop replaced by `node_snapshot` (no evaluation wait; used by every syntactic/read-only query) + `settled_node_snapshot(budget_ms)`. `step` and `probe_transient` now take the request timeout as a JVM wall budget (Py4J protocol change; Python future timeout = budget + `ISABELLE_TIMEOUT_BACKEND_GRACE`); on expiry `step` rolls the command back (owner: Option A). `rollback`/`vector_step` bounded by `ISABELLE_REPL_SETTLE_TIMEOUT`. Verified live (runaway returns at 3.2 s, next command 0.2 s), all smokes + unit suite green. DESIGN_CHOICES.md 1.15. | internal notes (Part 2) |
| 2026-09-30 | **Bug 16 / SRV-1: cleanup sweep off the event loop** | `cleanup_idle_sessions` → loop over a new `cleanup_once()`; `close_session`, `_relieve_memory_pressure`, the liveness probe and `_ensure_gateway` run in `asyncio.to_thread`; `/` and `/readyz` probe off-loop. `/metrics` was already safe (sync endpoint → threadpool). New `tests/test_cleanup_offloop.py` (loop-gap ticker); live: 245 `/healthz` probes during a sweep, worst 4 ms. DESIGN_CHOICES 1.9 gap note closed. | internal notes (Part 3) |
| 2026-09-30 | **Bug 17 / MCP-1: LSP scratch-slot leak** | `LspPool.scratch_session` async-context bracket (release / drop-on-404 / drop-on-cancellation, always in `finally`), bounded `acquire_scratch` (`ISABELLE_MCP_LSP_SCRATCH_WAIT_TIMEOUT`), deferred close of busy dropped sessions (`_retire_later`); `multi_attempt` and `run_code` rewritten on the bracket. +3 unit tests; live cancel-then-reuse check green with `SCRATCH_POOL_SIZE=1`. Owner: findings are fixed one per commit from here on (MCP-2, MCP-3 next). | internal notes (Part 4) |
| 2026-09-30 | **Bug 18 / SYNC-1: diff→edit offset corruption (sync + checkpoint restore)** | Found while verifying Bug 17 (reused scratch sessions verified garbage). spliff ops are a simultaneous base-coordinate script (inserts may sit inside a preceding deletion = "at its start"); the two cumulative-shift converters placed them one deletion-width early. New shared `Edit_Utils.diff_edits` (correct evolving-text mapping) backs `text_diff_edits` and `Thy_Status.difference_edits`. 10,003-case Scala round-trip property check + live sync repro + checkpoint back-and-forth all green. | internal notes (Part 5) |
| 2026-09-30 | **Bug 19 / MCP-2: bogus path no longer pins a session** | `_create_binding` validates the path before acquiring; test rewritten to the new contract; live check: three tools on a missing path raise, zero sessions leased, real file opens. | internal notes (Part 6) |
| 2026-09-30 | **Bug 20 / MCP-3: single-flight binding creation** | `get_binding` lookup under the lock + per-path in-flight future; +2 tests; live: three concurrent tools on a new file lease one session. With MCP-1..3 closed, the LSP MCP P0 group is done; MCP-4 (`reuse_dirty`) remains. | internal notes (Part 7) |
| 2026-09-30 | **Bug 21 / MCP-4: clean-only reuse for LSP bindings** | `reuse_dirty=False` on the binding acquire; fake client honours the dirty rule; live: released dirty session skipped, fresh one for the next file. All four LSP MCP audit findings (MCP-1..4) now closed. | internal notes (Part 8) |
| 2026-09-30 | **Bug 22 / REPL-4: checkpoint restore soundness** | Issued-ids-only validation, `Option`-returning `Thy_Info.restore_state` + all-or-nothing `Repl_Session.restore_state`, Python honours the result and drops rejected ids, route reports the reason. +3 unit tests, live soundness smoke. Remaining open: TEST-1, SEC-1 (deferred), ENV-1, RC2-1/2. | internal notes (Part 9) |
| 2026-09-30 | **TEST-1: MCP tools smoke + HTTP security-input suites (Bugs 23, 24 found and fixed)** | `tests/test_mcp_tools_smoke.py` (both servers in-process: tool sets, descriptions, prompt, shims) and `tests/test_security_inputs.py` (78 HTTP-layer payloads via TestClient + stub manager/heap-pool overrides: ML in 5 spellings on 4 text endpoints, diagnostic denylist, import/theory-name injection, traversal, admin token). Found: theory-name injection via `enter_theory` path + two model fields (Bug 23, fixed); 13 LSP tools with empty descriptions (Bug 24, fixed). `test_mcp_comparison_fixes.py` now skips without `openai` — the suite runs with no flags: 376 passed / 2 skipped. | internal notes (Part 10) |
| 2026-10-16 | **Research: memory management + MCP memory awareness** | Read the whole memory path (cgroup gate, LRU, ML heap cap, MCP pools); found 9 gaps (G1–G9: create-time-only gate, no attribution, builds bypass the gate, MCP hoards leased sessions, 503 body lost in tools, expiry invisible, native hosts blind, no external-pressure signal, dead env keys); rebuilt the Docker image (`isabelle-pool-server:local`, Isabelle2026-RC2 — the local image was the July 2025-2 one). Owner decisions: advice MCP-side, attribution from Scala/ML, leased sessions never evicted. | `claude-work/2026-10-16-research-memory-mcp-awareness/REPORT.md` |
| 2026-10-17 | **Memory awareness implemented (builder/reviewer loop, 13 commits)** | `a1f992e` batch 1 bug fixes (G7 native fallback, G3 build gate + `ISABELLE_MAX_CONCURRENT_BIGSTEP_BUILDS`, capacity warnings, env hygiene); `663e83e` ML-side probe (`isabelle_pool_server_mem`: pid from `/proc/self`, Poly/ML stats); `d3eba17` tiers / structured 503s / `X-Memory-State` / build admit hook; `e2aaa9d` attribution + `discard_dead` + Scala `session_phase`; `41d9d9d` `/api/v1/memory`, `error_kind`, request-path death check; `87273bf` + `e422745` MCP registry, advice rules, reminders, `list_my_sessions` / `memory_status` / `release_idle`, scratch TTL, fan-out translation; `a23cd1a` + `8b3c116` + `8ba2b24` budget admission (reservation at the decision), size-aware eviction, tiered sweep, sledgehammer refused at critical, external pressure; `530e271` + `79a4f61` + `7390927` live verification and write-up. Live gates on the RC2 container incl. a lock-protected forced-pressure run through the fan-out tools with the release-then-retry recovery loop (batch 4, run 12). | plan + reviews: `claude-work/2026-10-17-plan-memory-mcp-awareness/`; builder notes + live scripts: `claude-work/2026-10-17-impl-memory-mcp-awareness/` |
| 2026-10-18 | **fill_sorries: server-side sledgehammer on the `sorry`s of a proof (builder/reviewer loop)** | `d1fc90e` stage 1a: `isabelle_pool_server_sledgehammer_fill` op (max_proofs, provers, `subgoals=N`), hosting by command index, `SessionFillMixin`, one `classify_sledgehammer` — **behaviour change:** `/sledgehammer` `success` and `/sledgehammer_at` `found` are true only for a `Try this:` line ("No proof found" was reported as success); both carry `outcome`/`method`. Stage 1b: per-session job (`POST/GET/DELETE …/fill_sorries`), tier-aware `SledgehammerSlots` (2/1/parked) replacing the fixed semaphore, patch builder, ETA, client methods. `260d78d` stage 1c: ATP attribution — the solvers hang off the gateway JVM in their OWN sessions (`bash_process` → `bash` → solver), so the sampler walks the gateway's descendants by parent link (not the process group), skips plumbing/poly subtrees, and reports `sledgehammer_mb` / `_peak_mb` / `_shared_with` per session; cleared when the solvers end (also on cancel). `aa96c6d` stage 2: LSP MCP tools `isabelle_fill_sorries` (sync, submit in document mode, poll, `continuing: true` after `ISABELLE_MCP_LSP_FILL_PATIENCE_S`) / `isabelle_fill_status` / `isabelle_fill_cancel` (never open a session; `no_fill_job` top-level 404). Stage 3: harness `--prompt-variant` (`prompts.<name>` in config.yaml, results under `runs/<system>/<name>/`, patience capped at tool timeout − 60) + the forced-pressure campaign (`live_fill.py`, `serverB_fill.sh` in the internal working notes). Open: a server-side `mode="current"` to avoid the double load per MCP call (review aa96c6d S4). |  |
| 2026-10-18 | **Zombie solver processes under pid 1** (review ed2d751 S2) | The container's pid 1 was `python -m server.app.main` (the entrypoint `exec`s it) and never reaps the solvers sledgehammer leaves reparented to it: every run adds `eprover`/`vampire`/`timeout`/`sh` zombies (`Z`, RSS 0; 77 after one campaign). They cost pids, not memory. Fix: `init: true` on the compose service (tini as pid 1) — recreate the container (`docker compose up -d isabelle-pool-server`), a `docker restart` keeps the old pid 1. Native installs: run under a reaping init or `systemd`. | `docker-compose.yml`; campaign script reports the zombie count; plan, reviews and research: internal working notes |
| 2026-10-20 | **Memory gate blind to a native cgroup limit** (memory-scaling plan review B1) | `MemoryMonitor` read `memory.current`/`memory.max` at the cgroup ROOT; on a native cgroup-v2 host those files do not exist there, so the gate fell back to `/proc/meminfo` + `MemTotal` and ignored a `systemd-run --scope -p MemoryMax=…` or unit `MemoryMax` limit (it would admit until the kernel killed a prover). Fix `62c7262`: the monitor resolves its own cgroup from `/proc/self/cgroup` and reads the v2 files there when present; the root/container case is unchanged. Native deployments (`deploy/native_setup.sh --systemd`) now get the gate for real. | `server/app/services/memory_monitor.py`; `tests/test_memory_batch3.py` |
| 2026-10-20 | **A document reset discarded the session as "prover died"** (memory-scaling smoke) | `load_document` on the reset path (`header_changed` decline of the incremental sync, or a theory-name change) restarts the session's ML process; the memory hook then compared the stale `ml_pid` and discarded a healthy session with `error_kind=prover_died`. Fix: `_reset_bookkeeping` → `forget_prover()` (pid, start time, probe time cleared; the death check falls back to the session phase and the next probe records the new pid). `backend.raw.reset()` is called in exactly one place (this path); rollback and checkpoint restore are edits on the same prover, so nothing else needs it. Also found: an edit in the whitespace right after `begin` counts as a header edit (`header_changed`) — the LSP MCP's sync falls back to a reset for it; one paragraph later the same edit takes the incremental path. | `server/app/services/session.py`, `session_memory.py`; `tests/test_memory_reset_pid.py`; `evaluation/memory_scaling/memscale/workload.py` (P5 placement) |
| 2026-10-21 | **Merge `impl-de-sorry` (fill_sorries stages 1a-3) into `Impl-memory-robustness` (builder/reviewer loop)** | `4a64f5c`: true `--no-ff` merge of `207ec06` (7 commits kept) onto `1b66ca5`. Two additive conflicts: `session_memory.py` (`forget_prover` from `ee20c6f` next to `note_sledgehammer_rss`/`clear_sledgehammer_rss`; both kept) and this work log's tail (rows re-ordered by date, one *Last updated*). `server/repl` byte-identical to `impl-de-sorry`. Checked interplay: a reset session's new poly is absent from the ATP sampler's exclude list until its next probe but is skipped by comm (`poly` in `ATP_EXCLUDED_COMMS`) — nothing to change. Verified: in-container suite 613 passed; host 634 passed + 7 Windows-only failures (incl. a `>` vs `>=` `max_total_s` boundary in `_run_fill`, owner item); `isabelle scala_build`; container recreated with `init: true` (tini pid 1) and a live smoke on the merged tree (fresh HOL session, `/sledgehammer` on a false goal -> `success=false`, fill job 1/2 sorries patched and re-verified, `sledgehammer_mb` attributed, header-change reset keeps the session, 0 zombies), reproduced by the reviewer. Docs: CLAUDE.md (fill routes/services/client methods, `ISABELLE_FILL_*` and `ISABELLE_MCP_LSP_FILL_*` knobs, tier-aware slot cap), `.env.example`. | plan, reviews, notes, live script: internal working notes |
| 2026-10-27 | **Training-metrics results (T1–T6); `axiomatization` denylisted; the report source leaves the tree** | T1–T6 ran on the server 2026-10-25..27 (census: 93 HOL-Analysis theories, 11,984 blocks, all proved; T4 890 of 890 verdicts agree with `isabelle build`; T3 restore 4 ms against 8–93 s of replay; T5 every looping step returned at its budget; T1 census work rate 8.3 at W = 32, verify-only 3,181 chunks/min). Owner decisions D16–D19 (`evaluation/training_metrics/README.md`): the splitter cuts outside every proof and before `private`/`qualified`, `census --keep-unchanged`, the PIDE MCP row runs a session per file as IPS does, no speedup across W. `axiomatization` added to the command denylist (`diagnostic_guard._DANGEROUS_RE`, test in `tests/test_input_guards.py`): a chunk that postulates an axiom and uses it was proved in-session and cold alike. Raw data: `training-metrics/` in the results repository. The technical report's source left the tree the same day (09a8801; the owner keeps it on Overleaf, last in-tree copy f6cae10); its own change history is kept with the source, not in this log. | `evaluation/training_metrics/`, `tests/test_input_guards.py` |
| 2026-10-27 | **`fill_sorries` text bypassed the command guard** (found by the report recheck, `claude-work/2026-10-27-review-report-v2/RECHECK_f6cae10.md` 3B.2) | `FillSorriesRequest.text` had no validator and `routes/fill.py` hands the text to `session.load_document` / `session.verify_chunk` directly, so with `ISABELLE_ALLOW_ML_COMMANDS` off the fill route still accepted `ML ‹…›` and `axiomatization` while every other text-taking model rejected them (confirmed by constructing the models). Fix: the same `reject_code_execution` validator on the fill model (`schemas/fill_models.py`); tests `test_fill_request_rejects_ml_and_axiomatization` and the policy-switch case in `tests/test_input_guards.py`. | `server/app/api/v1/schemas/fill_models.py`, `tests/test_input_guards.py` |
| 2026-10-27 | **The feature inventory and the mechanism prose move into the repository** | The feature inventory (until then an appendix of the report) is `docs/FEATURE_INVENTORY.md` (named `docs/experiments/2026-10-21-feature-inventory-ips-vs-pide-mcp.md` until the third review, 2026-10-27); the mechanism prose ("How the server works") is section 3 of `docs/DESIGN_CHOICES.md`; the report points to both. The E1/E3 raw tables and the E2/E4 records are `results/report-raw-tables.md` in the results repository. No endpoint named `check_batch` exists: the batch feature is the stepwise MCP's `verify_batch`. | `docs/DESIGN_CHOICES.md`, `docs/FEATURE_INVENTORY.md` |
| 2026-10-27 | **The E3 record corrected; the perspective cost reproduced on IPS; the qIsabelle lineage claim dropped** | Record correction from the E3 per-second samples: the PIDE MCP B provers that left the count at the 12th and 13th sessions were reclaimed (alive at 16 MB resident, `oom_kill` 0), and the four kills during the 14th load took four JVMs with their four provers (the table said "3 provers", the log said "began killing"). Perspective check on the local container (Isabelle2026, 16 GB, four HOL sessions on the E1 theory, proof-state output off): IPS provers 816–819 MB PSS with the empty visible range, 1,007–1,176 and 665–1,251 MB over two repeats with the full range; the Scala patch was reverted and the pool probed. qIsabelle is a `Toplevel` REPL (last commit 2024-06, Isabelle2024) and PIDE MCP's repository and preprint never mention it, so the qIsabelle-to-PIDE-MCP lineage claim was dropped; the branch-cost comparison has no external baseline. Artefacts: `claude-work/2026-10-27-review-report-v2/`, results repo `results/perspective-check/`. | `docs/experiments/2026-10-20-memory-scaling-ips-vs-pide-mcp.md`, `docs/FEATURE_INVENTORY.md` |
| 2026-10-28 | **Corrections after the fourth review: the T1 figure without the CPU axis, 690 builds, medians, the PSS fit's intercept, per-prover memory, the crossover** | Figure code: `trainmetrics.analyze` draws the T1 figure without the CPU axis and names its lines; `analyze_t4.build_times` counted the three blocks with no fact name as builds (690, not 693; the README and the snippet corrected). Data facts: the T1 series and figure are medians over three repeats, not means; the host-used intercepts of the memory fits sit 0.55–0.68 GB below the PSS intercepts in all nine series while the slopes agree within 1 %, so PIDE MCP B's negative "fixed cost" was a measurement offset, not a property of the tool (sessions per 100 GB on PSS: IPS 111/91/77, PIDE MCP A 78/66/67, B 38/33/28); the per-prover figures recomputed from the per-second samples (cell medians: PIDE MCP A 963–1,284 MB on HOL, IPS 803–809); the PIDE MCP A / IPS crossover is at two to four sessions, not eight; the metis incident of the July comparison was Isabelle/Q's (`docs/experiments/2026-07-16-mcp-comparison-mathd276.md`), not IPS's. Code facts restated: `release_session` keeps the prover and returns the session to the pool, only `close_session` discards it; PISA and qIsabelle keep named states, so a branch from a saved state is not a replay there. Artefacts: `claude-work/2026-10-27-review-report-v2/prover_pss2.py`, results repo `training-metrics/plots/t1_throughput.png`, `REPORT_SNIPPET.md`. | `evaluation/training_metrics/README.md`, `docs/experiments/2026-10-20-memory-scaling-ips-vs-pide-mcp.md` |
| 2026-10-29 | **The PIDE MCP row paired with IPS's blocks for the per-call comparison (D20); the driver's closing `end` fails a block that opens an instantiation** | The PIDE MCP row of T1 replayed the same blocks as IPS at the same 0.1 s resolution, so the two pair by block hash: at one worker 2,985 blocks in both rows, 2,966 proved under both (1 timed out, 18 proved under IPS only), 1,479 s under IPS against 1,443 s under PIDE MCP (within 3 %, 12 ms per call against the 0.1 s poll; medians 0.41 against 0.37 s; 57 % of the pairs within one poll; a single command 0.34 against 0.31 s on average); at eight workers IPS 11 % shorter, with eight workers sharing one PIDE MCP process. `analyze_pide.pair_latency` writes `t1_pide_latency.csv` (W 1 and 8, by chunk size) and, from 2026-10-30, `latency_quantiles` writes the quantiles of both tools' times to `t1_pide_latency_quantiles.csv` (the data of the report's distribution figure); both regenerate with `20_analyze.sh`. The 18 blocks proved under IPS only: three that name their own theory (D13), two that open an `instantiation`, which the driver's loop fails because it closes the text with `end` after every edit, so the instance proof is missing (the bad count falls again at the block that brings it, also counted as failed), and 13 after those in the same theories; at eight workers 86 of 24,702 verified blocks are instantiation-related. Effect: PIDE MCP's throughput understated by about 0.4 %, the paired comparison unaffected (such blocks are excluded), the memory experiments untouched (the memscale driver loads whole theories). Stated in the driver's docstring, the generated snippet and D20. | `evaluation/training_metrics/trainmetrics/analyze_pide.py`, `drive_pide_chunks.py`, `README.md` (D20); results repo `training-metrics/tables/t1_pide_latency*.csv`, `REPORT_SNIPPET.md` |
| 2026-11-04 | **The LSP MCP can start on the session image a file's imports name (`ISABELLE_MCP_LSP_FIELD_FROM_IMPORTS`); the server's `suggested_field` picks the largest distribution image** | Owner's change, reviewed and tested in `claude-work/2026-11-04-review-field-from-imports/` (live on the local container: `HOL-Library.Multiset` bound in 6 s instead of 51, `HOL-Computational_Algebra.Primes` in 5 s instead of 74; an image the server lacks is built inside the acquire, HOL-Combinatorics in 59 s). The preference order (HOL-Probability > HOL-Analysis > HOL-Number_Theory > HOL-Algebra > HOL-Computational_Algebra > HOL-Combinatorics > HOL-Library, else the first dotted import's session; path imports excluded) lives in `theory_parsing.suggested_field`, so `POST /parse_theory_header` is the one definition; the LSP reads it from the parse response for bindings and for both scratch paths (`isabelle_multi_attempt`, `isabelle_run_code`), and with the knob off sends `ISABELLE_MCP_LSP_FIELD` (`HOL`), which until now was never applied to bindings. |  |
| 2026-11-09 | **Sledgehammer wall budget: fixed 30 s grace made long runs fail as HTTP 500** (nearAI_Isabelle plain-arm P2 run; `claude-work/2026-11-09-sledgehammer-timeout/`) | The P2 run saw 148 s for `timeout_s=120`, then two runs past the fixed 150 s wall, which answered HTTP 500 and made the client retry with a longer ATP budget against the same grace (moved here from `core/budgets.py` on 2026-11-27). The ML `timeout` bounds each prover, not preplay/minimisation; both walls (Scala overlay budget, Python future wait) were `timeout_s + 30 s`, and the builtin `TimeoutError` they raised bypassed `handle_session_error` (generic 500). Now `grace = max(30 s, timeout_s/2)` on both sides (`sledgehammer_budget.py`, `Backend_Probes.sledgehammer_grace_ms`), the Python wait outlasts the Scala budget, the tip sledgehammer answers a "timed out (budget ...)" line instead of raising, and `BackendTimeout` (a `SessionError` + `TimeoutError`) maps to 504 with the message. +4 tests (`tests/test_sledgehammer_timeout.py`); live before/after on the local container (t=60: 56 s -> 52 s; t=120: 100 s, both 200). |  |
| 2026-11-10 | **Staged `fill_sorries`: try0 before the hammer, nitpick verdicts, isar retry, intro-splitting with a second pass, sibling sessions** (nearAI_Isabelle pass 1: 1,393 sorries, 73 % closed, most by simp-class methods bought with 30 s of sledgehammer each; failed rows said only `none`; 0 Isar proofs in 921 fills; six problems; above 90 % closed on well-stated leaves; the model could not tell a false leaf from a hard one (moved here from `fill/fill_stages.py` on 2026-11-27); `claude-work/2026-11-09-sledgehammer-timeout/live_fill_stages.*`) | New ML query `isabelle_pool_server_fill_probe` (REPL.ML: subgoal text, conclusion shape, `intro` leaf count, try0 with a closes-all-goals guard, nitpick when try0 fails); `sledgehammer_fill` takes an isar flag; Scala `fill_probe_at_command_json` / `sledgehammer_at_command_isar`; Python `fill_stages.py` (stages, split skeleton `apply (intro conjI impI allI ballI iffI)` + `subgoal sorry` x K + `done`, second pass on the `subgoal`-hosted leaves, revert when none proved, sibling sessions bounded by the slots); request fields `try0_s` (5) / `nitpick_s` (10) / `isar` / `split` / `parallel`; rows carry `stage`, `goal`, `shape`, `split {k, proved}`, `nitpick`; outcome `false` for a genuine counterexample; status carries `stages`. MCP tool and client pass the options through. +13 tests (`tests/test_fill_stages.py`). Live: 4-sorry job in 66 s -- 2 by try0 (0 hammer s), 1 `false` (nitpick genuine, 0 hammer s), 1 conjunction split 2/2. |  |
| 2026-11-10 | **Repository restructure: the earlier prototypes leave the repository; README rewritten** | Removed `archive/previous-works/`, `archive/isabellegym2/`, `archive/install.sh`, `evaluation/local_gym/`, the gym baseline timing CSVs and `examples/draft.md` (unpublished prototypes and their baselines; their benchmark runs stay in `evaluation/results/`); the deprecated client alias is gone; the MCP servers read `ISABELLE_MCP[_LSP]_SERVER_URL` (the old `..._GYM_URL` name still works); the old project name is scrubbed from living documents (historical identifiers in this log stay). README cut to the essentials; the MCP walkthrough, memory protocol, configuration table and smoke test moved to `mcp_servers/README.md`, operations and troubleshooting to `deploy/README.md`; a closing section relates this server to Isabelle-MCP, Isabelle/Q, Isabelle-PIDE-MCP and Qiyuan Xu's pipelines. |  |
| 2026-11-11 | **Three defects from nearAI_Isabelle's rep-1 pass (`docs/rep1-analysis-2026-11-11.md` there): fill text not in `\<name>` notation, `skipped` for a running job's unreached sorries, a dead scratch session handed out once** | (1) Sledgehammer's rendered method (`‹x ≤ a n›`) was spliced into `patched_text` while every other output is ASCII-normalised; an agent that re-typed it as `\<le>` had the identical line refused by a byte comparison (4 of 22 refusals in that pass). `unicode_normaliser.ascii_output` (gated by `ASCII_OUTPUT`, same table) now covers the fill method, the try0 command, the goal and the nitpick text; `GET /api/v1/symbols` + `PoolAsyncClient.symbols()` serve the table so clients compare text with it instead of a copy. (2) A status snapshot labelled unreached targets `skipped`, the word the final result uses for a budget skip; they are `pending` while the job runs, and a cancelled job gives its untried sorries a reason. (3) `run_code`/`multi_attempt` answered `session_gone` eleven times in that pass when the warm scratch session had died since its last use; `LspPool.with_scratch` retries once on a fresh session (404/410 only). Tests: `test_symbols_ascii.py`, `test_fill_pending.py`, three in `test_mcp_lsp_server.py`; live on the Docker server: goals and methods ASCII, `/api/v1/symbols` 439 entries. |  |
| 2026-11-13 | **Scala backend review; REPL-12 (Bug 27) and the Phase 1 comment/config fixes** | A full read of `server/repl` and its Python callers, reviewed in four rounds (incl. the ZhichengHui fork, `d513626`), gave tracker rows REPL-11…16, FILL-1, SRV-13 and the main-class line of REPL-9 (`3af6833`). Owner decisions: fixes before the fork merge (D7); D3 for REPL-12. Done: REPL-12 — two Protocol entries, every backend call path typed, `tests/test_backend_protocol_drift.py` (`b316ad7`); REPL-15 stale overlay-era comments (`64279ff`); REPL-16 the `overlay_query` invariant (`7931485`); REPL-9 `main = repl.Gateway_App` (`3d99a44`). Open: REPL-11 (Phase 2: D1, D1-C, D1-R2), REPL-5 (D4a), FILL-1 (D5), SRV-13 (D6), REPL-13/14 and the REPL-6 cache (after the merge). | internal notes (2026-11-13 plan and impl) |
| 2026-11-15 | **Phase 1 of the Scala backend round merged into `main`; tracker triage** | (Taken off `main` again on 2026-11-17 on the owner's word; see that day's rows.) Owner decision: merge Phase 1 now (`82e9115`, `--no-ff`; the branch and `main`'s build-kill fix `c723e06` touch disjoint files). After the merge: 886 passed, 8 skipped; the container restart (which also cleared two provers leaked by the REPL-18 live check) needed no Scala rebuild, and the Phase 1 live smoke passed. REPL-15 and REPL-16 closed as `verified` on the owner's acceptance of build and smoke evidence (comment-only changes, no regression test possible). Rows REPL-11, FILL-1 and SRV-13 record the owner's decisions (D1, D5, D6). New rows from the 2026-11-14 consolidation study's Python-side findings (P-1 to P-11): SRV-15 to SRV-22, CLI-2, MCP-8, MCP-9, and DOC-4 for the `CLAUDE.md` drift; triaged to after this round. SRV-14 stays reserved for the audit's Part 2. | internal notes |
| 2026-11-15 | **Scala backend round, steps S0–S16 (Bugs 28–38; Bug 12 corrected by SRV-24)** | On branch `impl-scala-backend-fixes`, one commit per step after the owner's "implement": the opt-in live layer `tests/live/` (TEST-2, `d86af31`); the Py4J token (REPL-28, Bug 29); the ML guard census (SRV-24, `8f90c7b`); the fork pick `f9b8bd4` for prover reaping (Bug 28); empty Isabelle preferences and `ips_build` (REPL-33, Bug 30); the D1/D12 probe and wait rules (Bug 31); poisoning, the request cap and bounded waits (Bug 32); severities and own-command output (Bug 33); Sledgehammer's own outcome (Bug 34); whole-node sync reports, header errors, own facts first (Bug 35); no reset before validation, fill chunk mode removed (Bug 36); one fill job per session (Bug 37); the bound on kept document runs (Bug 38). Not done: SRV-25 (S3f) stopped by its stop rule (an honest `code_pred [inductify]` also yields a `skip_proof` fact), an owner decision. Final counts: host suite 1087 passed, 76 skipped; `mypy -p server` 395 → 367; live layer 40 passed. Not merged into `main`. | internal notes (2026-11-15 round 2) |
| 2026-11-16 | **Scala backend round 3, FIX_PLAN_V4 U0–U16 and SRV-34 (Bugs 40–47)** | On branch `impl-scala-backend-fixes` from `898d42e`, one commit per step after the owner's "file them, then implement": tracker rows and the `API_models.py` split (U0); the strict guard's quoted, escaped and antiquoted ML (U1, SRV-24); every `isabelle` child gets only the OS basics, token and settings on stdin (U2, REPL-34); a step's own commands and the theory's own `end` (U4, U5); failed reconstructions not proved (U6); poisoned sessions, kept runs, outdated snapshots, waits, lock before slot, phase reads (U7–U12); big-step `field`/`theory_name` validation and the strict check theory (U3, U14); CORS, bind, read-only mount, the Unix socket and the permissive default with `ml_mode` (U15); small-step strict with `used_sorry` and `oracles` in both modes (U16); the sweep skips a session in use (SRV-34, owner's word). Full live layer at the end: 108 passed. Not pushed, not merged | internal notes (2026-11-15 round-3 implementation; 2026-11-13 plan folder: `FIX_PLAN_V4.md`, `PENDING.md`) |
| 2026-11-16 | **Fix round for the round-3 review, V1–V11 (Bugs 48–51)** | On `impl-scala-backend-fixes`, one commit per step after the owner's "Implement now": big-step refuses Isabelle's global theory names (V1, IR-20); unnamed goals read with Isabelle's statement grammar (V2, IR-18, IR-39); a failed proof is a row of the walk (V3, IR-21, IR-22); strict rolls back every failed step and the door also reads PIDE's spans (V4, IR-19, IR-24, IR-38, owner O15 (a)); strict documents reset on anything unvouched (V5, owner Q1); fact names stay in the prover (V6, IR-37); poisoned sessions (V7, IR-23, IR-29); the admin page without its token (V8, IR-26, owner O17 (a)); hosts, snapshots and read waits (V9, IR-30, IR-33, IR-34); slot waits and the wait table (V10, IR-31, IR-32). Not changed: IR-25 (O16), IR-27 (O18), IR-28 (O19). Not pushed, not merged | internal notes (2026-11-16 fix round; plan folder `REVIEW_IMPL_ROUND3.md`, `REPLY_REVIEW_IMPL_ROUND3.md`) |
| 2026-11-17 | **Fix round for the fix round's review, W1–W9 (Bugs 52–53)** | On `impl-scala-backend-fixes`, one commit per step after the owner's "Implement W1–W9" (O21 "success: false", IR-44 "New field", merge after the round): a strict document keeps Isabelle's errors with `report: false` (W1, IR-41); the strict verdict wins over a probe failure, rolled-back reads are void (W2, IR-42, IR-50, IR-51); `close()` skips a cancelled queued job, which had left the prover running (W2a, found while gating); the sweep judges a prover under a parked fill step (W3, IR-43); a step must start at a token boundary (W4, IR-40, IR-24); the walk's edge cases (W5, IR-45, IR-46, IR-48, IR-49); `failed_proofs` (W6, IR-44); the fill reload is checked, outdated rows say why, one busy flag per job (W7, IR-47, IR-53, IR-56); 409 `snapshot_outdated` and `sledgehammer_slots_busy`, snapshot waits in report waits, the Protocol rule (W8, IR-52, IR-54, IR-55, IR-57); `esc` and CLAUDE.md's lease paragraphs (W9, IR-58, IR-59). Evidence `claude-work/2026-11-16-impl-round3-review2-fixes/NOTES.md`. Not pushed, not merged | internal notes (2026-11-17 fix round; plan folder `REVIEW_IMPL_ROUND3_ROUND2.md`, `REPLY_REVIEW_IMPL_ROUND3_ROUND2.md`) |
| 2026-11-17 | **`main` moved back; fix round for the W round's review, X1–X3 (Bug 54)** | Owner: "these commits should not be in main, the main version should be where the fix has not started": local `main` moved back to `c723e06` (= `origin/main`, the owner's build-kill fix), so the merges `82e9115`, `38310a2`, `898d42e` and the fast-forward to `710a058` are off `main` and stay on `impl-scala-backend-fixes`; nothing was pushed. Owner's order: the experiments and the repo restructure are built on top of the fix, and all of it reaches `main` once the experiments pass and the restructure is done. Then, on the owner's "fix": a step the backend did not keep reads no flags (X1, IR-60, Scala `Repl_Result.in_node`); a failed split-pass reload ends the fill job `error` with its reset in `error`, its results kept (X2, IR-61, owner "Error, keep results"); records (X3, IR-62). Gates: host 1443 passed / 193 skipped, mypy 375, `scala_build` OK, the full live layer 157 passed (154 before, plus the three IR-60 cases). | review `REVIEW_IMPL_ROUND3_ROUND3.md`; internal notes |
| 2026-11-17 | **The caller-reporting audit and its fix rounds K1, C1–C4 (Bug 55)** | Owner: "all the tool call should clearly report to the caller why it is not successful or why nothing is done". A read-only audit by four reviewers (HTTP, services, Scala/ML, MCP/client) gave 91 rows, merged into 47 findings, the worst reproduced live (two reviewer claims corrected by the live probes). Owner's answers: structured `state`/`retry` fields, a rejected header rolled back in both modes, a rollback past a document load refused, implement all rounds. K1 the contract and its guard test; C1 success-shaped no-ops and wedged sessions; C2 ended sessions, backend errors, texts; C3 fill, heap, big-step, checkpoints; C4 the MCP servers and the client. Departures: `retry` gained `check_state`; the memory 503's tier is `memory_state`. Gates: host 1530 passed, mypy 358, `scala_build` OK, the full live layer after each server round (174 passed after C3). | audit, plan and evidence: `claude-work/2026-11-17-plan-caller-reporting-and-features/`, `claude-work/2026-11-17-impl-caller-reporting/` |
| 2026-11-19 | **The merge gate: F3–F14 of the full-operation audit (Bug 56)** | Owner: freeze the step-by-step strict mode (F1, F2 recorded as SRV-36, SRV-37), fix the mode-independent findings, each with a light regression test. Twelve findings, one commit each (F7 in two): fill split and parallel jobs, eval counting, the arbiter's mode and gate, the turnkey bind, the build kill, the live layer's close, four contract answers. Light gates only; nothing heavy run. | `claude-work/2026-11-19-impl-full-operation-fixes/` |
| 2026-11-20 | **The re-audit's round G1–G6 (Bug 56)** | The reviewer's re-audit of F3–F14 found the branch not yet ready (`REVIEW_FULL_OPERATION_ROUND2.md`, `BUILDER_BRIEF_2026-11-20.md`). On `impl-scala-backend-fixes`, unpushed, one commit per item, each with a light test that failed first: the gate removed (G1), the arbiter's exact target name and `\<proof>` (G2), the fill cancel's bound and late helper release (G3), split spans (G4), the missing tests (G5, each killing its mutation), a reset load's `output`, big-step's `mode` and the docs (G6). Records: UPSTREAM-1, IR-36 (note), EVAL-3, SRV-43. Gates: host suite, mypy, the permissive light pass | `claude-work/2026-11-20-impl-premerge-fixes/` (NOTES.md, the before/after runs, `g5_mutations.txt`) |
| 2026-11-20 | **This file tidied up; bugs carry their review** | Owner: "doc cleanup update the bugs that has been reviewed, new commits of bugs that have not been reviewed stay open". The work log is one table again (25 blank lines between rows had cut it, so the rows from 2026-09-21 on showed as text), four cells per row, in date order; the tracker's rows are in order, the Fix commit and Test columns are filled, and eight rows later rounds had fixed or made moot are brought up to date (SEC-1, SRV-17, SRV-18, MCP-8, CLI-2, RC2-1, RC2-2, ENV-1; SRV-15 and DOC-4 partly); Bugs 27–55 name the review that read their commits; Bug 56 and its rows FILL-6, FILL-7, SRV-39, SRV-40 and EVAL-2 are open until the review of G1–G6; Bug 51 notes what Bug 56 changed; the front matter, the contents and a broken link; AGENTS.md's SEC-1 paragraph | `claude-work/2026-11-20-docs-issues-cleanup/` (the script, the table and link checks before and after) |
| 2026-11-20 | **The isolation and results round (Bug 57)** | The reviewer's brief `BUILDER_BRIEF_ISOLATION_ROUND.md` after verifying the documentation findings: Part A (isolation: J11, J11b, J-N1 with the owner's option (a), J-N2, M3) and Part B (results: M14, M-N3, P6, P2, J1–J4, J10, J12, M8, P3–P5), one commit each (`c897cd2` to `32a8564`, two of them by helper builders in worktrees, cherry-picked), each with a light test that failed first; Part C recorded for after the merge. Gates: host suite, mypy, the permissive and the strict light passes | `claude-work/2026-11-20-impl-isolation-round/` |
| 2026-11-20 | **The isolation round, round 2 (Bug 57)** | The reviewer's re-audit found B2, B6 and B7 incomplete; the brief `BUILDER_BRIEF_ISOLATION_ROUND2.md` (owner: the set, Q1; a big-step timeout without its full time is a server error, Q2 = (c)): the session lock (ISO-2, ISO-1, ISO-3), scoring (FILL-5, FILL-6, P7, Q2, FILL-8 in part), the fill job's time limit (FILL-3, FILL-2, FILL-4, FILL-1, FILL-9), the LSP MCP (MCP-4, MCP-1, MCP-2, MCP-3), big-step admission (BIG-2, B9's gap); one commit each (`58ac30d` to `ececa42`; the LSP and big-step items by helper builders in worktrees, cherry-picked), each with a test that failed first. Gates: host suite, mypy, the permissive and the strict light passes | `claude-work/2026-11-20-impl-isolation-round2/` |
| 2026-11-20 | **The owner's decisions on round 2 (Bug 57)** | Round 2 left nine items; the owner decided them (PENDING): a memory error is undone, answers 503 and suspends every session (1); B3's allowance relative (2); no automatic retry, the `retry` word `unknown` (3); the heap's first memory check bounded (4); weak references and an idle release in the MCP servers (7, 8); the arbiter stops on an answer with no `retry` (9); the worktrees removed (10). One commit each (the evaluation and MCP items by helper builders in worktrees, cherry-picked), each with a test that failed first. Gates: host suite, mypy, the permissive and the strict light passes | `claude-work/2026-11-20-impl-round2-decisions/` |
| 2026-11-21 | **Round 2 fixes (Bug 57)** | The re-audit of round 2 and the decisions round (`REAUDIT.md`: H1, EVAL2-2 High) and the brief `BUILDER_BRIEF_ROUND2_FIXES.md` (owner: 1 (a), 1-ii (a), 2 (a), 3 and 9 the reviewer's, 8 re-decided as a memory safety net, Part F before the merge): decision 1 revised (A1–A8), the memory answers and endpoint (B1–B6), the client's big-step wait (C1), the evaluation harness (D1–D6), stdio, mutants, timing tests and FILL2-10 (E1–E4), the safety net's L1, L9, L10 and facts (F1–F6). One commit per item (the evaluation, MCP, safety-net facts and E4 parts by helper builders, cherry-picked or in the checkout), each with a test that failed first. Gates: host suite, mypy, the size gate, the permissive and the strict light passes | `claude-work/2026-11-21-impl-round2-fixes/` |
| 2026-11-23 | **Second fix round (Bug 57)** | The re-audit of the round 2 fixes (`REAUDIT.md`: SORRY3-1, -2, -4 and MEM3-1 High) and the brief `BUILDER_BRIEF_ROUND2_FIXES2.md` (owner: every recommendation): E4's check on the closed theorem with a final check of `patched_text` (A1–A6), big-step memory from process facts and the memory facts (B1–B6), the fill job's stop (C1–C3), the harness (D1–D6), the MCP (E1–E3), the safety net (F1–F7). One commit per item (the E4, harness and MCP parts by helper builders, cherry-picked), each with a test that failed first. Gates: host suite, mypy, the size gate, the permissive and the strict light passes | `claude-work/2026-11-23-impl-round2-fixes2/` |
| 2026-11-23 | **Third fix round (Bug 57)** | The re-audit of the second fix round (`REAUDIT.md`: FILL4-1/SORRY4-1 High; regressions SORRY4-2, MEM4-1) and the brief `BUILDER_BRIEF_ROUND2_FIXES3.md` (owner: open item 1 = (a), SORRY4-1 = (a), SORRY4-2 = (a), accept all): the sorry rule (A1–A5), memory and the safety net (B1–B4), the MCP servers and the harness (C1–C5). One commit per item (Parts A and C by helper builders, cherry-picked), each with a test that failed first. Gates: host suite, mypy, the size gate, the permissive and the strict light passes | `claude-work/2026-11-23-impl-round2-fixes3/` |
| 2026-11-23 | **Fourth fix round (Bug 57)** | The re-audit of the third fix round (`REAUDIT.md`: FILL5-1 and FILL5-2 High; SORRY5-1, SORRY5-2, FILL5-3, MEM5-3 Medium) and the brief `BUILDER_BRIEF_ROUND2_FIXES4.md` (owner: Q1 (a), Q2 (a), Q3 (a), Q4 all accepted): the sorry rule (A1–A7), memory (B1–B6), the MCP servers and the harness (C1–C5). One commit per item (Part A by an ML and a FILL helper, Part C by an MCP helper, cherry-picked), each with a test that failed first. Gates: host suite, mypy, the size gate, the permissive and the strict light passes | `claude-work/2026-11-23-impl-round2-fixes4/` |
| 2026-11-24 | **Fifth fix round (Bug 57)** | The re-audit of the fourth fix round (SORRY6-1, FILL6-1, FILLEND6-2 High) and the brief `BUILDER_BRIEF_ROUND2_FIXES5.md`. Its re-audit found SORRY7-1 and SORRY7-2 High; the owner stopped the loop and asked for an investigation of the sorry check and of memory | `claude-work/2026-11-24-impl-round2-fixes5/` |
| 2026-11-24 | **The replacement round (Bug 57)** | Design A of the sorry check (Isabelle's own two records; owner: "Adapte A") and the memory redesign M1–M5 (no release ledger, one plan function, one GC at a time, the JVM step; `docs/MEMORY.md` the one source), the old code removed. Its re-audit: MEM8-1, LEMMA8-1, LEMMA8-2 High | `claude-work/2026-11-24-impl-round2-fixes6/` |
| 2026-11-25 | **The seventh round (Bug 57; the reviewer as implementer)** | Owner: "approve and you build these" (D1–D5). Items 1–11: FILL-58 to FILL-63, SRV-99 to SRV-101, TEST-13; each with a test that failed first (the Lows' tests checked against mutants); harness re-recorded in three modes, jar rebuilt | `claude-work/2026-11-24-impl-round2-fixes7/` |
| 2026-11-25 | **Merge `impl-scala-backend-fixes` into `main` (owner R1 "a")** | After the seventh round's re-audit (no High) and the owner's answers (the closing pass `a6e7a81`, decision 2 `c9e6a9b`, the late-proof rule `ed6a0d8`, decision 3 `a2bb469`, the 600-line cap removed `29dc805`), the branch is merged into `main` (`--no-ff`) with its open items as tracked rows; Bug 57 stays open. Gates at `29dc805`: host suite 2479 / 0, mypy 354, permissive light pass 107 / 0, strict light pass 106 / 0. The restructure follows on a new branch, one phase at a time (`claude-work/2026-11-25-plan-ips-restructure/PROPOSAL.md`); the memory design (B) is recorded for it (`claude-work/2026-11-25-plan-memory-simplify/PROPOSAL.md`) | `claude-work/2026-11-25-merge-gates/` |
| 2026-11-25 | **Restructure phase 0 and phase 1 part 1 (branch `restructure-phase01`)** | The owner's decisions R1–R3 and "remove dead code in phase 0" (`claude-work/2026-11-25-plan-ips-restructure/BUILDER_BRIEF_PHASE01.md`): the gates first (recursive walks; Import Linter 2.16 with the package boundaries and the layers, five crossings left in `ignore_imports`); the dead code removed (REPL-13, REPL-14, SRV-21, the router's and `api/v1/memory_hooks.py`'s re-exports, `_create_session`'s unreachable second pool check); every component but sessions and memory moved into its own package under `server/app/` (heaps, bigstep, strict, sorry_check, automation, fill, gateway, smallstep), the Scala sources into folders by function; `docs/MOVED_PATHS.md` maps the old paths. Behaviour-preserving: host suite 2485 / 0 (+6 tests, −1 of a removed shim), mypy 304, permissive light pass 107 / 0, strict light pass 106 / 0. Not pushed; reviewed before part 2 | `claude-work/2026-11-25-impl-restructure-phase01/` |
| 2026-11-25 | **The memory round: design (B) into `memory/` (restructure step 9; branch `memory-round`)** | The owner's design (B) ("Keep the 12 core design recorded") and sub-decisions ①–⑤: the suspension, the GC lever (L1 and the JVM step), the size estimates and the plan's counted closes, the slots' tier shrinking and the overlay heap probe removed (SRV-104, SRV-105, SRV-107, SRV-108, SRV-109; 28 rows marked superseded); admission on a fresh reading, creates one at a time, one relief procedure; the fork's `Heap_Watch` ported with the pid asked once at start; the memory core moved into `server/app/memory/` (SRV-106); `docs/MEMORY.md` rewritten; a light pressure test (TEST-14). Each change tested first; removed names listed in the round's NOTES | `claude-work/2026-11-25-impl-memory-round/` |
| 2026-11-26 | **The prover-death replacement round (branch `memory-round`, after `8b9504d`; awaiting review)** | The owner's compromise "a" and decisions 1–5: one record and one pure judge for a dead prover (`memory/prover_judge.py`), called by every path; detection kept in the memory hooks; the 13 read routes hooked; the kill rule B with the OOM-kill count against the last sighting alive; Poly/ML's memory exit over the prover's life with a switch-back rule; the gateway asked first, its kill in its own field; the fill loads' facts as fields; the MCP's words for every shape (SRV-117–SRV-120, MCP-41; their rows open until review). Tests first, one commit per item (R1–R12); removed names in the gate | `claude-work/2026-11-26-impl-prover-death-answer/` |
| 2026-11-27 | **The prover-death fixes round (branch `memory-round`, after `0222ca0`; reviewed, `2026-11-27-review-prover-death-fixes/REVIEW.md`: no High, RF-1 fixed in `9d9cfb8`; merged into `main` at `11ad37b`)** | The owner's compromise set and decisions Q1 (keep the stricter life window), D3 ("a") and D4 ("a") (`claude-work/2026-11-26-plan-prover-death-fixes/BUILDER_BRIEF_PROVER_DEATH_FIXES.md`): P1 the tests as the spec, P2 the gates (the mixin AST check, the derived removal gate), P3 the second decision paths removed (R-3, R-9, R-13), P4 a sighting is a prover the kernel does not record as dying (R-1, R-11), P5 `killed_by` from the record (R-12), P6 a call whose session the server already ended answers that end (R-10), P7 a reset whose new prover did not start, inside the hooks (R-8), P8 the MCP (R-2, D4, R-14), P9 the docs (R-5, R-15). Rows SRV-121 to SRV-124, MCP-42, TEST-17, DOC-8; Bug 57 stays open. | `7e99a63`..`9a9c04a` | `claude-work/2026-11-26-impl-prover-death-fixes/` |
| 2026-11-27 | **Restructure steps 10 and 11 (branch `restructure-steps-10-11`; reviewed, `2026-11-27-review-restructure-steps-10-11/REVIEW.md`: no finding; merged into `main`)** | The owner's "4. go 5. go" (`claude-work/2026-11-27-plan-restructure-steps-10-11/BUILDER_BRIEF_STEPS_10_11.md`), behaviour-preserving: step 10 (`fa454bf`) the session pool into `server/app/sessions/` (`session_manager.py`, `session_manager_helpers.py`, `reap.py`, `session_class.py`; `services/` gone) and `discard_dead` from `memory/memory_policy.py` into the pool (`SessionManagerHelpersMixin`), so the Import Linter exception `memory_policy -> services.reap` left the gate (two left, for phase 2); step 11 (`add2b10`) `dependencies.py` folded into `api/v1/deps.py` and `API_models.py` split by route module (`session_models.py`, `execution_models.py`, `inspection_models.py`, `positional_models.py`, `checkpoint_models.py`, `field_validators.py`), its re-exports removed. `docs/MOVED_PATHS.md` maps the paths. End gates: host suite 2961 passed / 289 skipped / 0 failed (as at `11ad37b`), mypy 300 (302), Import Linter 4 kept, the OpenAPI document identical, permissive light pass 107 / 0, strict light pass 106 / 0 (the permissive server restored). Notes: `claude-work/2026-11-27-impl-restructure-steps-10-11/NOTES.md`. |
| 2026-11-27 | **Restructure phase 2: composition instead of mixins (branch `restructure-phase2`, from `629719f`; reviewed, `2026-11-27-review-restructure-phase2/REVIEW.md`: no High or Medium, the stale names fixed in `2990d8c`; merged into `main`)** | The owner's "1, 2, 3 should be a non-stop run" (`claude-work/2026-11-27-plan-phase2-composition/BUILDER_BRIEF_PHASE2.md`; decisions D1–D8), behaviour-preserving, one commit per step: the session's reset settles a new lease's owed reset and an operation's start and end is a session hook, so `ignore_imports` is empty (P2.1, P2.2); the manager's mixins became components held by `SessionManager`, each reading its host through a Protocol (`BackendReaper` `sm.reaper`, `AtpAttribution` `sm.atp`, `MemoryPolicy` `sm.memory_policy` with `memory/memory_host.py`, `FillJobs` `sm.fill`, `GatewayLife` `sm.gateway_life`, `Sweep` `sm.sweep`; `SessionManager` has no base class), the session's (`FillQueries` `session.fill_queries`, `ProverMemory` `session.prover`) and the MCP's (`ScratchPool` `LspPool.scratch`; `GymClientMixin` -> `GymPool`). No `*Mixin` class is left in `server/` or `mcp_servers/` (the client SDK's four parts stay, D5). New gates: no mixin class, the hosts' Protocols implemented by the pool (`tests/test_host_protocols.py`), a ratchet of the remaining guards on a pool or a session (`tests/test_guard_ratchet.py`, 48). `docs/MOVED_PATHS.md` maps every moved member. Gates: host 2962 passed / 288 skipped / 0 failed at every step and 2974 / 288 / 0 at the end (the 12 new gate tests), mypy 300 -> 257 with no new message, Import Linter 4 kept, the OpenAPI document identical. Notes: `claude-work/2026-11-27-impl-restructure-phase2/NOTES.md`. |
| 2026-11-27 | **Restructure step 13: the ML files (branch `restructure-step13`, from `bc58d32`; reviewed, `claude-work/2026-11-27-review-restructure-step13/REVIEW.md`: no High or Medium, four Low fixed in `63dddfe` (the record's pin covers the staged default theory, the harness helper on any host python3, the theory folder must be writable, one design-notes sentence); merged into `main`)** | The owner's 1a = M1 and 1b = (c) (`claude-work/2026-11-27-plan-restructure-step13/BUILDER_BRIEF_STEP13.md`), behaviour-preserving, one commit per step: S1 (`428e631`) `server/repl/thys/init.thy` is the one list of ML files: the default theory `IsabelleREPL` is generated from it (`ThyInit.gen_default`, the same name, path and imports; the tracked file deleted and ignored), a wrapper is written only when its text differs (a temporary file and `os.replace`), the three unused Scala `IsabelleREPL` defaults are gone (`Repl_Session` refuses an empty list), and the sorry-check harness stages its base theory from `init.thy` (`tests/ml_harness/ml_template.py`); S2 (`34dbf20`) `REPL.ML` split into `IPS_Text`, `IPS_Sorry_Check`, `IPS_State_Queries`, `IPS_Sledgehammer`, `IPS_Fill_Probe`, `IPS_Prover_Pid`, `IPS_Strict_Queries` (each query registered beside its code, bodies moved statement for statement), the record's pin over every file `init.thy` loads, `tests/test_ml_files.py`; S3 the docs (`docs/MOVED_PATHS.md`, `docs/DESIGN_CHOICES.md` 1.17). Gates: the harness printed the record's 489 CASE lines exactly after S1 and after S2 (the re-record changed only the pin), host suite 2987 passed / 288 skipped / 0 failed, mypy 257 / 107 (the same sets), Import Linter 4 kept, the OpenAPI document identical; the live passes on the recreated container (the gateway's start compiled the Scala with no error): a step-13 smoke (a session with no imports on the generated default theory, its `loaded_theories` and `wrapper_theory` as before, the state queries; a wrapper session), the permissive light pass 107 passed / 145 skipped, the import-check matrix 6 passed, the strict light pass 106 passed / 146 skipped, the permissive server restored. Notes: `claude-work/2026-11-27-impl-restructure-step13/NOTES.md`. |
| 2026-11-27 | **Round 1: the LSP MCP's field lists and the fill job's scope words (branch `round1-mcp-fields`, from `c690e6b`; reviewed, `claude-work/2026-11-27-review-round1-mcp-fields/REVIEW.md`: no finding; merged into `main`)** | The owner's "1 and 2 seems fixable is one round" (`claude-work/2026-11-27-plan-round1-mcp-fields/BUILDER_BRIEF_ROUND1.md`), one commit per item. Item 1, MCP-43 (`c010801`): the LSP's load tools (`isabelle_open`, `isabelle_sync`, `isabelle_diagnostic_messages`, `isabelle_multi_attempt`, `isabelle_run_code`) pass every field of the server's load answer the server set but `report` (`app.LOAD_HIDDEN`), as the fill tools do; `LOAD_FIELDS` and `_verdict`'s key list are gone; additions only, but `isabelle_run_code`'s `used_sorry` is now the load's; a contract test reads `DocumentLoadResponse`. Item 2, MCP-44 (`ac2f9ad`): a fill job's `prover_cap` and `container` scopes get the job's own words (`fill_advice.JOB_SCOPE_TEXT`), chosen by the fields (a memory end, the scope, and `split_end.cause` / `final_check` for a load of the whole text), never "this call". Host gates: 3012 passed, 288 skipped (baseline 2987 / 288; +13 and +12 new tests); mypy `-p mcp_servers` and `-p server` no new line; Import Linter 4 kept; OpenAPI identical to `c690e6b`. The container gates are in the round's NOTES. | `claude-work/2026-11-27-impl-round1-mcp-fields/` |
| 2026-11-27 | **Round E: the evaluation and its experiments to a repository of their own (branch `round-e-evaluation-out`, from `9b7e1c2`; reviewed, `claude-work/2026-11-27-review-round-e-evaluation-out/REVIEW.md`: no High or Medium, one Low fixed in the review commit (CLAUDE.md named the removed `eval` extra and training-metrics bind))** | The owner's "c" (another repository), "change it now" (`claude-work/2026-11-27-plan-round-e-evaluation-out/BUILDER_BRIEF_ROUND_E.md`). The new repository is local only, beside this one (working name `Isabelle-Pool-Server-evaluation`, no remote): a clone of `9b7e1c2` filtered with `git filter-branch --index-filter` to `evaluation/` and the 44 test files that test only its code, with their history (the 140 commits that touch `evaluation/`), then the six mixed files' evaluation tests under the same names, copies of `conftest.py` and the `world` fixture, one setting for the IPS checkout (`IPS_CHECKOUT`: the MCP launches, the server starts, the run records' commits, the census key, the smoke file), README, ISSUES (the 17 open or partly fixed EVAL rows), pyproject, .gitignore, a compose override. Here (`9bc59e5`, `9cadbab`, `36a295c` and this row): `evaluation/` and the moved tests removed, the mixed files split (G1's server half stays as `test_g1_the_server_has_no_gate`), the gates drop the evaluation paths, the lexer differential reads Isabelle's `src/HOL/Analysis`, the verdict corpus's agent runs come from `ISABELLE_LIVE_AGENT_RUNS`, no `eval` extra, `/evaluation/` ignored, the compose bind dropped, the docs and the demo notebook follow, the 17 EVAL rows say "moved". No test lost: 3300 before, 467 moved (the new repository collects exactly those), 2833 kept, one added by the split. Host 2548 passed, 285 skipped; mypy 257 / 107 unchanged; Import Linter 4 kept; OpenAPI identical; container unit 2567 passed, 15 skipped; light permissive live pass 107 passed, 144 skipped (baseline 107 / 145); 0 `poly`, 0 sessions after. The new repository: 465 passed, 2 skipped. | `claude-work/2026-11-27-impl-round-e-evaluation-out/` |
| 2026-11-27 | **Round 2: history out of the code, and the locator out of the answers (branch `round2-history-out`, from `36b53e3`; reviewed, `claude-work/2026-11-27-review-round2-history-out/REVIEW.md`: no High or Medium, twelve Low fixed in the review commit)** | The owner's sheet 3.2 = (a) and the locator = (c) (`claude-work/2026-11-27-plan-round2-history-out/BUILDER_BRIEF_ROUND2.md`). Rows first (`a58f470`): CR-2, CR-3, FILL4-3, FILL4-4, IR-13a, IR-13c, IR-13e, IR-35 and MCPREC8-4, IDs the code named that this file did not. The locator (`164a1e1`): `WHERE_MODULE` and `SessionManager._where` are gone; the `detail` of a create's 503 `memory_pressure`, a gateway that could not start and a failed session start begins with the message; the log keeps the asking function's label. One comments-only commit per component (`fc8e2a5` MCP servers, `bcca8da` API with `main.py`, `errors.py` and the admin page, `df1da5c` smallstep, `d1b67e2` strict, `7fbe60a` sorry_check, `9ed51fc` automation, `58192f3` gateway, `d9cd2a1` core, `edeb7fb` client, `102d131` deploy and Admin, `a12a3fb` Scala, `1041061` ML with the sorry-check harness record's pin, `0af2558` sessions, `7bd68e7` memory, `0e2e5a1` heaps, `e413d86` bigstep, `28351dc` fill last), each proved unchanged apart from comments and docstrings (Python `ast.dump` without docstrings; Scala and ML token streams without comments); the caller-visible string literals in one commit (`e57cb6c`: 11 field descriptions, 4 answer texts, 6 log lines, 4 values of the waits table, a printed runbook, a written settings comment); the guard (`9928f90`, `tests/test_no_finding_ids_in_code.py`: a token of this file's ID form in a tracked product file fails, codec names such as UTF-16 excepted). 593 ID mentions to 0; the reasons stay, in the present tense. Facts moved into their rows: REPL-11, REPL-20, SRV-35, SRV-38, FILL-54, Bug 28, and the work-log rows of 2026-09-09, 2026-11-09 and 2026-11-10. Facts the code held that had no row, kept here: `deploy/native_setup.sh` once died silently under `set -e` on a missing `.env` (2026-10-21; `env_version` skips it); `https://isabelle.in.tum.de/dist` redirected to an unreachable TUM host on 2026-10-27, so it is the last mirror. Kept: the strict marker "IPS strict check (S3f)" (an ML-Python interface of the frozen strict mode) and the READMEs' history (`claude-work/2026-11-27-impl-round2-history-out/PENDING.md`). Gates: every commit on a worktree of its own, host suite 0 failed (2547 passed / 286 skipped; 2550 with the guard), mypy 257 / 107 with no message changed, Import Linter 4 kept; the OpenAPI document differs from `36b53e3` in 26 `description` values only; the sorry-check harness's 489 CASE lines equal its record (only the pin changed); on the recreated container (gateway on the jar the changed Scala compiled to) the unit suite 2570 passed / 15 skipped and the light permissive live pass 107 passed / 144 skipped, 0 `poly` and 0 sessions after. | `a58f470` .. `9928f90`; `tests/test_no_finding_ids_in_code.py` |
| 2026-11-27 | **Round 3: typed settings and a generated `.env.example` (branch `round3-typed-settings`, from `32c4d07`; reviewed, `claude-work/2026-11-27-review-round3-typed-settings/REVIEW.md`: no finding)** | The owner's sheet 2.2 = yes (`claude-work/2026-11-27-plan-round3-typed-settings/BUILDER_BRIEF_ROUND3.md`). `a5475fc`: one pydantic-settings model per settings class of `core/config.py` (`Server`, `Heap`, … are the instances, so no reader changed), plus `Gateway` (the five settings only the Scala gateway reads) and `Isabelle` (`ISABELLE_HOME`, `ISABELLE_HEAPS`); a bad value stops the start with one `SettingsError` naming each setting, its value and what it accepts; the bool rule is pydantic's (`t`, `y` read true, `ISABELLE_HEAP_POOL_GC_IMAGES=1` reads true; an empty or unknown word stops the start); a whole number the gateway also reads takes the gateway's digits; a path is not empty; a heap root is absolute; the gateway's false words for `ISABELLE_GATEWAY_FATAL_ON_OOM` follow the bool rule; `pydantic-settings>=2.14,<3` (2.14 runs on Python 3.10). `b20586a`: the five modules that read the environment read a model. `c91e75c`: each MCP server's config typed in place (`mcp_servers/common/config.py` gone, nothing moved). `7645815`: `.env.example` generated by `deploy/env_example.py` from the field descriptions (111 settings, 9 active lines; the same values as the old file), with a drift test. `95d1bbb`: the old `ISABELLE_HEAP_*` names no longer read. `792c2be`: the docs (AGENTS.md's drifted settings table gives way to the models). `1f8b2e3`: two new tests made independent of the environment. Known limit: a misspelt setting name is ignored. Every default reads the same value of the same type (measured, old code against new); the changed spellings are listed in the NOTES. Gates: host suite 0 failed at every commit (2627 passed / 285 skipped in the checkout), mypy 260 / 113 with no message of `main` changed (the 3 + 6 new lines are the `.venv`'s missing pydantic), Import Linter 4 kept, the OpenAPI document byte-identical; on the container recreated with `.env.example`'s values the server started with them and the light permissive live pass gave 107 passed / 144 skipped, 0 `poly` and 0 sessions after (its unit suite found the two environment-dependent tests); the container then recreated with its `.env`, where the unit suite at `1f8b2e3` gave 2646 passed / 15 skipped. | `claude-work/2026-11-27-impl-round3-typed-settings/` |

*Last updated: 2026-11-27.*
