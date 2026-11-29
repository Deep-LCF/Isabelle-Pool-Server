# Architecture

What the Isabelle Pool Server's code is made of, where each part lives and how the parts run
together. The reasons for each choice are in [DESIGN_CHOICES.md](DESIGN_CHOICES.md) (its §4 states
the rules in force), the memory designs in [MEMORY.md](MEMORY.md), the developer's workflow in
[DEVELOPMENT.md](DEVELOPMENT.md). This page holds the architecture text that CLAUDE.md and AGENTS.md
carried until 2026-11-29.

## Overview

**Isabelle Pool Server** is a containerized system for machine learning research on formal theorem
proving. It provides a RESTful API to interact with the Isabelle theorem prover (Isabelle2026,
selected by the `ISABELLE_VERSION` build arg in `deploy/Dockerfile`; the 2026 release candidates
also build, Isabelle2025-2 and earlier do not (the PIDE header API changed in 2026-RC1)) through a
three-tier architecture:

1. **Scala/ML backend** (`server/repl/`) - Isabelle REPL wrapping via Scala/ML, exposing
   interactive proof state operations: it wraps Isabelle as an interactive REPL using
   Isabelle/Scala and Isabelle/ML, exposed to Python via Py4J. State queries (goals, facts,
   sledgehammer) run as PIDE overlay `Query_Operation`s — no document edits (since 2026-09-30,
   ISSUES_ARCHIVE.md Bug 14).
2. **FastAPI server** (`server/`) - RESTful HTTP service with session pooling, resource management,
   and lease-based concurrency; big-step/small-step verification, sledgehammer, checkpoints, heap
   pool, Prometheus metrics.
3. **Python async client** (`client/`) - User-facing SDK for small-step (interactive) and big-step
   (batch) proof verification; with the **MCP servers** (`mcp_servers/`), the agent bridges.

**Core purpose**: Isabelle as a managed, concurrent service (the Isabelle counterpart of Kimina Lean
Server). Three uses on one core: a training/evaluation environment for LLM provers (small-step with
checkpoints/rollback, chunk, big-step), a verification service for single theories or batch
workloads (batch loop is client/MCP-side — no server job queue), and a platform for many concurrent
agents (MCP servers; agents are isolated, not coordinated; no authentication — trusted network
only).

## Technology stack

- **Theorem prover**: Isabelle 2026 — the `ISABELLE_VERSION` build arg in `deploy/Dockerfile`
  (default `Isabelle2026`; the 2026 release candidates also build; `Isabelle2025-2` and earlier do
  not, the PIDE header API changed in 2026-RC1). Heaps are version-locked: never share a user-data
  volume across versions.
- **Python**: 3.12 in Docker; 3.11+ for local dev (`requires-python >=3.11`). On the maintainer's
  host Python lives in the conda env `IsabelleGym` (`conda run -n IsabelleGym ...`); in the
  container it is `/usr/local/bin/python`.
- **Scala**: Scala 3, compiled by Isabelle itself (`isabelle scala_build` from
  `server/repl/etc/build.props`; no Gradle/JDK in the install — `build.gradle` is IDE-only).
  scalafmt 3.8.3.
- **Interop**: Py4J (`server/app/gateway/repl_backend_gateway.py` ↔ one shared gateway JVM).
- **Web framework**: FastAPI + Uvicorn. **HTTP client**: `httpx`.
- **Metrics**: `prometheus-client`, `prometheus-fastapi-instrumentator`; Prometheus + Grafana +
  cAdvisor in compose.
- **MCP**: `mcp>=1.14.1,<2` (the `mcp` extra in `pyproject.toml`; mcp 2.0 removed
  `mcp.server.fastmcp`; older versions do not pass `Optional[Context]` to a tool).
- **Formatting/linting/type-checking**: `ruff` (format and lint, 100 columns; it replaces black and
  isort), `pylint`, `mypy` (strict).
- **Testing**: `pytest` (about 2800 unit tests, no Isabelle needed).

## Backend layer: server/repl/ (Scala/ML)

The REPL backend bridges Python ↔ Scala ↔ Isabelle/ML. It uses **Py4J** for Java/Python interop and
exposes Isabelle's interactive proof state through a custom Scala gateway.

**Key files:**
- server/repl/src/main/scala/repl/gateway/repl_backend_gateway.scala - Entry point for Py4J gateway;
  exposes the ReplBackendGateway object: the tagged backend factory (`get_repl_backend_tagged`; the
  tag is registered before the prover starts), `close_backend` and the orphan reaper
- server/repl/src/main/scala/repl/gateway/repl_backend.scala - Core backend class managing Isabelle
  sessions, state, and proof operations
- server/repl/src/main/scala/repl/prover/prover_sessions.scala - One headless session's start and
  stop through Isabelle's own `Server_Commands.Session_Start.command` / `Session_Stop.command`,
  called directly with the gateway's log (no `isabelle server`, no socket, no `servers.db` row);
  `Session_Manager` keeps each `Headless.Session` in its own map and its shutdown makes the last
  `stop()` on it
- server/repl/src/main/scala/repl/queries/backend_probes.scala - Read-only state queries (subgoals,
  in-proof, facts, sledgehammer, proof state) run as PIDE OVERLAY queries on the document's last
  command via Document_Utils.overlay_query — no document edits, no ML→Scala channels (since
  2026-09-30). The proof state and the local facts are Isabelle's own query operations
  (`print_state`, `print_operation` "theorems": one block as Isabelle sends it), and `/diagnostic`'s
  `find_theorems` / `find_consts` run as Isabelle's query operations of the same names
  (`queries/find_query.scala` maps the command and its `(limit with_dups)` options to their
  arguments), so a fill job does not refuse them; probe_transient (POST /diagnostic's `thm`, `term`,
  `print_*`, …) is the one insertion-based probe left
- server/repl/src/main/scala/repl/document/thy_parsing.scala - Theory headers read by Isabelle's
  `Thy_Header` (`header_json`: one stateless gateway call, no session; name, imports, keywords,
  abbrevs, the sessions the imports name with the sessions each requires in Isabelle's session
  graph, or Isabelle's error); it serves `POST /api/v1/parse_theory_header` and the full-file
  document load's theory name
- server/repl/src/ml/ - the ML side, one file per function of the system (restructure step 13, owner
  1a = M1), each query's Query_Operation registration beside the code it calls, at the top level
  after the file's structure. `server/repl/thys/init.thy` is the one list of them, loaded in its
  order: `IPS_Strict.ML`, `IPS_Text.ML` (plain text, Sledgehammer's outcome lines),
  `IPS_Sorry_Check.ML` (fill_check, fact_records), `IPS_State_Queries.ML`
  (isabelle_pool_server_goals / in_proof / global_facts; the state and local facts are Isabelle's
  own `print_state` / `print_operation`), `IPS_Sledgehammer.ML` (sledgehammer / sledgehammer_fill
  (isar flag)), `IPS_Fill_Probe.ML` (fill_probe: try0, goal shape and `intro` leaf count, nitpick),
  `IPS_Prover_Pid.ML` (the pid's protocol command), `IPS_Strict_Queries.ML` (strict_before /
  strict_after) (NOTE: path is src/ml/, not src/main/ml/). Every theory a session starts on is made
  from `init.thy` by `server/app/gateway/thy_init.py` (owner 1b = (c)): a generated
  `wrap_<hash>.thy` for its imports, or for a session with none the default theory `IsabelleREPL`
  (`DEFAULT_THEORY`, imports `HOL.Main`), both untracked; a wrapper is written only when its text
  differs (a temporary file and `os.replace`). The sorry-check harness builds its base theory the
  same way (`tests/ml_harness/ml_template.py`)
- server/repl/src/ml/IPS_Strict.ML - the strict mode's checks, one source for big-step's check
  theory (strict/strict_check.py) and small-step (every session's theory loads it first; the
  `strict_before` / `strict_after` queries of IPS_Strict_Queries.ML; strict/strict_steps.py):
  Isabelle's lexer finds the cheat words and unnamed goals, and the oracle walk finds facts resting
  on `sorry` (skip_proof) or another oracle
- server/repl/src/ml/IPS_Sorry_Check.ML holds the sorry check, design A (the replacement round;
  owner, 2026-11-24): the query `isabelle_pool_server_fill_check` replays a found proof at its host
  on a goal of its own (Isabelle's `subgoal` without its focus: `Proof.internal_goal` of the host's
  subgoals, its context and chained facts, unforked) and reads `Thm_Deps.all_oracles` of the theorem
  it closes (Q1; the Scala answer is `{checked, skip_proof, oracles, rests_on, error}`); the
  interactive Sledgehammer filter reads the same on its subgoal; `fact_records` lists Isabelle's
  record of every fact the theory stores, with the report index of the command that bound it (Q3,
  the fill job's lemma verdicts). No hypothesis, enclosing goal or parallel node is read: the old
  detection (the climb, case premises, obtain levels, the parallel recogniser, `may_rest_on`,
  `prior`) was removed (then REPL.ML, 1477 → 821 lines). The record's pin covers every ML file
  `init.thy` loads. The harness `tests/ml_harness/` records every case in three modes (plain; the
  document in parallel; the document in parallel with the check in an interactive worker), all
  equal, in `tests/fixtures/sorry_check_record.txt`. The known limits are Isabelle's own blind
  spots, listed once in `client/fill_limits.py`.
- server/repl/src/main/scala/repl/document/thy_*.scala - Theory parsing, status tracking, and
  checkpoint utilities
- server/app/gateway/repl_backend_gateway.py - Python wrapper (ReplBackendGatewayProcess) that
  spawns the Scala gateway as a subprocess and manages the Py4J bridge; the bridge is authenticated
  by a per-start token that reaches the JVM with IPS's `ISABELLE_*` settings as one JSON line on its
  stdin (never argv, logs or any environment; Scala `Repl_Settings`). Every `isabelle` process the
  server starts (gateway, big-step, heap pool) gets only `HOME`, `PATH`, `USER`/`LOGNAME` from the
  server's environment (`server/app/core/isabelle_env.py`, REPL-34), so a theory cannot read a
  server variable through `$VAR`
- server/repl/etc/build.props - Isabelle component build description: `isabelle scala_build`
  compiles the backend into server/repl/lib/repl.jar (run automatically by `isabelle scala` at
  gateway start; the Dockerfile and native_setup.sh run it eagerly) and registers the component's
  Isabelle tools, each a fixed-argument call of an Isabelle function with the user's preferences
  file off (`Options.init(prefs = "")`; round 7b, sheet 3.1 (b)): `isabelle ips_process_theories`,
  Isabelle's `process_theories`, big-step's build (`Heap.PROCESS_THEORIES_TOOL`); `isabelle
  ips_build_heap`, Isabelle's `Build.build` of one session with its heap stored, the heap pool's
  build (`Heap.BUILD_TOOL`), and with `-n` (no build) the heap's staleness check at every session
  start on a project heap (round 7c, sheet 2.5: exit 0 current, else 422 `heap_not_ready` stale with
  Isabelle's reason; no answer 502 `heap_check_failed`; one check at a time,
  `Heap.CHECK_TIMEOUT_S`); and `isabelle ips_global_theories`, Isabelle's table of global theory
  names (`Main`, `Pure`, …), which big-step refuses as `theory_name` (`Heap.GLOBAL_THEORIES_TOOL`;
  IR-20). server/repl/build.gradle is IDE-only.

**Build process:** Isabelle builds the component itself:
```bash
isabelle scala_build   # compiles server/repl -> lib/repl.jar; also runs implicitly at every gateway start
```

The component's own page: [server/repl/README.md](../server/repl/README.md).

## Server layer: server/ (FastAPI)

FastAPI application providing HTTP endpoints for session management (create, acquire, release) and
proof execution (small-step command execution, big-step theory verification).

**Architecture pattern: Lease-based concurrency**
- A session is held by one client at a time through an exclusive lease (X-Lease-Id header); a second
  acquire is refused while the lease is held
- Automatic idle timeout and cleanup
- When the pool is exhausted, idle unleased sessions are closed, the largest RSS first
  ([DESIGN_CHOICES.md §4.1](DESIGN_CHOICES.md#41-session-management-and-pooling))

**Key files:**
- server/app/main.py - FastAPI app setup, middleware (request logging, error handlers), lifespan
  (startup/shutdown with session manager)
- server/app/api/v1/routes/*.py - HTTP endpoints, one module per concern (health, sessions,
  execution, inspection, positional, automation, checkpoints, heaps, memory, fill — `POST/GET/DELETE
  /api/v1/sessions/{id}/fill_sorries`, the server-side sledgehammer job on every `sorry` of a
  submitted proof); server/app/api/v1/router.py aggregates them; api/v1/deps.py holds the
  `LeasedSession` dependency (lease check + session resolution + log context), the admin-token /
  path-segment guards and the app's session manager and heap pool (`get_session_manager`,
  `get_heap_pool`); api/v1/serializers.py holds response-shaping helpers; api/v1/tags.py the
  operations' tags (nine, by what a caller does; each route takes its tag where it is declared) and
  the five categories the API document gives as Redoc's `x-tagGroups`. No line cap; files are
  organised by function (see CLAUDE.md, "Code organisation").
- server/app/api/v1/schemas/*_models.py - Pydantic models for requests/responses, one module per
  route module (health, session, execution, inspection, positional, checkpoint, automation, fill,
  heap, symbol; `field_validators.py` the request fields' shared validators, `answer_fields.py` the
  shared field descriptions and `FailureAnswer`, the failure body a route's `responses=` names).
  Every route of the API router but `GET /api/v1/memory` declares a `response_model`; one whose
  answers `json.dumps` writes names `answers.JSON_DUMPS` as its `response_class`, so the model does
  not change a byte of them. The fill job's models type its words (`fill_models.py`: the rows,
  leaves, steps, final check and lemma verdicts; `tests/api/test_fill_words.py` ties each list to
  the fill code)
- server/app/sessions/session_manager.py - Session pool lifecycle and lease management (the sessions
  in an OrderedDict); which idle sessions a create or the relief closes is the relief's choice
  (`memory/memory_plan.py`, largest RSS first, one at a time; docs/MEMORY.md)
- server/app/smallstep/session.py - Per-session state, small-step command execution, checkpoints,
  rollback; a whole-document load resets the backend first only when it is not pristine
  (`_load_resets`: a call that may change the document reached it since its prover started, the
  session's creation or the last reset; `backend_used`, set in `gateway/backend_waits.call_backend`
  by every call but a read, `reads=True`: the snapshot reads, the overlay queries, the header read),
  when a new lease's clean start is owed, or with the Scala session cache on
- server/app/bigstep/build_verify.py - Big-step verification via Isabelle's `process_theories` (the
  component's `ips_process_theories`)
- server/app/gateway/threaded_backend.py - Thread pool wrapper for concurrent backend operations
- server/app/core/config.py - The settings: one pydantic-settings model per group (`Server`, `Heap`,
  `Repl`, `Memory`, `Timeouts`, `Logging`; `Gateway`, the settings only the Scala gateway reads;
  `Isabelle`, `ISABELLE_HOME`), each field naming its variable and describing itself, read once at
  the server's start (no other module reads a setting from the environment). `deploy/env_example.py`
  writes `.env.example` from the field descriptions (`python -m deploy.env_example`;
  `tests/repo/test_env_example.py` fails when the committed file differs). The MCP servers' settings
  are typed the same way, each in its own `config.py`

## Client layer: client/ (async Python)

Async HTTP client for end-users. Provides high-level workflows for session creation, command
execution, and theory verification.

**Key file:**
- client/async_client.py - PoolAsyncClient class with methods:
  - Session lifecycle: create_session(), acquire_session(), release_session(), close_session()
  - Small-step: execute_command(), enter_theory(), get_proof_state()
  - Automation: sledgehammer() - runs Isabelle's sledgehammer on the current proof goal; returns
    success/suggestions/raw_output/execution_time plus outcome (`proved` | `none` | `timeout` |
    `error`) and method — `success` is true only when a proof was found ("No proof found" used to
    count as success; changed 2026-10-18)
  - Fill job: fill_sorries() starts the server-side job on every `sorry` of a text (202; per-sorry
    results, ETA, `patched_text`), fill_status() polls it, fill_cancel() stops it. Its stages, its
    fields and the sorry check (design A): [DESIGN_CHOICES.md §4.6](DESIGN_CHOICES.md#46-the-fill-job-and-the-sorry-check-design-a).
  - Big-step: verify_bigstep_text(), verify_bigstep_file()
  - Checkpointing: checkpoint_session(), rollback_to_checkpoint()

`async_client.py` assembles `PoolAsyncClient` from `_base.py` and the mixins of `sessions.py`,
`execution.py`, `inspection.py` and `heaps.py`; `fill_limits.py` is the one list of the sorry
check's known limits. The client is its own distribution (`client/pyproject.toml`,
`pip install -e ./client`), httpx only, and never imports server code.

## MCP layer: mcp_servers/

Two MCP servers on the HTTP API, and their shared code; they import `client` only, and the
package is not named `mcp`, which is the SDK's name. Their usage: [mcp_servers/README.md](../mcp_servers/README.md).

- `stepwise/` — the chunk-centric MCP: `verify_chunk` is the single execution tool; settings
  prefix `ISABELLE_MCP_`, HTTP port 8848 (`app.py`, `pool.py`, `config.py`, `README.md`).
- `lsp/` — the file-sync (LSP-style) MCP: tools keyed by file path, scratch pool, heap tools;
  settings prefix `ISABELLE_MCP_LSP_`, HTTP port 8849 ([mcp_servers/lsp/README.md](../mcp_servers/lsp/README.md)).
- `common/` — env helpers, `GymPool` (the shared client factory), `is_not_found`, `dump_json`,
  the connection records, the memory advice and facts, the proof-search filter.
- Their dependencies: the `mcp` extra in `pyproject.toml`.

The former top-level `mcp_lsp_server/` / `mcp_stepwise_server/` shim packages were removed on
2026-10-05; launch commands are `python -m mcp_servers.stepwise.app` / `python -m
mcp_servers.lsp.app`.

## Runtime architecture

- **FastAPI lifespan** (`server/app/main.py`) constructs `SessionManager`, warms
  `ISABELLE_INITIAL_SESSIONS` sessions, starts the background cleanup task, and registers Prometheus
  pool gauges. An HTTP middleware attaches a request id (`X-Request-ID` header or generated) to the
  logging context and logs request start/finish.
- **Session pool** (`sessions/session_manager.py`) keeps warm Isabelle sessions in an `OrderedDict`
  (recency order; which idle sessions close is the relief's choice, the largest RSS first). Each session wraps a `ThreadedBackend`, which serialises all Py4J calls on a single worker
  thread. The cleanup sweep (`Sweep.cleanup_once()`, `sessions/sweep.py`) runs every blocking step
  in `asyncio.to_thread`; `/` and `/readyz` probe the gateway off the loop (Bug 16).
- **Gateway** (`server/app/gateway/repl_backend_gateway.py`) spawns one shared Scala JVM via
  `isabelle scala` and calls the tagged factory on `repl.ReplBackendGateway`; JVM stdout/stderr go
  to `logs/gateway-jvm.log`, Py4J reads are bounded by `ISABELLE_PY4J_READ_TIMEOUT` (900 s by default; the start raises it,
  with a warning, to the value derived from the other budgets, about 4250 s), backend
  creation by `ISABELLE_TIMEOUT_SESSION_CREATE` (600 s).
- **Gateway recovery**: if the shared JVM dies or wedges (Bug 9 `Event_Timer` detection),
  `SessionManager` rebuilds the gateway on the next request; `GET /readyz` returns 503 meanwhile.
- **Lease model**: clients acquire a session with a `lease_id` (`X-Lease-Id` header). A session has
  at most one lease, held by one client (a second acquire is refused); releasing it returns the
  session to the pool. Abandoned leased sessions are force-closed after `ISABELLE_MAX_LEASE_AGE`.
  Lease ids are never published (Bug 10); the admin listing is behind `X-Admin-Token`.
- **Memory gate**: every memory design, with its rule and its reason, is in `docs/MEMORY.md` (the
  single source; design (B) of the memory round, 2026-11-25, code in `server/app/memory/`). In
  short: `MemoryMonitor` reads cgroup memory (minus reclaimable `inactive_file`); each prover's heap
  comes from Isabelle's statistics stream (Scala `memory/heap_watch.scala`) and its RSS by the pid
  asked once at its start (psutil); a create or a build is admitted on a fresh reading alone (no
  size estimates), creates run one at a time, the pool is by count; one relief procedure
  (`memory/memory_plan.py`) closes idle unleased sessions one at a time, largest first, a reading
  after each, for a refused create and for the sweep at critical; a memory error answers its own
  call only (503 `memory_pressure`, no suspension); no GC is ever requested; a refusal is not
  retried (owner, 2026-11-20: the caller decides, `retry: unknown`).
- **Wall budgets (Bug 15)**: the request `timeout` on `POST .../commands`, `verify_chunk`,
  `diagnostic` is a JVM wall budget — an expired command is **rolled back** and reported
  `success=false` with a timeout error; it never keeps running. Read-only queries
  (goals/facts/state) are overlay queries with their own budgets (`ISABELLE_REPL_*_TIMEOUT`) and
  never wait on a running command. The Python-side future timeout is request timeout +
  `ISABELLE_TIMEOUT_BACKEND_GRACE`. Python's waits follow one rule
  (`server/app/gateway/backend_waits.py`): each call's JVM budget plus that grace; a report call
  waits request timeout + 2 x probe budget + grace, as do a reset and a session start. A job whose
  wait expires before it starts is cancelled (never run, retry safe); one that was running leaves
  the state unknown (504, the session stays usable).
- **Sledgehammer**: a PIDE overlay on the current goal (`isabelle_pool_server_sledgehammer`
  Query_Operation); the sledgehammer slots (`automation/sledgehammer_slots.py`) cap in-flight
  sledgehammers to a fixed `ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER` to avoid OOM-killing the gateway
  (Bug 6), and start no new solver while a fresh reading says critical. The overlay budget is the
  ATP timeout plus a grace of half the timeout, 30 s at least
  (`Backend_Probes.sledgehammer_grace_ms`, `core/budgets.py`); a budget expiry answers 504
  `BackendTimeout` with the budget named, not a generic 500 (2026-11-09).
- **fill_sorries, staged** (2026-11-10, `fill/fill_stages.py`): per sorry, try0
  (`isabelle_pool_server_fill_probe` also reports the goal, its conclusion shape and the `intro`
  leaf count) -> nitpick when try0 fails (a genuine counterexample makes the row `false`) ->
  sledgehammer per subgoal -> one `isar_proofs = true` retry when a proof did not reconstruct ->
  intro-split into `apply (intro conjI impI allI ballI iffI)` + `subgoal sorry` x K + `done` with a
  second pass on the leaves (reverted when none proved); `parallel` sibling sessions with the same
  imports share the targets, bounded by the slots.
- **Big-step verification**: `BuildVerifier` writes the theory into a temporary folder and runs
  Isabelle's `process_theories` on it (the component's `isabelle ips_process_theories`: the theory
  as Isabelle's private `Draft` session, no ROOT, no build database left); results are cached by
  SHA256. Endpoint `POST /api/v1/sessions/bigstep` (lease-free).
- **Heap pool** (`heaps/heap_pool.py`, routes `heaps.py`): verified per-project heaps built with
  Isabelle's `build -b` (the component's `isabelle ips_build_heap`; launcher from `ISABELLE_HOME`,
  else `/opt/isabelle`), stale when Isabelle's own `build -n` of the session says so at a session
  start (`check_stale`; a project without its own ROOT also has its written ROOT compared),
  task-group tenancy, destructive endpoints admin-token gated (Bug 13). Its `STATE_DIR` /
  `ALLOWED_ROOTS` defaults are host-aware: `~/.isabelle/heap_pool` and `<repo>:~/.isabelle`
  (`/root/.isabelle/heap_pool` and `/app:/root/.isabelle` in the container).
- **Checkpoints**: issued ids only; an unknown/invalidated id fails all-or-nothing (Bug 22).

## Dependency direction

Enforced by `tests/repo/test_dependency_rules.py`: `client` imports nothing from this repo;
`mcp_servers` imports `client` only; `server` imports neither `client` nor `mcp_servers`; nothing
here imports the evaluation (its own repository, where `evaluation` imports `client` only);
nothing imports `archive/`. The client gets everything it needs from the server through HTTP
endpoints (e.g. the canonical header parser at `POST /api/v1/parse_theory_header`), so the two stay
consistent. Inside `server/app`, a module imports only from its own layer and the layers below it
(Import Linter, `[tool.importlinter]` in `pyproject.toml`).

## File structure

The evaluation and benchmarking scripts, their consolidated results, the cross-MCP comparison
harness and the memory-scaling and training-metrics experiments live in a repository of their own
(the evaluation repository, since 2026-11-27; it installs this repository's client and names an IPS
checkout with `IPS_CHECKOUT`). This repository contains the deployment files and monitoring stack
(`deploy/`), a demo notebook (`examples/`), read-only history (`archive/`), and implementation
notes/artifacts from prior agent sessions (`claude-work/`, gitignored).

```
repo_root/
├── server/repl/                   # Scala/ML backend with Py4J gateway (Isabelle component; moved under server/ 2026-09-27)
│   ├── src/main/scala/repl/       # The gateway JVM, `package repl`, in folders by function (each path in etc/build.props):
│   │   ├── gateway/               #   entry point, settings, ReplBackend, results: repl_backend_gateway.scala (Py4J entry
│   │   │                          #   point, the tagged factory, one shared JVM), repl_backend.scala, repl_settings.scala,
│   │   │                          #   repl_output.scala, json_reports.scala
│   │   ├── prover/                #   Isabelle sessions, teardown: session_manager.scala (reads ISABELLE_PARALLEL_PROOFS),
│   │   │                          #   prover_sessions.scala, session_teardown.scala
│   │   ├── document/              #   Repl_Session, edits, theory status, document_utils, the Backend_* document surfaces:
│   │   │                          #   repl_session.scala (PIDE document edits, checkpoints, Bug 22), document_utils.scala
│   │   │                          #   (overlay_query, settled_node_snapshot, Bug 15), edit_utils.scala (spliff diff → PIDE
│   │   │                          #   edits, Bug 18), thy_{info,parsing,status}.scala, backend_{lifecycle,chunk_ops,file_ops}.scala
│   │   ├── queries/               #   Backend_Probes: backend_probes.scala (the overlay queries' surface), find_query.scala
│   │   ├── build/                 #   the tools ips_process_theories, ips_build_heap, ips_global_theories (the `isabelle ips_*`
│   │   │                          #   tools; ips_build_tools.scala registers them)
│   │   └── memory/                #   Heap_Watch: heap_watch.scala (Heap_Watch, Backend_Memory)
│   ├── src/ml/                    # the ML side, one file per function, in init.thy's order: IPS_Strict,
│   │                              #   IPS_Text, IPS_Sorry_Check, IPS_State_Queries, IPS_Sledgehammer,
│   │                              #   IPS_Fill_Probe, IPS_Prover_Pid, IPS_Strict_Queries (each query
│   │                              #   registered beside its code; queries run as PIDE overlays)
│   ├── thys/                      # init.thy (the template, the one list of ML files); generated
│   │                              #   wrappers and the default theory IsabelleREPL (untracked)
│   ├── Admin/                     # init (component registration, fast no-op when done), ensure_settings.sh (ML heap cap +
│   │                              #   GC logs), container_entrypoint.sh (init -> settings -> exec server)
│   ├── etc/build.props            # Isabelle component build (isabelle scala_build); build.gradle is IDE-only
│   └── README.md
├── server/                        # FastAPI server
│   └── app/                       # one package per function; a module imports only from its own layer and the
│       │                          #   layers below it (Import Linter, [tool.importlinter] in pyproject.toml)
│       ├── main.py                # FastAPI app, lifespan, middleware (request id), exception handlers, /admin page
│       ├── errors.py              # the caller contract: State/Retry words, error_kind words, every error class
│       │                          #   (custom exceptions & HTTP status mapping)
│       ├── static/admin.html      # the admin console
│       ├── api/v1/                # the HTTP layer: router.py (routes/*.py, one module per concern, in order),
│       │                          #   deps.py (+ the app's manager and heap pool), serializers.py, answers.py, outcomes.py,
│       │                          #   tags.py (the operations' tags and categories),
│       │                          #   schemas/ (one *_models.py per route module, field_validators.py, answer_fields.py)
│       ├── core/
│       │   ├── config.py          # the settings models (pydantic-settings), read once at the start
│       │   ├── logging.py         # Structured logging setup (contextvars)
│       │   ├── metrics.py         # Prometheus counters/gauges
│       │   ├── validate.py        # names and paths a request carries: safe names, import names, heap roots (422)
│       │   ├── budgets.py         # wall budgets: sledgehammer, the fill probe and check, import coverage, kept runs
│       │   ├── process_tree.py    # the process table through psutil (trees, markers, RSS, kills)
│       │   ├── procfs.py          # the Linux /proc records psutil lacks (stat in one read, SigPnd/ShdPnd,
│       │   │                      #   oom_score_adj, meminfo, own cgroup)
│       │   └── isabelle_env.py, uds.py  # the environment of every `isabelle` child; the Unix socket
│       ├── gateway/
│       │   ├── repl_backend_gateway.py  # spawns the gateway JVM, the Py4J bridge, the Protocols of the wire, JVM logs
│       │   ├── thy_init.py        # wrapper theories for import sets
│       │   ├── threaded_backend.py  # one worker thread per session for backend ops
│       │   ├── backend_waits.py   # Python waits from the JVM budgets; the state-unknown discard
│       │   └── backend_reaper.py  # tagged creations, the orphan backend reaper
│       ├── strict/                # the strict mode (frozen)
│       │   ├── input_guards.py    # strict-mode verdict filter (ML, ML antiquotations, axiomatization; not a security
│       │   │                      #   boundary; the ML-execution denylist)
│       │   ├── diagnostic_guard.py # /diagnostic command allowlist
│       │   ├── strict_steps.py    # the step door and the oracle walk
│       │   └── strict_check.py    # big-step's check theory
│       ├── smallstep/
│       │   ├── session.py         # Per-session state, small-step execution
│       │   ├── session_ops.py     # one operation per session (the lock), clean_start.py, kept_runs.py
│       │   ├── internal_models.py # Internal domain models
│       │   ├── theory_chunks.py   # Command preview helpers
│       │   ├── theory_parsing.py  # Isabelle's header read as a TheoryHeader, suggested_field by the session graph,
│       │   │                      #   build_theory_header (also POST /parse_theory_header)
│       │   ├── import_coverage.py, unicode_normaliser.py
│       │   └── success_checker.py # Result classification (error kinds, warnings)
│       ├── automation/
│       │   ├── sledgehammer_slots.py  # the fixed slot counter; no new solver at critical (sledgehammer + fill steps)
│       │   └── sledgehammer_results.py  # the outcome words and classify_sledgehammer
│       ├── sorry_check/
│       │   ├── fill_checks.py     # design A, per row: a found proof's step verdict (Isabelle's oracles of its own theorem)
│       │   └── fill_lemmas.py     # design A, per lemma: the verdicts from Isabelle's record after the final load
│       ├── heaps/heap_pool.py     # Verified per-project heaps (Isabelle's build -b, ips_build_heap; staleness by its -n;
│       │                          #   task-group tenancy); heap_errors.py
│       ├── bigstep/build_verify.py  # Big-step verification
│       ├── fill/
│       │   ├── fill_sorries.py    # fill_sorries job: per-session sledgehammer on every sorry, patch, ETA
│       │   ├── fill_model.py      # the step model: StepResult, the OUTCOME_* words, the step classifier
│       │   ├── fill_stages.py, fill_results.py, fill_splits.py  # the stages, the status body, the intro split
│       │   ├── fill_cuts.py       # the budget's cuts: past_deadline, cut_why, close_rows
│       │   ├── fill_final.py      # the final load: patched_text loaded once when a job ends; rows confirmed, lemmas read
│       │   ├── fill_rows.py       # the rows the final check covers; ended_record (the 404 record)
│       │   ├── fill_ends.py       # stopped_by and final_check.cause: the end words, defined once
│       │   ├── fill_memory.py     # a fill load's or step's memory error (the store line before a discard)
│       │   └── fill_patch.py      # patched_text's replacements and hosts
│       ├── memory/                # the memory design (B), restructure step 9 (docs/MEMORY.md):
│       │   ├── memory_monitor.py  # the cgroup/host reading and the admission rule (+ the gateway's process tree)
│       │   ├── memory_plan.py     # admission (fresh reading, one create at a time, the pool) and the one relief
│       │   ├── memory_policy.py   # the memory facts, build admission, the sweep's death scan, the start-up check
│       │   ├── memory_hooks.py    # run_with_memory_hooks / track_atps around backend calls
│       │   ├── memory_error.py    # a memory error: undo, 503 to that call only
│       │   ├── session_memory.py  # per-session pid, heap (Heap_Watch) and RSS
│       │   ├── oom_ranking.py, safety_net.py, atp_attribution.py, build_memory.py
│       └── sessions/              # the session pool, restructure step 10:
│           ├── session_manager.py # the pool and the composition root: sessions, leases, the ended
│           │                      #   records, the dead-prover discard (discard_dead), the listing; its
│           │                      #   components: reaper, atp, memory_policy, fill, gateway_life, sweep
│           ├── sweep.py           # Sweep: the periodic sweep (cleanup_once: reap, death scan, relief, reaper)
│           ├── gateway_life.py    # GatewayLife: the gateway JVM's start, replacement and liveness
│           ├── session_class.py   # MemoryAwareSession: the session, its prover memory and its fill queries
│           └── reap.py            # the reaper's re-check; the record of an end with no check
├── client/                        # Async Python client — own package (client/pyproject.toml), httpx only,
│   ├── async_client.py            #   never imports server code (tests/repo/test_dependency_rules.py);
│   │                              #   PoolAsyncClient = _base + sessions + execution + inspection + heaps mixins
│   ├── _base.py, sessions.py, execution.py, inspection.py, heaps.py, fill_limits.py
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
│                                  #   Dockerfile.export (turnkey image), monitoring/ configs, env_example.py
│                                  #   (writes .env.example from the settings models), isabelle_checksums.txt
│                                  #   (the Isabelle tarballs' published SHA-256), version.py, lock.py,
│                                  #   release_notes.py (the release: CLAUDE.md, "Releases"), website.py
│                                  #   (the website's generated pages and rendered docs)
├── docker-compose.yml             # root; build context . with dockerfile deploy/Dockerfile
├── examples/                      # demo.ipynb (API walkthrough incl. sledgehammer; HTTP client + both MCP servers),
│                                  #   features.ipynb (+ features_support.py), figs/, heap_demo_project/, demo .thy files
├── website/                       # the website's sources (Zensical; website/README.md): zensical.toml, the
│                                  #   hand-written pages, the pages deploy/website.py generates from the code;
│                                  #   built and published by .github/workflows/website.yml
├── docs/                          # MEMORY.md (the memory designs, one source), ARCHITECTURE.md (this page),
│                                  #   DEVELOPMENT.md, DESIGN_CHOICES.md, INSTALL_MANUAL.md, ISSUES.md (open items),
│                                  #   ISSUES_ARCHIVE.md (closed items, work log), MOVED_PATHS.md, FEATURE_INVENTORY.md,
│                                  #   devnote.md → experiments/
├── archive/                       # frozen material: rc0-image/ (how the RC0 image was built)
├── tests/                         # unit tests by component (<component>/, mcp/, client/), repo/ (the gates),
│                                  #   fakes/ (the shared fakes), live/, ml_harness/, fixtures/
├── pyproject.toml                 # package + ALL deps (extras mcp/dev), tool config; the version source
├── uv.lock, pylock.toml, pylock.dev.toml  # the lock (python -m deploy.lock; never edited by hand)
├── CHANGELOG.md                   # each release's changes (Keep a Changelog); its GitHub Release notes
├── CLAUDE.md, AGENTS.md           # the agents' instructions (AGENTS.md points to CLAUDE.md)
├── README.md                      # User documentation
└── claude-work/                   # per-task implementation artifacts (gitignored)
```
