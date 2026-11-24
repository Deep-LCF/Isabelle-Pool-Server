# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Universal Workflow Rules

These rules apply to every user request:

### Rule 1: Plan or research before implementing
For every user request, start with planning, research, or investigation **unless the user explicitly says "implement"**. Do not make core code edits, file modifications, or destructive changes before a plan or research phase has been completed and communicated.

Examples:
- "Fix this bug" → investigate first, then propose a fix.
- "Add a feature" → plan first.
- "How does X work?" → research and explain.
- "Implement X" → proceed directly to implementation.

### Rule 2: Ask before choosing among options
If you present multiple approaches or options to the user, **always ask which one they want before implementing**. Do not proceed with one option on your own just because you prefer it. Wait for the user's explicit choice.

### Rule 3: Sign-off format
End every response with the exact string:

喵(ゝ∀･)⌒☆

## Claude Work Artifacts (read first)

The **testing and demonstration** artifacts Claude produces to show a task is done — ad-hoc test scripts, notebook runners, and the markdown write-up of what was verified — go under `claude-work/`, in a subfolder named for the task (one per feature or bug fix, date-prefixed, e.g. `claude-work/<date>-impl-<feature>/`). Use `impl-<feature>` for features and a short descriptive kebab-case name for bug fixes; include a brief `NOTES.md` summarizing the change and how it was verified. Keep these for reference rather than deleting them.

This is only for the demonstration/test artifacts — not every file touched during the task. Real source changes (e.g. `server/repl/src/ml/REPL.ML`, `examples/demo.ipynb`, files under `server/`, `client/`) stay in their normal locations.

## Project Overview

**Isabelle Pool Server** is a containerized system for machine learning research on formal theorem proving. It provides a RESTful API to interact with the Isabelle theorem prover (Isabelle2026, selected by the `ISABELLE_VERSION` build arg in `deploy/Dockerfile`; the 2026 release candidates also build, Isabelle2025-2 and earlier do not (the PIDE header API changed in 2026-RC1)) through a three-tier architecture:

1. **Scala/ML backend** (server/repl/) - Isabelle REPL wrapping via Scala/ML, exposing interactive proof state operations
2. **FastAPI server** (server/) - RESTful HTTP service with session pooling, resource management, and lease-based concurrency
3. **Python async client** (client/) - User-facing SDK for small-step (interactive) and big-step (batch) proof verification

**Core purpose**: Isabelle as a managed, concurrent service (the Isabelle counterpart of Kimina Lean Server). Three uses on one core: a training/evaluation environment for LLM provers (small-step with checkpoints/rollback, chunk, big-step), a verification service for single theories or batch workloads (batch loop is client/MCP-side — no server job queue), and a platform for many concurrent agents (MCP servers; agents are isolated, not coordinated; no authentication — trusted network only).

## Quick Start (Docker Recommended)

```bash
# Configure (.env from .env.example), build, start, health-check in one go:
./deploy/setup.sh            # --verify for a smoke test, --build-heaps "HOL-Library" to prebuild heaps

# Or by hand:
cp .env.example .env
docker compose build isabelle-pool-server
docker compose up -d isabelle-pool-server   # the entrypoint registers components and STARTS the server

# From host, verify server is healthy (allow 1-2 min for the gateway JVM)
curl http://localhost:8000/healthz   # {"status":"alive"}
curl http://localhost:8000/

# A shell in the running container (tests, isabelle build, ...)
docker compose exec isabelle-pool-server bash
```

Expected `GET /` response:
```json
{
  "service": "Isabelle Pool Server",
  "version": "0.1.0",
  "status": "healthy",
  "gateway_alive": true,
  "active_sessions": 0,
  "busy_sessions": 0,
  "max_pool_size": 3,
  "max_concurrent_sledgehammer": 1,
  "memory_management_enabled": true,
  "ml_mode": "permissive",
  "memory_used_mb": 0, "memory_limit_mb": 0, "memory_pressure_pct": 0,
  "memory_state": "ok", "memory_source": "cgroup", "external_pressure": false,
  "host_available_mb": 0, "host_others_used_mb": 0, "sessions_rss_mb": 0,
  "timestamp": "..."
}
```
(`max_pool_size` echoes `ISABELLE_POOL_SIZE`; `.env.example` sets 3, the code default is 24.)

## Architecture & Key Components

### Backend Layer: server/repl/ (Scala/ML)

The REPL backend bridges Python ↔ Scala ↔ Isabelle/ML. It uses **Py4J** for Java/Python interop and exposes Isabelle's interactive proof state through a custom Scala gateway.

**Key files:**
- server/repl/src/main/scala/repl/repl_backend_gateway.scala - Entry point for Py4J gateway; exposes ReplBackendGateway object with factory methods for creating REPL backends with various configurations (caching, memory management, field selection)
- server/repl/src/main/scala/repl/repl_backend.scala - Core backend class managing Isabelle sessions, state, and proof operations
- server/repl/src/main/scala/repl/server_utils.scala - Low-level Isabelle server/session creation utilities
- server/repl/src/main/scala/repl/backend_probes.scala - Read-only state queries (subgoals, in-proof, facts, sledgehammer, proof state) run as PIDE OVERLAY queries on the document's last command via Document_Utils.overlay_query — no document edits, no ML→Scala channels (since 2026-09-30); probe_transient (POST /diagnostic) is the one insertion-based probe left
- server/repl/src/ml/REPL.ML - ML-side Query_Operation registrations (isabelle_pool_server_goals / in_proof / local_facts / global_facts / state / sledgehammer / sledgehammer_fill (isar flag) / fill_probe: try0, goal shape and `intro` leaf count, nitpick) plus the extraction functions they call (NOTE: path is src/ml/, not src/main/ml/)
- server/repl/src/ml/IPS_Strict.ML - the strict mode's checks, one source for big-step's check theory (services/strict_check.py) and small-step (every session wrapper loads it before REPL.ML; REPL.ML's `strict_before` / `strict_after` queries; services/strict_steps.py): Isabelle's lexer finds the cheat words and unnamed goals, and the oracle walk finds facts resting on `sorry` (skip_proof) or another oracle
- server/repl/src/ml/REPL.ML also holds the fill check (query `isabelle_pool_server_fill_check`, FILL2-10): a found proof is replayed at its host with the host goal as a hypothesis, and the closed theorem is walked for `skip_proof` (sort constraints solved, `Thm.solve_constraints`; each assumption the proof uses is looked up in the proof's open blocks, whose export shows an `obtain … sorry` (a `consider … sorry` case fact is found as a case premise of an enclosing goal, below), `sorry_hyp`; what the goal already rested on is reported apart, `prior`, never subtracted by name, and `prior` walks every enclosing goal too (Isabelle2026 exports no accessor: a probe closes each inner goal, a raw `{ … }` block is closed first); an assumption EQUAL to a case premise of an enclosing goal (as instantiated there, up to the case's parameters: the protected premises of a `show`/`subgoal` result as its export gives them, or an open subgoal's hypotheses, read rulified) whose rule rests on sorry is `sorry_hyp` (owner decision 4, Q2 (a): `consider`, `cases`/`induct` rules also with ∀/⟶, `proof (rule r)`, `f.induct` after `termination sorry`, `subgoal premises` after `apply (cases/induct rule: r)`; an `obtain`ed, `define`d or `presume`d fact is no case premise); a proof around the target that failed (a forked sibling) is `prior` "a proof that failed", never a sorry, and never makes the check fail; the interactive check reads no `prior`; second fix round A1, A3, third fix round A3, fourth fix round A3, A4; the walk's answers on Isabelle2026 are recorded by the offline harness `tests/ml_harness/` in `tests/fixtures/fill_check_walk.txt`); the walk names the nearest named theorem (a theory fact, or a local fact keyed by where its name was bound), and its `proves` lines are the names the target's statement stores
- server/repl/src/main/scala/repl/thy_*.scala - Theory parsing, status tracking, and checkpoint utilities
- server/repl/src/python/repl_backend_gateway.py - Python wrapper (ReplBackendGatewayProcess) that spawns the Scala gateway as a subprocess and manages the Py4J bridge; the bridge is authenticated by a per-start token that reaches the JVM with IPS's `ISABELLE_*` settings as one JSON line on its stdin (never argv, logs or any environment; Scala `Repl_Settings`). Every `isabelle` process the server starts (gateway, big-step, heap pool) gets only `HOME`, `PATH`, `USER`/`LOGNAME` from the server's environment (`server/app/core/isabelle_env.py`, REPL-34), so a theory cannot read a server variable through `$VAR`
- server/repl/etc/build.props - Isabelle component build description: `isabelle scala_build` compiles the backend into server/repl/lib/repl.jar (run automatically by `isabelle scala` at gateway start; the Dockerfile and native_setup.sh run it eagerly) and registers `isabelle ips_build`, Isabelle's `build` tool without the user's preferences file, which every server-run build uses (big-step, the heap pool; `Heap.BUILD_TOOL`), and `isabelle ips_global_theories`, Isabelle's table of global theory names (`Main`, `Pure`, …), which big-step refuses as `theory_name` (`Heap.GLOBAL_THEORIES_TOOL`; IR-20). server/repl/build.gradle is IDE-only.

**Build process:** Isabelle builds the component itself:
```bash
isabelle scala_build   # compiles server/repl -> lib/repl.jar; also runs implicitly at every gateway start
```

### Server Layer: server/ (FastAPI)

FastAPI application providing HTTP endpoints for session management (create, acquire, release) and proof execution (small-step command execution, big-step theory verification).

**Architecture pattern: Lease-based concurrency**
- A session is held by one client at a time through an exclusive lease (X-Lease-Id header); a second acquire is refused while the lease is held
- Automatic idle timeout and cleanup
- LRU eviction when pool is exhausted

**Key files:**
- server/app/main.py - FastAPI app setup, middleware (request logging, error handlers), lifespan (startup/shutdown with session manager)
- server/app/api/v1/routes/*.py - HTTP endpoints, one module per concern (health, sessions, execution, inspection, positional, automation, checkpoints, heaps, memory, fill — `POST/GET/DELETE /api/v1/sessions/{id}/fill_sorries`, the server-side sledgehammer job on every `sorry` of a submitted proof); server/app/api/v1/router.py aggregates them and re-exports names for compatibility; api/v1/deps.py holds the `LeasedSession` dependency (lease check + session resolution + log context) and the admin-token / path-segment guards; api/v1/serializers.py holds response-shaping helpers. Source files are capped at 600 lines by tests/test_source_limits.py.
- server/app/api/v1/schemas/API_models.py - Pydantic models for requests/responses
- server/app/services/session_manager.py - Session pool lifecycle, LRU eviction, lease management using OrderedDict for O(1) eviction
- server/app/services/session.py - Per-session state, small-step command execution, checkpoints, rollback
- server/app/services/build_verify.py - Big-step verification via isabelle build CLI
- server/app/services/threaded_backend.py - Thread pool wrapper for concurrent backend operations
- server/app/core/config.py - Configuration via environment variables (pool size, timeouts, caching, logging, field selection)

### Client Layer: client/ (Async Python)

Async HTTP client for end-users. Provides high-level workflows for session creation, command execution, and theory verification.

**Key file:**
- client/async_client.py - PoolAsyncClient class with methods:
  - Session lifecycle: create_session(), acquire_session(), release_session(), close_session()
  - Small-step: execute_command(), enter_theory(), get_proof_state()
  - Automation: sledgehammer() - runs Isabelle's sledgehammer on the current proof goal; returns success/suggestions/raw_output/execution_time plus outcome (`proved` | `none` | `timeout` | `error`) and method — `success` is true only when a proof was found ("No proof found" used to count as success; changed 2026-10-18)
  - Fill job: fill_sorries() starts the server-side job on every `sorry` of a text (202; per-sorry results, ETA, `patched_text`), fill_status() polls it, fill_cancel() stops it. Staged since 2026-11-10 (services/fill_stages.py): try0 -> nitpick on failure (outcome `false`) -> sledgehammer -> isar retry -> intro-split with a second pass on the leaves; `parallel` siblings; options `try0_s`/`nitpick_s`/`isar`/`split`/`parallel`; rows carry `stage`, `goal`, `shape`, `split`, `nitpick`, and a split row its `leaves` (each leaf's outcome, method, reason, nitpick); `pass` says which pass runs, `current` stays an index into the targets; a cancel keeps the proof of the step it waited for, and every untried row says why (results round B5). `max_total_s` covers the parallel helpers (none is acquired after it, each load gets the time left), the probe and the split-pass reload check it again once they hold the session, and work it cuts never reads as tried and failed: an untried leaf, a split with untried leaves and a skipped isar retry say `max_total_s` in their reason, which the LSP advice answers with "call again" (round 2 C1–C3). A split row is closed whenever its pass ends or is cut (`services/fill_splits.py`, `close_split`): no leaf tried, back to the hammer's verdict; some, kept with its proved leaves or reverted; a cancel or an error closes it too, a leaf's late result closes it again, and `patched_text` never keeps a skeleton Isabelle did not check (round 2 C4). `pass` says 2 from the split pass's reload on: the LSP MCP then refuses file reads, since the session holds the job's text (round 2 D1). No row says `proved` for a proof that rests on a lemma still containing `sorry` (owner, 2026-11-21: "a lemma should never be proven by some lemma that contains sorry"; FILL2-10, round 2 fixes E4): every proof found (try0, sledgehammer, the isar retry, a split leaf) is checked in the step's own operation, as the exact text `patched_text` would hold; refused, the row's outcome is `rests_on_sorry` (`error` when the check could not run), `rests_on` names the lemmas, `patched_text` keeps the `sorry`; `lemma_rests_on` names what the row's own lemma already rested on, and a schematic host goal that already rests on sorry cannot be told apart, so that row is not proved (Q2); a proof resting on the job's own proofs (`depends_on`, their indices) or on what the job may prove (an unnamed `have`, a `calculation`, a lemma whose sorries sit in `proof … qed`) is **not `proved` until the final check confirms it** (owner, 2026-11-23, SORRY4-1 = (a); third fix round A1): while the job runs its row reads `awaiting_check` (no `method`; not in `filled`; the `patched_text` shown does not hold it). The **final check** (owner Q1 (a); `services/fill_final.py`) runs when the job ends by itself (done, an error of its split reload), by a DELETE, or with only a helper session lost, in the job's own session: it loads the text with those proofs in, re-reads every kept row there (`lemma_rests_on` is then what the lemma rests on in `patched_text`), drops a row a sorry still underlies with its dependants (`drop_unsupported`), and loads again after a drop; confirmed, `proved` with `confirmed: true`; dropped, `rests_on_sorry`. Every end that runs no check (a discard, the job's own exception, a release, a close, the reap, a memory error's stop: owner, open item 1 = (a); `max_total_s`) leaves such a row `rests_on_sorry`, `confirmed: false`, with a reason naming that end, in every record the caller can read, the 404 `fill_job` included (`fill_rows.ended_record`, re-exported by `fill_final`); a release, a close and the reap each give their own reason (EVAL5-3). A split leaf found while the split pass's text held proofs that wait for the final check waits with them (`depends_on` names them; the leaf and its split row read `awaiting_check`); every end with no check leaves it not proved, the final check confirms it or drops it with them, and a leaf whose re-check cannot run is not proved (owner Q1 (a), fourth fix round A1). The final check fixes each load's plan before it waits for the session: only rows it planned and checked read `confirmed: true`, and a result that lands after that is not confirmed (A2); no re-read starts past `max_total_s`: a waiting row it did not reach is not proved, a clean row keeps its first-pass `lemma_rests_on` with `confirmed: false` and a note (A5). Every fill load and step reads its memory error the same way: the split reload as the final load (`load_undone` with its `since`, `on_memory_error`; the pass ends with the reason), and a prover that died after Poly/ML's out-of-store line is a memory error in a step, the probe, the split reload, the final load and the fill POST (`services/fill_memory.Watch` reads the line before the hooks discard the session), so at critical the server-wide part runs (B1, FILL5-3, closing NET3-7 for the fill job). No final load starts once a memory error suspended the session, at the critical tier with memory management on, or past `max_total_s` (`why_not`, read under the session's lock before each load); a final load that runs out of memory reads Poly/ML's own line and runs `on_memory_error`, as a fill step does; the ETA counts the check (A4). Rows carry `confirmed`, the body `final_check: {status, loads, reason, cause, document_holds_patched_text, note}` and `stopped_by`, and `pass` says 2 from the final phase on (the document is not the text). Two fields say why a job ended, as words defined once (`services/fill_ends.py`; owner Q4, fourth fix round C1): `stopped_by`, on the body and the 404 `fill_job` of a discard or the reap (for the lease that held it), null when the job ended by itself, else `memory_error`, `cancel`, `release`, `close`, `reap` or `session_lost`; `final_check.cause`, null when the check confirmed or was not needed, else `max_total_s`, `memory_critical` (the tier alone, no memory error), `memory_error`, `release`, `close`, `reap`, `session_lost`, `job_error`, `load_failed` or `second_check`. A caller reads these, never the `error` or `reason` texts. A job being stopped says `stopping: true` with ETA 0, and a second cancel, a release or a close waits for the same end (owner Q7, C2); a fill POST during a suspension that would start no job keeps the load's own answer (C3). The LSP MCP reads `stopping` (the job is ending: poll, do not resubmit), never counts or advises an `awaiting_check` row as proved (it says those lines wait for the server's final check), and words its end advice from `stopped_by` and `final_check.cause` only (fourth fix round C1): after `memory_error` no new job is advised (whether one helps is unknown), `memory_critical` says no memory error happened and to read the memory facts, `max_total_s` names the budget, an older server without the fields gets a neutral line; a row a check of `patched_text` refused keeps its lemma advice (C3, MCP5-3); its fill advice lives in `mcp_servers/lsp/fill_advice.py`. Known limits of decision 4 (fourth fix round A4): not seen: what an enclosing goal receives after the target (a **later** sibling's proof or sorry; an earlier sibling's sorry is in `prior`), goals above the 16th enclosing one, in apply style a sorry rule's subgoal premise used inside the subgoal without `subgoal premises`, a rule whose premise has not the shape of the case premise it made; counted although unused: an assumption at the block level of an `obtain … sorry`, another theorem node of the same enclosing goal whose premise has the case premise's shape (a sorry fact given by `using` before `proof`); a failed proof is named only "a proof that failed"; a split leaf's culprit is never a candidate (`services/fill_checks.py`); lemmas are matched by Isabelle's names, not by text; the job's sledgehammer gets `del:` for every fact resting on sorry except its proved targets (`keep`)
  - Big-step: verify_bigstep_text(), verify_bigstep_file()
  - Checkpointing: checkpoint_session(), rollback_to_checkpoint()

### Evaluation & Benchmarking: evaluation/

Suite of benchmarking scripts comparing server performance against an in-process baseline (code removed 2026-11-10; its runs remain in results/) and qIsabelle.

**Scripts in evaluation/scripts/:**
- process.py - Preprocessing: normalize Analysis-style imports to fully qualified HOL-Analysis.<Theory> imports
- clean_example_dir.py - Remove documentation keywords (text, section, subsection) from theory files
- eval_smallstep_server_client_1_worker_no_reuse.py - Server small-step with fresh session per theory
- eval_smallstep_server_client_with_reuse.py - Server small-step with pooled session reuse and parallel workers
- eval_smallstep_qisabelle.py - qIsabelle comparison
- eval_bigstep_isabelle_build.py - Local isabelle build baseline
- eval_bigstep_server_client_ver.py - Server big-step verification
- eval_stats.py, theory_splitter.py - Helper modules for stats and theory splitting

## Development Workflow

### Environment Setup (Local, non-Docker)

**Local Python lives in the conda environment named `IsabelleGym`** (conda rejects spaces in
environment names, so the project-name spelling cannot exist). There is no bare `python` on
PATH on the host — activate it first (`conda activate IsabelleGym`, or run one-off commands
with `conda run -n IsabelleGym python ...`). Inside the
Docker container, Python is the image interpreter at `/usr/local/bin/python`
(invoke with `docker exec isabelle-pool-server python ...`), not a conda env.

```bash
# Create and activate venv
python -m venv .venv
source .venv/bin/activate  # or .venv\Scripts\activate on Windows

# Install dependencies — pyproject.toml is the single list (extras: mcp, eval, dev)
pip install --upgrade pip
pip install -e ".[mcp,dev]" -e ./client

# Set PYTHONPATH for imports
export PYTHONPATH="$PWD:${PYTHONPATH:-}"
```

**Requirements:**
- Python 3.12+ (3.10+ for local dev, Docker uses 3.12)
- No JDK: Isabelle bundles its own (a foreign `JAVA_HOME` breaks it)
- Isabelle2026 (the version the Dockerfile builds; 2025-2 and earlier do not build this backend) installed and on PATH as `isabelle`
- Scala 3 (compiled by Isabelle's bundled toolchain)

### Building & Testing

**Scala/REPL build:**
```bash
isabelle scala_build        # after changes under server/repl/src/, then restart the server
```

**Python linting & formatting (dev dependencies):**
```bash
pylint server client mcp_servers evaluation  # Lint (ignores venv, import-error, line-too-long)
black server client mcp_servers evaluation   # Format (line-length=88)
isort server client mcp_servers evaluation   # Sort imports (profile=black)
mypy server client mcp_servers evaluation    # Type check (strict=true, disable import-untyped)
```

**Tests** (`tests/`, ~380 unit tests, no Isabelle needed — they stub the backend/HTTP layer;
run from the repo root, on the host with `conda run -n IsabelleGym pytest` or inside the
container with `docker exec isabelle-pool-server python -m pytest` — the image ships the runtime
and `mcp` dependencies only, so run `docker exec isabelle-pool-server pip install pytest` once per
container first):
```bash
pytest                       # whole suite
pytest tests/test_mcp_lsp_server.py -q
```
Two of them are repository gates, not feature tests: `tests/test_dependency_rules.py`
(package import direction) and `tests/test_source_limits.py` (600-line cap on source
files, with a ratcheting allow-list). The opt-in live layer `tests/live/` runs against the
container's server (`docker exec isabelle-pool-server bash -lc 'cd /app && ISABELLE_LIVE_TESTS=1 python -m pytest tests/live -q'`);
normal runs skip it. It is light by default (owner, 2026-11-19): the main server alone, no second
server, own gateway or `isabelle build`. The permissive pass, about 10 minutes, is the gate; the strict pass
(the main server restarted with `ISABELLE_ALLOW_ML_COMMANDS=false`, about 10 minutes) runs on the owner's
request, since the step-by-step strict mode is frozen (owner, 2026-11-19). Each test runs in the mode it
targets (strict tests use the main server when it is strict; mode-neutral ones run in the permissive pass). Tests that need a second server,
an own gateway or a build are `heavy`, skipped unless `ISABELLE_LIVE_HEAVY=1`: an experiment, run only on
the owner's request, never on the owner's Mac. Run it on an idle local container only. Seeds for pending fixes
are `xfail(strict=True)` until their fix lands. A test fails when a session it used could not be closed (`LiveSession` asserts its close, waiting out a 409) or when it leaves a prover running (the poly guard kills it and fails the test; TEST-3). Two live modules are corpora: `test_verdict_corpora_live.py` (strict small-step and strict big-step must give every body of `tests/live/verdict_corpus.py` its label — honest, failing, cheats — and agree on agent-written runs; add a cheat there when a review finds one) and `test_features_notebook.py` (runs `examples/features.ipynb` headless against the main server; needs `pip install nbclient ipykernel` in the container, as for pytest). The fill job's deadline tests run on `tests/test_isolation_round.FakeClock` (`time.time` moves only when a fake advances it; round 2 fixes E3), so CPU load cannot change their verdict. One-off smoke scripts still live under
`claude-work/<task>/` and are not collected.

### Running the Server Locally

```bash
# Terminal 1: Start the server
python -m server.app.main
# or explicitly with Uvicorn:
uvicorn server.app.main:app --host 0.0.0.0 --port 8000

# Terminal 2: Run a client example
python -c "
import asyncio
from client.async_client import PoolAsyncClient

async def main():
    async with PoolAsyncClient('http://localhost:8000') as client:
        created = await client.create_session(theories=['Main'], field='HOL')
        print(f'Session: {created[\"session_id\"]}')
        await client.close_session(created['session_id'])

asyncio.run(main())
"
```

### Environment Variables for Server Configuration

Set before starting the server:

```bash
# Pool and concurrency
ISABELLE_POOL_SIZE=24              # Max concurrent sessions (default 24)
ISABELLE_INITIAL_SESSIONS=8        # Pre-warm sessions on startup (default 3)
ISABELLE_IDLE_TIMEOUT=1800         # Session idle timeout in seconds (default 1800)
ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER=4  # Sledgehammer slots at memory tier `ok` (default ~cores/8); prevents
                                   # gateway OOM. The counter is tier-aware (services/sledgehammer_slots.py):
                                   # warning -> 1 slot, critical/external -> 0; fill-job steps park until the
                                   # tier drops, interactive /sledgehammer calls are refused (503) at critical.

# fill_sorries job (POST /api/v1/sessions/{id}/fill_sorries; services/fill_sorries.py)
ISABELLE_FILL_TIMEOUT_S=30         # Default per-sorry sledgehammer budget (s); request fields try0_s (5) / nitpick_s (10) /
                                   # isar (true) / split (true) / parallel (1) select the stages (services/fill_stages.py)
ISABELLE_FILL_MAX_TOTAL_S=600      # Default wall budget of one job (s), parking included; the rest is skipped
ISABELLE_FILL_PARK_POLL_S=5        # A parked step re-checks the tier this often (s)
ISABELLE_FILL_SAMPLE_S=2           # ATP memory attribution sample interval (s) while a step runs
# LSP MCP wrapper (mcp_servers/lsp/config.py): ISABELLE_MCP_LSP_FILL_TIMEOUT_S=30,
# ISABELLE_MCP_LSP_FILL_MAX_TOTAL_S=600, ISABELLE_MCP_LSP_FILL_PATIENCE_S=240 (isabelle_fill_sorries
# returns the partial state with continuing: true after this; keep it <= the MCP client's tool
# timeout - 60), ISABELLE_MCP_LSP_FILL_POLL_S=3; ISABELLE_MCP_LSP_FIELD_FROM_IMPORTS=false (bindings and
# scratch sessions start on the image the server's parse suggests for the dotted imports, suggested_field;
# an image the server lacks is built on first use)
# MCP idle release (owner, round 2 decision 8 (b); OFF by default since 2026-11-21, until D5's soft release
# with resume replaces it): ISABELLE_MCP_IDLE_RELEASE_S=0 (stepwise) and ISABELLE_MCP_LSP_IDLE_RELEASE_S=0
# (lsp); a number of seconds turns it on: both MCP servers then release a connection with no tool call for
# this long, as when its MCP session ends (a fill job ends with the lease); its next call says so
# (`mcp_note`) and starts fresh. Off, a held lease lives until ISABELLE_MAX_LEASE_AGE after its last use
# (ISABELLE_IDLE_TIMEOUT applies only to sessions with no lease)

# Per-session parallel proof checking (server/repl/src/main/scala/repl/session_manager.scala; Scala reads its settings from
# the gateway's stdin message, `Repl_Settings`, which carries every ISABELLE_* variable of the server's environment)
ISABELLE_PARALLEL_PROOFS=2         # Isabelle parallel_proofs per session (default 2): 0=sequential,
                                   # 1=fork top-level proofs, 2=also fork nested have/show bodies.
                                   # VERIFIED effective: ~8x on independent structured proofs.
ISABELLE_SESSION_THREADS=4         # Isabelle `threads` per session (default 4). Effective: Isabelle2026
                                   # routes it to the ML scheduler. Measured 2026-11-15 (one HOL
                                   # session each): threads=2 -> 4 workers, 9 ML threads; threads=8
                                   # -> 16 workers, 21 ML threads (the earlier "no-op" note was wrong).

# Prover wait budgets (Scala side; every wait on the prover is wall-bounded — ISSUES.md Bug 15)
ISABELLE_REPL_SETTLE_TIMEOUT=60    # Settle budget (s) for waits with no request timeout (rollback, vector_step)
ISABELLE_REPL_SUBGOALS_TIMEOUT=20  # Overlay query budgets (s): subgoals/in_proof/state; also the
                                   # post-report probe budget Python passes to the report calls
                                   # (verify_chunk, step/sync report: probe_budget_ms; REPL-11)
ISABELLE_REPL_LOCAL_FACTS_TIMEOUT=20        #   LOCAL_FACTS, GLOBAL_FACTS_TIMEOUT_MINUTES (5)
ISABELLE_REPL_MEM_TIMEOUT=5        # Per-session memory probe budget (pid + Poly/ML heap stats)
ISABELLE_TIMEOUT_BACKEND_GRACE=10  # Python waits: one rule, each call's JVM budget + this grace
                                   # (server/app/services/backend_waits.py: a report call waits
                                   # request timeout + 2 x probe budget + grace; a reset, a session
                                   # start). A job whose wait expires before it starts is cancelled
                                   # (never run, retry safe); one that was running leaves the state
                                   # unknown (504, the session stays usable)
ISABELLE_BACKEND_EXIT_TIMEOUT=120  # close() waits this long for the JVM teardown (>= its 120 s
                                   # shutdown bound)
ISABELLE_REQUEST_TIMEOUT_CAP=3600  # the largest request `timeout` (422 above); the Py4J read
                                   # timeout is derived from it and the other budgets (~4250 s),
                                   # ISABELLE_PY4J_READ_TIMEOUT below that is raised with a warning.
                                   # A Py4J network error poisons the session: discarded,
                                   # error_kind session_poisoned, the next call 404 (REPL-23)
ISABELLE_KEEP_MAX_S=0              # bound on a run kept by an incremental PUT …/document (a timed-out
                                   # sync keeps its command; shown as background_since): past it the
                                   # sweep resets that session's document, leased or not. 0 = the
                                   # request cap (SRV-23). Permissive mode only: in the strict mode a
                                   # timed-out load is reset at once, never kept unchecked (owner Q1)

# The mode (owner MD0, 2026-11-16; reported as `ml_mode` in GET / and in step/big-step/verify_chunk results)
ISABELLE_ALLOW_ML_COMMANDS=true    # true = PERMISSIVE, the default: ML allowed as in Isabelle (a theory can forge its
                                   # verdict; any client runs code as the server's account). false = STRICT, best
                                   # effort, with known holes (docs/ISSUES.md SRV-36, SRV-37); not a guard against an
                                   # adversarial agent: input_guards refuses ML/file IO/axiomatization (422) and
                                   # big-step refuses cheats, unnamed goals and oracles; the eval scripts require it
                                   # (--allow-permissive overrides). The step-by-step strict mode is frozen (owner,
                                   # 2026-11-19): no further hardening; its code and tests stay

# Caching and memory
ISABELLE_ENABLE_CACHE=false        # Enable session caching (default false)
ISABELLE_MAX_CACHE_SIZE=1          # Max cached sessions per key (default 1)
ISABELLE_ENABLE_MEMORY_MANAGEMENT=true  # Enable Python/cgroup memory management (default true)

# Memory management (Python/cgroup-based; gated by ISABELLE_ENABLE_MEMORY_MANAGEMENT).
# The server measures real container memory via the cgroup (memory.current vs
# memory.max, falling back to host MemTotal when unlimited) and, under pressure,
# evicts idle sessions before admitting new ones — refusing with 503 only if
# nothing idle remains. See server/app/services/memory_monitor.py.
ISABELLE_MEMORY_PRESSURE_THRESHOLD=85.0 # Block new sessions above this used% (default 85.0)
ISABELLE_MEMORY_MIN_AVAILABLE_MB=512    # Also block if available memory below this (default 512)
ISABELLE_MEMORY_WARNING_THRESHOLD=70.0  # X-Memory-State header: warning from this used%; critical = the rule refuses
                                        # with nothing added (a create, which adds its size, can be refused below it)
ISABELLE_MEMORY_PROBE_MIN_INTERVAL_S=15 # Per-session ML memory probe at most once per interval (request path)
ISABELLE_MEMORY_FACTS_LIST_CAP=50       # Max evictable/leased rows in memory 503 bodies and GET /api/v1/memory
ISABELLE_MEMORY_ERROR_PATTERNS="Out of memory|Run out of store|exception Size raised"  # error_kind="memory" matches
ISABELLE_MEMORY_SESSION_ESTIMATES="HOL=2048,HOL-Library=3072,HOL-Analysis=4096"  # budget admission: new-session size by field
ISABELLE_MEMORY_SESSION_ESTIMATE_MB=2048 # budget admission: a new session of a field not in the estimates above
ISABELLE_MEMORY_BUILD_ESTIMATE_MB=4096  # budget admission: one `isabelle build` process
ISABELLE_MEMORY_EVICTION_SETTLE_S=10    # the relief waits at most this for an evicted prover to exit (was a 2 s pause)
ISABELLE_MEMORY_RELEASE_LEDGER_S=20     # a closed session's RSS counts as freed while its prover lives, at most this long
ISABELLE_GATEWAY_FATAL_ON_OOM=true      # a gateway JVM that runs out of memory is replaced (every session on it ends)
ISABELLE_MEMORY_WARNING_SWEEP_INTERVAL_S=10  # sweep interval while warning/critical (normal: ISABELLE_CLEANUP_INTERVAL)
ISABELLE_MEMORY_FALLBACK_SYSTEM_MB=4096 # Limit used when cgroup + MemTotal unreadable (default 4096)

# Isabelle location (gateway + heap pool resolve $ISABELLE_HOME/bin/isabelle; container default)
ISABELLE_HOME=/opt/isabelle
ISABELLE_HEAP_POOL_DIR=/root/.isabelle/heap_pool      # default is host-aware: ~/.isabelle/heap_pool (= this in the container)
ISABELLE_HEAP_POOL_ALLOWED_ROOTS=/app:/root/.isabelle      # default is host-aware: <repo>:~/.isabelle (= this in the container)

# Proof state and field
ISABELLE_SHOW_STATES=true          # Include raw proof states in responses (default true)
ISABELLE_DEFAULT_FIELD=HOL         # Default field if not specified (default HOL)

# Server and logging
ISABELLE_SERVER_HOST=127.0.0.1     # Bind address (default 127.0.0.1, SRV-32; docker-compose sets 0.0.0.0 inside the
                                   # container and publishes every port on the host's 127.0.0.1)
ISABELLE_CORS_ORIGINS=             # Browser origins allowed to call the API, comma-separated (none by default)
ISABELLE_SERVER_PORT=8000          # Listen port (default 8000)
ISABELLE_SERVER_UDS=               # A Unix socket to listen on INSTEAD of TCP (server/app/core/uds.py; its directory must
                                   # be the server account's own, 0750 or 0700); clients: uds= / ..._SERVER_UDS / --uds
ISABELLE_SERVER_UDS_GROUP=         # Gives the socket's directory this group at the start (docs/INSTALL_MANUAL.md B9)
ISABELLE_SERVER_LOG_LEVEL=INFO     # Log level (default INFO)
ISABELLE_SERVER_LOG_DIR=logs       # Log directory (default logs/)
ISABELLE_SERVER_LOG_FILE=server.log # Log file (default server.log)
ISABELLE_SERVER_MAX_LOG_SIZE_BYTES=10485760  # Rotating log size (default 10MB)
ISABELLE_SERVER_LOG_BACKUP_COUNT=5 # Rotating log backups (default 5)
```

Example: start with smaller pool for testing:
```bash
export ISABELLE_POOL_SIZE=4
export ISABELLE_INITIAL_SESSIONS=2
python -m server.app.main
```

### Monitoring (Prometheus / Grafana / cAdvisor)

The server exposes Prometheus metrics and k8s-style health probes (no extra flags):

- `GET /metrics` — Prometheus metrics. HTTP request count/latency histograms (per route
  template, via `prometheus-fastapi-instrumentator`) plus domain metrics defined in
  `server/app/core/metrics.py`: `isabelle_pool_server_sessions_created_total`,
  `isabelle_pool_server_sessions_evicted_total{reason}`, `isabelle_pool_server_pool_exhausted_total{reason}`,
  `isabelle_pool_server_gateway_restarts_total`, `isabelle_pool_server_sledgehammer_{total{result},seconds,inflight}`,
  and current-state gauges `isabelle_pool_server_sessions_{active,busy,leased}`,
  `isabelle_pool_server_memory_{used,limit}_bytes`, `isabelle_pool_server_memory_pressure_pct`,
  `isabelle_pool_server_gateway_up` (from `SessionManager.get_lru_info()`).
- `GET /api/v1/memory` — memory facts for clients: `state` (ok/warning/critical), the snapshot
  (`used_mb`, `limit_mb`, `available_mb`, `pressure_pct`, `source`), `builds_in_flight`,
  `evictable`/`leased` session rows (capped, by RSS) and every session's expiry
  (`idle_expires_at`, `lease_expires_at`, `expires_in_s`) and attributed memory (`rss_mb` of its
  ML process + children, `heap_mb` = Poly/ML `size_heap`), plus `background_since` (a kept document run, SRV-23), `last_gc_at`/`gc_freed_mb` (the idle GC) and `suspended` (on every row; second fix round B6); also `admission` (whether a new session per field, or a build, would be admitted now: a dry run of the create path's own rule, the relief's idle evictions and the pool size included, and the headroom in MB; facts only, the check under the lock decides a call; round 2 fixes B3, second fix round B3), `suspension` and `safety_net` (the memory safety net's recent actions and its `oom_score_adj` table, F6). Never lease ids, never advice: the MCP
  words the advice. Every response also carries the `X-Memory-State` header (cached tier, no I/O),
  every 503 body carries `error` (`memory_pressure` with the same facts, `pool_full`,
  `gateway_unavailable`; the first two say `retry: unknown` with no wait, `gateway_unavailable` carries `Retry-After`), and step/chunk/document results carry `error_kind`
  (`prover_died` | `probe_failed` (a post-report probe failed: verify_chunk rolled the chunk back, a document report has `proof_open: null`) | `session_poisoned` (the rollback failed too; the session was discarded) | null). Leased sessions are never evicted (owner decision), with one exception (decision B-22, 2026-11-14): a gateway that runs out of memory is replaced (`ISABELLE_GATEWAY_FATAL_ON_OOM`, default on), and every session on it ends, leased ones included. A second exception (B-23, 2026-11-15): a run kept by an incremental `PUT …/document` that outlives `ISABELLE_KEEP_MAX_S` is stopped by a reset of that session's document, leased or not (the session stays; the next load says why it starts fresh). Two discards apply to leased sessions too, as no eviction does (IR-58): a session whose prover died (`prover_died`; the sweep also judges one whose fill step is parked for a slot, IR-43) and one whose state is unknown (`session_poisoned`: a Py4J network error, a failed rollback or reset, and in the strict mode a wait that expired while the backend ran, IR-48).
  **A memory error** (owner, 2026-11-20 decision 1, revised 2026-11-21 as 1 (a) and 1-ii (a); `services/memory_suspension.py`). What counts: Poly/ML's own "Run out of store"/"Failed to recover" line on the session's prover stderr (a per-session listener on the PIDE session's `syslog_messages` in the Scala backend, `store_lines_since`; plain Isar text cannot write it, ML can (the permissive mode, the strict mode's known holes), with the effect of its own prover's memory error; round 2 fixes F2; the path checked against Isabelle2026's sources and live, second fix round F7), else an error message whose own head (its first line, after an optional `***` marker and position prefix) begins with one of `ISABELLE_MEMORY_ERROR_PATTERNS` exactly as Poly/ML or Isabelle prints it, or is `Interrupt` as the whole message at the critical tier (`success_checker.classify_error_kind`, `message_head`; a pattern inside a printed goal or term never counts, A1), and never a call that timed out (its own `timed_out` is passed on every path, A2); for a big-step build, process facts only, never the log's text (a client's theory shapes it): the build's exit by signal 9 (137 or −9), or Isabelle's own record of the session's return code 137 in the build log database (`<ISABELLE_HEAPS>/<ML_ID>/log/<session>.db`, `isabelle_session_info.return_code`, read only when written after the build started; `build_memory.py`, second fix round B1). The failing call is undone in its own operation (a kept step rolled back; a load's document reset) and answers 503 `memory_pressure` (`state` rolled_back | reset | unchanged; a prover that died after the line: `discarded`; `retry: unknown` always, owner Q4 (a)) with the memory facts, `memory_scope` (`prover_cap`: one prover reached its own heap limit while the server had room, the same text fails again; `container`: the server's memory was short (tier critical, the cgroup's OOM-kill count rose, a build killed by signal 9), the call can work once memory frees; `unknown`; B1), the prover's last probe (`heap_mb` with `probe_age_s`, `rss_mb` with `rss_age_s`: each reading's own age, B2, second fix round B6) and `check: "/api/v1/memory"`. **Only when the tier, read once when the error is seen, is critical, and memory management is on** (with `ISABELLE_ENABLE_MEMORY_MANAGEMENT=false` a memory error suspends nothing and its 503 says so; owner Q8, second fix round B5) does the server-wide part run (`on_memory_error`): every session is marked, every fill job is stopped as a DELETE stops it (marked cancelled at once, so it takes no next target; status `error` once its last step has left the session, A4, A6, second fix round C1; its `error` and untried rows say why), every run kept in the background is reset; the 503 then carries `suspension: {since, cause}`. Below critical only the failing call is affected (a prover at its own cap). A fill POST whose load ran when a suspension began starts no job (503, `state: kept`, A5). A suspended session refuses a call that adds text (step, `verify_chunk`, `PUT …/document`, `enter_theory`, `POST …/fill_sorries`, diagnostic: `deps.AddingSession`, `session_ops.claim_adds`) with 503 `memory_pressure`, nothing ran, while memory is critical; no timer ends it: the caller's next such call reads the tier under the session's lock (`admit`) and, below critical, runs and ends that session's suspension; a new lease clears the mark, as a new session has none (`clean_start.new_lease`, A3). Rollback, checkpoint restore, reads, release and close are never refused. The `cause` names only what ran out of memory, never another session's id or text. `GET /api/v1/memory` shows `suspension: {active, since, cause, sessions_marked}` and each row's `suspended` (B3).
- `GET /healthz` — liveness (always 200 if the process serves).
- `GET /readyz` — readiness: 200 when the gateway is alive, else 503.
- `GET /` — human-readable health summary (sessions, memory, `gateway_alive`).

Bring up the monitoring stack (compose services `prometheus`, `grafana`, `cadvisor`) —
start the server first, then:
```bash
docker compose up -d prometheus grafana cadvisor
# Grafana   http://localhost:3000  (admin/admin) — "Isabelle Pool Server" dashboard
# Prometheus http://localhost:9090/targets       — isabelle-pool-server + cadvisor should be UP
# raw        http://localhost:8000/metrics
```
Config lives under `deploy/monitoring/` (prometheus.yml, Grafana datasource + dashboard
provisioning). `docker-compose.yml` mounts the checkout read-only (writable binds for `logs/`, `server/repl/lib/`, `server/repl/thys/` and the training-metrics results; SRV-32) and also sets `mem_limit: 14g` on `isabelle-pool-server` so the
memory admission gate has a real cgroup ceiling and cAdvisor can report OOM events.
Note: the compose service runs `bash`; start the server manually (`python -m
server.app.main`) or Prometheus targets show DOWN until it is up.

### Evaluation Workflow

**No automatic retry (owner, 2026-11-20, round 2 decision 3):** no harness under `evaluation/` sends a refused or failed IPS call again on its own. It records the server's `status`, `error`, `detail`, `state`, `retry` (`trainmetrics.replay.refusal_of`; fields `acquire_refusal`, `create_refusal`, `refusal`, `recovery_refusal`) and goes on; the retry count fields stay, always 0. Whether to retry is the caller's choice. Kept: polls of a running call, waits for a process to come up, T5's budget ladder (the measurement itself). memscale E3's recovery and T6's larger-budget advance wait for `GET /api/v1/memory` to say the call would be admitted (`memscale/admission.py`: poll every 5 s, at most 600 s; a bound reached is not tried), then try once (round 2 fixes B6); both series differ from the runs before `f74d582`. E3 reads `admission.sessions[<heap>].admit` (a heap with no row uses the `HOL` row, else `admission.build`; `recovery_gate.fact` names the row); T6 reads the session's own `suspended` and the tier: it waits only for a suspended session at critical, never on `suspension.active` (second fix round D1, D2). No word, no try: an IPS server without `admission` is refused before a T6 cell, an E3 run and an MCP-comparison run; a system with no memory endpoint gets one try, recorded `ungated` (D4).

**MCP-comparison runs (decision 9, round 2 fixes D1–D6):** each runner start is a run in `runs/<system>[/<variant>]/<run_id>/` (`manifest.json` with status, stop reason, `GET /` facts, `ml_mode`, arbiter rule and config hash; `results.jsonl`, the final files, `logs/`). A preflight (`common/preflight.py`) checks the arbiter server once before the first attempt (`GET /` with `ml_mode`, a known-bad and a known-good probe, one build per distinct problem header; on a light build host only headers whose heaps exist there are probed) and refuses to start otherwise (exit 3); it asks the build host which heaps exist (`GET /api/v1/heaps/available`; `ARBITER_LIGHT_HOST=1|0` overrides, set `1` for a server in the Mac's container) and, on a light host, probes only headers whose heaps exist there (second fix round D6); it reads that listing once, after the two contract probes and before any header probe (HOL counts as there whatever the listing says, EVAL5-1), and on a light host it leaves out each problem whose heap is absent there (owner, 2026-11-23, Q4; fourth fix round C4): recorded in the manifest (`preflight.left_out`: problem, imports, heaps, reason; a resume in its own entry), the run goes on with the rest, `analyze.py` counts it apart (`left out`), never in pass@1, and a run with no problem left is refused (exit 3). Today's default problems: `imo_2019_p1` imports `Complex_Main`, `numbertheory_x5neqy2p4` also `HOL-Computational_Algebra`, whose heap a light host may lack (EVAL5-4). The final file is deleted when an attempt starts, and an attempt that crashes before the agent's first round is `setup_failed` (out of pass@1, counted apart). The arbiter stops a run (exit 2) only on a setup fault: no `retry`, a body that is not JSON, `retry: never`, a 422 on its own input (any error `loc` but `body.theory`), `theory_name_refused`; the stopped attempt is kept unscored (`pending.jsonl`) and `--resume <run_id>` scores it and runs only the missing attempts (refused when the server's facts or the config changed, unless `--allow-changed`; the config hash covers a prompt variant's text and the MCP launch config, hash only, D6), and runs again the attempts recorded `setup_failed` (their rows go to `setup_failed.jsonl`; D3). `analyze.py` shows one row per run and refuses an incomplete run unless `--include-incomplete`; rows with no manifest are "legacy". T4's cold verdict reads `retry` as the arbiter does; a cold `larger_timeout` counts in its own column (`cold_timed_out`), not as a rejection (D5).

One-time setup:
```bash
cd /path/to/Isabelle-Pool-Server
source .venv/bin/activate
export PYTHONPATH="$PWD:${PYTHONPATH:-}"
mkdir -p evaluation/results
CORPUS="evaluation/HOL_corpus/Examples/processed"  # Small example corpus
OUT="evaluation/results"
```

Small-step baseline (local):
```bash
python -m evaluation.scripts.eval_smallstep_isabelle-pool-server \
  --repo-root . \
  --corpus "$CORPUS" \
  --output "$OUT/smallstep_isabelle_pool_server_aligned.json"
```

Small-step server (session reuse, parallel workers):
```bash
# Start server in another terminal first
python -m evaluation.scripts.eval_smallstep_server_client_with_reuse \
  --corpus "$CORPUS" \
  --server http://localhost:8000 \
  --field HOL \
  --num-workers 4 \
  --output "$OUT/smallstep_server_with_reuse.json"
```

Big-step baseline (local isabelle build):
```bash
python -m evaluation.scripts.eval_bigstep_isabelle_build \
  --corpus "$CORPUS" \
  --isabelle-bin "$(which isabelle)" \
  --parent-session HOL \
  --jobs 4 \
  --output "$OUT/bigstep_isabelle_build.json"
```

Big-step server:
```bash
python -m evaluation.scripts.eval_bigstep_server_client_ver \
  --corpus "$CORPUS" \
  --server http://localhost:8000 \
  --timeout 1800 \
  --field HOL \
  --output "$OUT/bigstep_server_client.json"
```

For HOL-Analysis corpus, use --field HOL-Analysis and adjust import paths via process.py.

## Key Architectural Decisions

### Session Management with OrderedDict-based LRU
The session manager uses Python's OrderedDict (O(1) eviction) instead of sorting by timestamp (O(n)). This is critical for high-concurrency scenarios where many sessions may be created/released rapidly.

### Lease-based Concurrency
A session has at most one lease (an `X-Lease-Id` that one client holds; a second acquire is refused while it is held, round 3 review IR-58). Releasing a lease keeps the session for reuse instead of destroying it. Any call under a lease marks the session used (`deps.LeasedSession`), and `acquire` with `reuse_dirty: false` never hands out a used session, reads included (SRV-41, audit F13: `enter_theory` and `verify_chunk` used to leave a session looking clean). A used session that goes to a new lease starts clean (owner, 2026-11-20, A3 (a); `services/clean_start.py`): its history, last report, checkpoints and fill job are cleared at acquire, and its document is reset (a new prover) before the new holder's first operation, unless that operation is a whole-document load, which resets anyway; `reuse_dirty` chooses only whether a used session may be reused. A fill job ends with its lease (release forgets it), and a 404 `session_gone` carries an ended session's `fill_job` only for the lease that held it (J11, J11b). A request's operations check its lease again once they hold the session's lock (`session_ops.check_request`, round 2 A1, re-audit ISO-2): the previous holder's late request runs nothing on the next holder's session and gets the answer of a wrong lease. The lease dependencies are async (`deps.leased_in_request`, `editing_in_request`): FastAPI runs a sync dependency in a copy of the request's context, which the handler never sees, so the request's claim (its lease, and whether it changes the document) is recorded there.

One operation per session at a time (SRV-26, 2026-11-15): every session route, every fill-job step and the sweep go through `services/session_ops.py` (`run_op` / `start_op`), an `asyncio.Lock` per session held until the operation's thread ends; the session is `in_use` meanwhile, reads included. A request waits at most its own wait budget, then gets 409 `error: "session_busy"` with `Retry-After` (nothing ran; retry). Two more 409s say why nothing ran: `sledgehammer_slots_busy` (every server-wide sledgehammer slot stayed in use for the request's wait, which the lock wait and the slot wait share; IR-55) and `snapshot_outdated` (the document was still being updated, so nothing was read; `Retry-After: 1`; IR-52). While a fill job runs on a session (or its POST loads the text), a call that changes the document (step, `verify_chunk`, `PUT …/document`, `enter_theory`, checkpoint restore, rollback, diagnostic) answers 409 `fill_in_flight` (nothing ran; `deps.EditingSession`, results round B6; checked again once the operation holds the session's lock, so a fill POST that arrives between the check and the lock is seen, round 2 A2, re-audit ISO-1): the job's steps use the command indices of the document it loaded. `start_op`/`run_op` take a `check` that runs under the lock too (a fill job's probe and reload refuse to start past `max_total_s`). A route that calls `asyncio.to_thread` on a session directly fails `tests/test_session_ops.py`.

### The caller contract (owner, 2026-11-17)
Every call that fails or does nothing tells the caller why, what it left and whether a retry helps. Every non-2xx body is `{error, detail, state, retry}` (+ `retry_after_s` and `Retry-After` when the retry waits): `state` is unchanged | rolled_back | kept | reset | discarded | unknown, `retry` is safe | after_seconds | larger_timeout | change_input | new_session | check_state | never | unknown. `unknown` (owner, 2026-11-20, round 2 decision 3: "it is up to the caller whether to retry, so no automatic retry should be allowed") says the server cannot tell whether a retry helps: the memory answers (`memory_pressure`, `pool_full`, `bigstep_time_cut`, `heap_busy`, `bigstep_busy` for its memory check, round 2 fixes B5) carry it with their facts and no wait, and nothing in the server, the client, the MCP servers or the evaluation harnesses repeats a refused or failed call by itself (a session create decides on one memory reading; `ISABELLE_MEMORY_ADMISSION_RETRIES` is gone). Fill-step parking stays: a parked step never ran. Every error class in `server/app/errors.py` (and `services/heap_errors.py`) states the four in its own body, every answer is built by `api/v1/answers.py`, and `tests/test_caller_contract.py` fails a hand-built `HTTPException` or 4xx/5xx `JSONResponse`. Step, chunk, document and big-step answers carry `state`, `retry` and `note` (`api/v1/outcomes.py`; Scala `Repl_Result.in_node/inserted/timed_out`); sledgehammer answers `outcome: not_run` with `error` when there is no goal. A session the server ended answers 404 `session_gone` with when and why (and a fill job's last state); a backend error is 502 `backend_error` with Isabelle's own line; the memory 503's tier is `memory_state`. A rollback never removes a document load (409), a rejected theory header inserts nothing (rolled back in both modes), `enter_theory` with imports never inserts a second header (the same header again is a no-op; a theory that holds other text is 409 `theory_already_begun`, SRV-42), a `report: false` load that timed out or inserted nothing answers `reset` (SRV-40), checkpoint ids are never reused. Cancelling a fill job (`DELETE …/fill_sorries`, release, either close) returns once its last step has left the session, and release and both closes report the job as `fill_job` (SRV-39). The MCP servers pass the fields through with advice (`mcp_servers/common/memory_advice.contract_answer`): `retry: unknown` gets no time, the advice gives the facts and leaves the choice to the caller; in the MCP's memory answer `state` is what the call left and `memory_state` the tier; neither MCP server repeats a caller's call (a lost scratch or file session answers `session_gone` and the next call takes a fresh one; an answer whose `state` is `discarded`, a 200 as well as an error, drops the session at once in both MCP servers (only the session it was about: a late answer never drops a theory entered after it, MCP5-1), and a fill status or cancel that answers 404 `session_gone` drops the file's binding, MCP4-1; a read during which the fill job ended answers `fill_ended_during_call`) (owner, round 2 decision 3); they pass a memory answer's `memory_scope`, `heap_mb`, `rss_mb` and `probe_age_s` through and word the advice by scope (`prover_cap`: change or split the text, no release advice; `container`: it may work once memory frees, read the memory tool first); `check` names the MCP's own memory tool, and their memory status tools show `admission` and `suspension` as facts (`mcp_servers/common/memory_facts.py`; round 2 fixes B1–B3, MCP side); an LSP load that a memory error reset makes the next sync load the file again (A8); the client raises `client._base.ServerError` with them. Audit and evidence: `claude-work/2026-11-17-plan-caller-reporting-and-features/`, `claude-work/2026-11-17-impl-caller-reporting/`.

### The memory safety net (owner, round 2 decision 8, re-decided 2026-11-21; `EVAL_D8b.md`)
A ladder that works on any host, using only IPS's own processes, Isabelle/PIDE and Poly/ML (an OS-specific signal is optional, with a fallback, and never fails the server). Built before the merge (round 2 fixes Part F): **L1** a full GC in sessions with no operation, by PIDE's protocol command `ML_Heap.full_gc` (the one jEdit's memory monitor sends; `services/memory_gc.py`, the backend's `full_gc`): at the ok tier a session idle for 60 s, at warning and above every session with no operation, largest heap first, once per idle period, as the session's operation (never during a step; a call that arrives waits for it on the session's lock, and a release or a close waits too, bounded by the GC's own bound, `memory_gc.held_off`; the GC settles by the next memory probe, which Isabelle2026's protocol loop runs after the GC; second fix round F1), leased sessions included but not one that owes a new lease's reset, so it never edits a document (F3); the GC pass runs before the relief's evictions, L1 before L2 as the ladder says (owner; third fix round B2, NET4-4), starts no GC after half the sweep interval (F2), and runs in no sweep that found the gateway dead; the relief waits for the pass at most that budget: a GC still running goes on and the relief skips its session, which is in use (owner Q3 (a), fourth fix round B3, MEM5-2); the sweep reads the memory tier once whatever the setting, so L1 and the interval follow it with memory management off too (B3, NET4-2); **L9** Poly/ML's out-of-store line read from the prover's stderr (the memory error above, F2; each line a call reads is recorded once with its own time, second fix round F4); **L10** on Linux the server raises `oom_score_adj` on its own processes so the kernel's OOM killer follows the ladder (`services/oom_ranking.py`: solvers 1000, builds 900, sessions with no lease 800, leased idle 500, leased with a running operation 300; the gateway JVM and the server are never written, only the server's descendants; the first lowering the kernel refuses switches it to raise-only; another OS or a failed write logs once). Each action is recorded (`services/safety_net.py`) and shown in `GET /api/v1/memory`, never with a process id (F4). After a close, the part of a session's last RSS that the reading does not yet show freed counts as freed for admission, at most `ISABELLE_MEMORY_RELEASE_LEDGER_S` (20 s; B4, partial credit second fix round B2); a dead prover's session is credited nothing (its memory left with the prover). Reading the ledger changes nothing: only a real reading prunes it (the create path, a build's admission, the memory facts), and one answer takes its credit once, for every dry run in it (third fix round B1, MEM4-1). Each reading's drop is taken once, first-ended first (`services/release_ledger.py`; MEM4-4), so the facts' dry run and a real create read one credit (MEM5-6); a prune reads and writes in one hold of the ledger's lock (MEM5-1). The rest of the ladder (soft release with resume, L2–L7, PSI) is recorded for after the merge.

### Pooling and Idle Cleanup
The server maintains a pool of warm Isabelle sessions. Idle sessions (older than IDLE_TIMEOUT_SECONDS) are automatically cleaned up by a background task. When the pool is exhausted, new sessions are created on-demand up to POOL_SIZE, then LRU eviction occurs.

### Small-step vs Big-step Verification
- **Small-step** (execute_command): Interactive, maintains session state, allows checkpoints and rollback. Used for step-by-step proof development. The request `timeout` is a JVM wall budget: a command still running when it expires is ROLLED BACK and reported as `success=false` with a timeout error (retry with a larger timeout) — it never keeps running in the background (ISSUES.md Bug 15). The one exception, a timed-out incremental `PUT …/document`, keeps its command, shows it as `background_since` and is bounded by `ISABELLE_KEEP_MAX_S` (SRV-23).
  Every step, chunk and document reports `used_sorry` (a `sorry` in the text, or a fact it added that rests on one, also an earlier one; both modes) and `oracles` (U16, SRV-33). The strict mode below is best effort, with known holes (SRV-36: a step read after a document that ends inside an open literal; SRV-37: a theory imported by path), so it is not a guard against an adversarial agent; it is frozen (owner, 2026-11-19). In the strict mode a cheat word (`quick_and_dirty`, `skip_proof`, `smt_oracle`, `eval`, `normalization`, `inductify`) or an unnamed top-level goal (keyword kind `thy_goal_stmt`, names read with Isabelle's own statement grammar, so `lemma "":` is unnamed) is refused with 422 `strict_refused`: before the step runs, on its text, and again after it, on the step's own commands as PIDE parsed them (round 3 review IR-18, IR-19); `sorry` stays a flagged placeholder (owner O9); a fact resting on any other oracle, or on a proof that failed, fails the step; and every failed step is rolled back in the same call (owner O15 (a)), with Isabelle's own error. A step or chunk must start at a token boundary as PIDE reads the node: one whose text continues a comment, string or cartouche the earlier text left open fails with a plain error, in both modes (strict rolls it back; permissive keeps it as Isabelle reads it; IR-40, owner O21). Responses also carry `failed_proofs`, the facts the text added that rest on a proof that failed, with Isabelle's error (IR-44). A strict document keeps Isabelle's errors, also with `report: false` (IR-41), and is reset on a door finding, an oracle, a check that could not run or a load that timed out (owner Q1); the fill input is refused (IR-47), and a fill job whose split-pass reload is refused or times out (also reset) ends `status: "error"`, its `error` saying why and that the document was reset, its rows and `patched_text` kept with the splits reverted (IR-61, owner 2026-11-17). A failed proof is a row of the walk, never `probe_failed`. Cost: two overlay queries per step; the fact names stay in the prover (IR-37).
- **Big-step** (verify_bigstep_text): Batch verification via isabelle build, no session reuse, good for whole-theory checking and parallelization. In the strict mode (`ISABELLE_ALLOW_ML_COMMANDS=false`) the build also runs a server-written check theory (`services/strict_check.py`, ML in `server/repl/src/ml/IPS_Strict.ML`; S3f, SRV-25): it refuses `sorry`/`\<proof>`, the tokens `quick_and_dirty`, `skip_proof`, `smt_oracle`, `eval`, `normalization`, `inductify` (Isabelle's own lexer, every spelling), unnamed top-level goals, and any fact resting on any oracle (quickcheck's generator equations excepted), and the error says which. `field` and `theory_name` are validated (SRV-27), and in both modes a `theory_name` Isabelle declares global (`Main`, `Complex_Main`, `Pure`, …) is refused with 422 `theory_name_refused`: the build would check the library's theory, not the text (IR-20). In the permissive mode big-step is a plain `isabelle build` with its own verdict. Big-step runs no walk, so its answers carry `used_sorry`, `oracles` and `failed_proofs` as `null` (B4). A build the kernel killed (its exit by signal 9, 137 or −9, or Isabelle's build-log record of the session's return code 137) is no verdict on the text: it answers 503 `memory_pressure` (`state: unchanged`, `retry: unknown`) and, at the critical tier only, suspends every session (round 2 decision 1, replacing B2's 200 `after_seconds`); this is told by process facts only, never the log's text (second fix round B1, MEM3-1). A build whose prover reached its own heap cap (Poly/ML prints "Run out of store", then "Failed to recover", and exits 1) is a failed build: 200, `success: false`, `retry: change_input`, as a failed proof answers; the same text fails again at the same cap, and the MCP-comparison arbiter scores it unsolved (MEM4-3). The project's client waits for a big-step answer for the request's `timeout` plus `client.execution.BIGSTEP_ANSWER_GRACE_S` (60 s, at least the server's kill of a timed-out build), so the 200 `larger_timeout` and the 503 `bigstep_time_cut` reach the caller (round 2 fixes C1). Its `timeout` is bounded (`> 0`, at most `ISABELLE_REQUEST_TIMEOUT_CAP`, finite) and covers the whole request: the waits for a build slot and for the same text's earlier build count in it, and a request whose budget runs out while waiting answers 409 `bigstep_busy` (nothing was built, `retry: after_seconds`); the memory gate runs again once the build's slot is held, for heap builds too (B9). Both memory checks keep the request's deadline too (a check that cannot finish in time answers 409 `bigstep_busy` naming the memory check) and run on two threads of their own (`MemoryPolicyMixin._admission_executor`), so a default thread pool full of session operations cannot hold a big-step or heap admission (isolation round 2 E1, BIG-2); the heap route's first check runs there too, bounded by `Heap.ADMISSION_WAIT_S` (30 s; past it 409 `heap_busy`, `retry: unknown`, nothing built; round 2 decision 4 (b)). A build that times out answers in one of two ways (owner Q2 = (c), isolation round 2 B3): when the waits before it started (a build slot, the same text's build, the memory admission, the first read of Isabelle's global-theory table) took at most max(`Timeouts.BIGSTEP_SETUP_ALLOWANCE_S` = 1 s, `BIGSTEP_SETUP_ALLOWANCE_FRACTION` = 5% of the timeout) (`build_verify.setup_allowance`; round 2 decision 2 (b)), the build had its full time and the answer is 200, `success: false`, `state: unchanged`, `retry: larger_timeout`; when they took more, the build did not have its full time and the answer is 503 `bigstep_time_cut` (`state: unchanged`, `retry: unknown`; `build_s`, `waited_s`, `timeout_s` in the body): nothing was verified, a server error, not a verdict. Its cache is keyed by the text, `theory_name`, the field, its dependencies and the mode, and capped (B3). The MCP-comparison arbiter records the server's `ml_mode` with every score (audit F7); it scores by the answer's `retry` (solved: `theory_verified`; unsolved: `change_input`, `larger_timeout`; no verdict: any other word, `unknown` included, or no answer at all), and it stops the run (exit 2) only on an answer that proves the setup wrong (no `retry`, as from a server older than the caller contract such as `main` at c723e06, a body that is not JSON, `retry: never`, a 422 on its own input, `theory_name_refused`; round 2 fixes D2), keeping the attempt unscored for `--resume` (`common/arbiter.py` `ArbiterStop`, `run_until_stopped`; see Evaluation Workflow); no check says whether a permissive score rests on ML in the text (the gate that tried was removed, owner 2026-11-19; a checker is designed and frozen, 2026-11-20). A timed-out build is killed with its Poly/ML process (each build carries a marker in its environment, SRV-38).

### Sledgehammer Integration
Sledgehammer is exposed end-to-end as a small-step automation primitive: the `isabelle_pool_server_sledgehammer` Query_Operation in server/repl/src/ml/REPL.ML runs Isabelle's sledgehammer as a PIDE overlay on a host command (Document_Utils.overlay_query), Backend_Probes.sledgehammer hosts it on the document's last command (the LSP-like sledgehammer_at hosts it on the command at a given line — same operation), and the FastAPI endpoint POST /api/v1/sessions/{session_id}/sledgehammer (routes/automation.py, schemas SledgehammerRequest/SledgehammerResponse) runs it on the current proof goal under a lease. Outside a proof it returns no suggestions. No text edit is made, so nothing can leak into the proof script. `success` (and `found` of `/sledgehammer_at`) is true only for a `Try this:` line; both carry `outcome`/`method` from success_checker.classify_sledgehammer. The server-side **fill_sorries job** (merged 2026-10-21 from impl-de-sorry) builds on the same mechanism: the `isabelle_pool_server_sledgehammer_fill` Query_Operation (max_proofs, optional prover list, a `subgoals=N` line) hosted on a command by chunk-report index (Document_Utils.sledgehammer_at_command_json, SessionFillMixin in services/session_memory.py); services/fill_sorries.py runs it sequentially on every `sorry` of a submitted text, patches the proof, reports an ETA, and is started/polled/cancelled via routes/fill.py; services/sledgehammer_slots.py is the one tier-aware counter for interactive sledgehammers and fill steps (`ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER` at tier ok, 1 at warning, 0 at critical — jobs park, interactive calls are refused; with memory management off the tier is ignored, so a wait for a slot is a queue, never a park: MEM5-3); services/atp_attribution.py walks the gateway JVM's descendants (the solvers run in their own sessions under `bash_process`) and attributes their RSS to the session whose step runs (`sledgehammer_mb` / `_peak_mb` / `_shared_with` in `GET /api/v1/memory`). The LSP MCP exposes it as `isabelle_fill_sorries` / `isabelle_fill_status` / `isabelle_fill_cancel`. Each interactive suggestion is checked the same way (owner ii (a); 10 s in all): `success` / `found` / `outcome: proved` only for one that rests on no sorry; the others are listed only in `rests_on_sorry: [{method, lemmas, assumptions, reason}]`, never in `suggestions`, `results` or `raw_output` (an unchecked one too; owner Q3, second fix round A5; both MCP sledgehammer tools filter the same way, `mcp_servers/common/proof_search.py`); their `Try this:` line, and the status line of a prover that is that proof's method ("simp found a proof...", "simp: Duplicate proof"; Isabelle2026 runs try0's methods as provers), are in none of `suggestions`, `results`, `raw_output` (fourth fix round R-1), and the MCP's advice names `assumptions` too (SORRY5-6); an `apply` or `prefer i apply` suggestion (sledgehammer prints one for a goal with two or more subgoals) is checked on its subgoal like a `by` (owner, third fix round A2, SORRY4-2); a check that could not run is said apart from one that rests on sorry, with `retry: unknown` (`change_input` when every proof rests on sorry; never `safe`), and `/sledgehammer_at` carries `state` and `retry` then; when all rest on sorry, `outcome: rests_on_sorry`, `error` names the lemmas, `retry: change_input` (no `del:` there; FILL2-10). NOTE: the Query_Operation registrations are intentionally at the top level of REPL.ML, outside the `Repl` struct (the struct only holds the extraction functions); see commit ca73379 for the original placement conflict.

### Caching (Optional)
Session caching can be enabled to reuse initialized sessions for the same import dependencies. By default disabled to avoid stale state issues.

## Common Issues & Troubleshooting

**"Bad component..." during Scala/Isabelle compilation**
- Create an empty file under Isabelle's Admin/components path before rebuilding.

**Server starts but commands fail immediately**
- Inside container: verify which isabelle, java -version, python --version are correct.
- Run ./server/repl/Admin/init to ensure Isabelle components are initialized.
- Run `isabelle scala_build` to rebuild the Scala backend (compile errors show there).

**pip install -r requirements.txt fails**
- There is no requirements file: every dependency lives in pyproject.toml. Use `pip install -e ".[mcp,dev]"` (extras `mcp`, `eval`, `dev`).

**Docker container is up but API not responding**
- The entrypoint starts the server automatically; the gateway JVM takes 1-2 min. Check `docker compose logs -f isabelle-pool-server` and `curl localhost:8000/readyz` (503 until the gateway is up). If you overrode `command:` to `bash`, start it yourself: `python -m server.app.main`.

**pip install -e . fails with dependency issues**
- Ensure pip is upgraded: pip install --upgrade pip.
- Runtime deps (pyproject.toml): fastapi[standard] (brings uvicorn, httpx, watchfiles), py4j, prometheus-client, prometheus-fastapi-instrumentator.
- Extras: `mcp` (`mcp>=1.14.1,<2` — mcp 2.0 removed `mcp.server.fastmcp`; older versions do not pass `Optional[Context]` to a tool, MCP-2), `eval` (pandas, matplotlib, openai, pyyaml), `dev` (pytest, black, isort, pylint, mypy, pre-commit).

## File Structure Summary

```
repo_root/
├── server/repl/                   # Scala/ML backend with Py4J gateway (Isabelle component; moved under server/ 2026-09-27)
│   ├── src/main/scala/repl/       # Core backend (17 .scala files)
│   ├── src/ml/REPL.ML             # ML-side Query_Operations (goals/facts/state/sledgehammer) for the overlay queries
│   ├── src/python/                # Python wrappers for gateway
│   ├── thys/                      # Cached wrapper .thy files
│   ├── Admin/                     # init (component registration), ensure_settings.sh (ML heap cap + GC logs),
│   │                              #   container_entrypoint.sh (init -> settings -> exec server)
│   ├── etc/build.props            # Isabelle component build (isabelle scala_build); build.gradle is IDE-only
│   └── README.md
├── server/                        # FastAPI server
│   └── app/
│       ├── main.py                # FastAPI app, middleware, exception handlers
│       ├── api/v1/router.py       # Aggregates api/v1/routes/*.py (one module per concern) + deps.py, serializers.py
│       ├── api/v1/schemas/API_models.py  # Pydantic request/response models
│       ├── services/
│       │   ├── session_manager.py # Session pool, LRU, lease management
│       │   ├── session.py         # Per-session state, small-step execution
│       │   ├── build_verify.py    # Big-step verification
│       │   ├── threaded_backend.py  # Thread pool for backend ops
│       │   ├── internal_models.py # Internal domain models
│       │   ├── theory_chunks.py   # Command preview helpers
│       │   ├── theory_parsing.py  # Canonical theory-header parsing (also POST /parse_theory_header)
│       │   ├── heap_pool.py       # Verified per-project heaps (isabelle build -b)
│       │   ├── memory_monitor.py  # cgroup memory admission gate (+ gateway_children_rss for ATP attribution)
│       │   ├── memory_hooks.py    # run_with_memory_hooks / track_atps around backend calls (api/v1 re-exports)
│       │   ├── fill_sorries.py    # fill_sorries job: per-session sledgehammer on every sorry, patch, ETA
│       │   ├── fill_checks.py     # FILL2-10: judge a found proof (rests on sorry?), depends_on, drop
│       │   ├── fill_final.py      # the final check: patched_text loaded and checked when a job ends (A2)
│       │   ├── fill_rows.py       # the rows the final check covers; ended_record (the 404 record)
│       │   ├── fill_ends.py       # stopped_by and final_check.cause: the end words, defined once
│       │   ├── fill_memory.py     # a fill load's or step's memory error (the store line before a discard)
│       │   ├── fill_patch.py      # patched_text's replacements and hosts (from fill_sorries)
│       │   ├── memory_suspension.py  # a memory error: undo, 503, the critical-tier suspension
│       │   ├── memory_gc.py       # L1 of the memory safety net: idle GC by ML_Heap.full_gc
│       │   ├── release_ledger.py  # the release ledger's rule: a drop taken once, first-ended first
│       │   ├── sledgehammer_slots.py  # tier-aware slot counter (interactive sledgehammer + fill steps)
│       │   ├── atp_attribution.py # solver RSS sampled from the gateway tree, attributed per session
│       │   ├── success_checker.py # Result classification (+ classify_sledgehammer)
│       ├── core/
│       │   ├── config.py          # Environment-based config
│       │   ├── logging.py         # Structured logging setup
│       │   ├── metrics.py         # Prometheus counters/gauges
│       │   ├── input_guards.py    # strict-mode verdict filter (ML, ML antiquotations, axiomatization; not a security boundary), safe names, heap roots
│       │   └── diagnostic_guard.py # /diagnostic command allowlist
│       ├── errors.py              # Custom exception classes
│       └── dependencies.py        # FastAPI dependency injection
├── client/                        # Async Python client — own package (client/pyproject.toml), httpx only,
│   ├── async_client.py            #   never imports server code (tests/test_dependency_rules.py)
│   └── __init__.py
├── mcp_servers/                   # stepwise/ (chunk-centric MCP), lsp/ (file-sync MCP), common/; imports client only;
│                                  #   a connection's prover sessions are released when its MCP session ends
│                                  #   (common/connections.py; a reconnect starts anew, MCP-1); under stdio the
│                                  #   end (stdin EOF) and a SIGTERM (run_stdio, at most 1.5 s) also close the
│                                  #   LSP's warm scratch sessions, every release at once (MCP3-1), and a session
│                                  #   still busy past the client's grace stays leased until the lease reaper
│                                  #   (MCP2-4); a memory answer's first line follows `state`, and a session the
│                                  #   server lost or discarded is dropped, so the next call starts a new one
│                                  #   (MCP3-2); a stepwise verify_batch item's or enter_theory's session stays
│                                  #   recorded until its close is seen (MCP4-2); an HTTP LSP app's shutdown
│                                  #   closes the warm scratch pool (common/connections.run_http, MCP4-4); the
│                                  #   idle release (ISABELLE_MCP_[LSP_]IDLE_RELEASE_S) is off by default;
│                                  #   records key a handle that holds the MCP session object weakly
│                                  #   (decision 7)
├── deploy/                        # Dockerfile (ISABELLE_VERSION from .env), setup.sh (Docker, --install-docker),
│                                  #   native_setup.sh (--system/--systemd), lib.sh (shared status/smoke helpers),
│                                  #   apt_packages.txt + isabelle_mirrors.txt (shared by image and host install),
│                                  #   isabelle-pool-server.service (systemd template), export_turnkey.sh +
│                                  #   Dockerfile.export (turnkey image), monitoring/ configs
├── docker-compose.yml             # root; build context . with dockerfile deploy/Dockerfile
├── evaluation/                    # Benchmarking and analysis (imports client only)
│   ├── scripts/                   # eval_smallstep_server_client_*, eval_bigstep_*, consolidate_runs, preprocess
│   ├── results/                   # consolidated benchmark_runs.json/.csv (+ README); raw run files removed
│   ├── MCP-comparison/            # cross-MCP harness
│   ├── HOL_corpus/Examples/processed  # Small example corpus (safest for testing)
│   └── runs_analysis.ipynb        # reads results/benchmark_runs.json
├── examples/                      # demo.ipynb (API walkthrough incl. sledgehammer), figs, heap_demo_project
├── docs/                          # DESIGN_CHOICES.md, ISSUES.md, devnote.md, INSTALL_MANUAL.md (by-hand install steps)
├── archive/                       # frozen material: rc0-image/ (how the RC0 image was built)
├── tests/                         # unit tests; dependency-direction and 600-line size gates live here
├── pyproject.toml                 # package + ALL deps (extras mcp/eval/dev), tool config
└── README.md                      # User documentation
```

## Additional Resources

- **API Documentation**: the live spec at /openapi.json (Swagger UI at /docs)
- **Isabelle Proof Engine**: See the official Isabelle 2026 documentation for proof state semantics
- **Theory Corpus**: evaluation/HOL_corpus/Examples/processed/ - small example theories for smoke tests
- **History**: the two earlier REPL prototypes this server grew out of were removed from the repository on 2026-11-10 (unpublished); `archive/rc0-image/` keeps the RC0 image notes
- **Demo**: examples/demo.ipynb walks through the API (including a sledgehammer-via-step example); examples/figs/ holds report write-up material
- **Feature tour**: examples/features.ipynb, one section per caller-visible feature, raw HTTP (helpers in examples/features_support.py), each ending in an `assert`; light (owner, 2026-11-19: the one server it is pointed at, `IPS_URL`; one session; no build, no ATP; a mode-specific section shows the server's own mode). **Every new caller-visible feature adds a section there** (owner, 2026-11-17), as light as the feature allows, and the live layer runs it
- **Known Issues**: docs/ISSUES.md tracks open bugs and design discussions

## Response Style

End every response with: 喵(ゝ∀･)⌒☆
