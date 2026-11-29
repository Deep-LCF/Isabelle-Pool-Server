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

This is only for the demonstration/test artifacts — not every file touched during the task. Real source changes (e.g. `server/repl/src/ml/IPS_Sorry_Check.ML`, `examples/demo.ipynb`, files under `server/`, `client/`) stay in their normal locations.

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
  "version": "...",
  "status": "healthy",
  "gateway_alive": true,
  "active_sessions": 0,
  "busy_sessions": 0,
  "max_pool_size": 3,
  "max_concurrent_sledgehammer": 1,
  "memory_management_enabled": true,
  "ml_mode": "permissive",
  "memory_used_mb": 0, "memory_limit_mb": 0, "memory_pressure_pct": 0,
  "memory_state": "ok", "memory_source": "cgroup_v2", "external_pressure": false,
  "host_available_mb": 0, "host_others_used_mb": 0, "sessions_rss_mb": 0,
  "timestamp": "..."
}
```
(`version` is the release, `pyproject.toml`'s `version`; `max_pool_size` echoes `ISABELLE_POOL_SIZE`;
`.env.example` sets 3, the code default is 24.)

## Architecture & Key Components

### Backend Layer: server/repl/ (Scala/ML)

The REPL backend bridges Python ↔ Scala ↔ Isabelle/ML. It uses **Py4J** for Java/Python interop and exposes Isabelle's interactive proof state through a custom Scala gateway.

**Key files:**
- server/repl/src/main/scala/repl/gateway/repl_backend_gateway.scala - Entry point for Py4J gateway; exposes the ReplBackendGateway object: the tagged backend factory (`get_repl_backend_tagged`; the tag is registered before the prover starts), `close_backend` and the orphan reaper
- server/repl/src/main/scala/repl/gateway/repl_backend.scala - Core backend class managing Isabelle sessions, state, and proof operations
- server/repl/src/main/scala/repl/prover/prover_sessions.scala - One headless session's start and stop through Isabelle's own `Server_Commands.Session_Start.command` / `Session_Stop.command`, called directly with the gateway's log (no `isabelle server`, no socket, no `servers.db` row); `Session_Manager` keeps each `Headless.Session` in its own map and its shutdown makes the last `stop()` on it
- server/repl/src/main/scala/repl/queries/backend_probes.scala - Read-only state queries (subgoals, in-proof, facts, sledgehammer, proof state) run as PIDE OVERLAY queries on the document's last command via Document_Utils.overlay_query — no document edits, no ML→Scala channels (since 2026-09-30). The proof state and the local facts are Isabelle's own query operations (`print_state`, `print_operation` "theorems": one block as Isabelle sends it), and `/diagnostic`'s `find_theorems` / `find_consts` run as Isabelle's query operations of the same names (`queries/find_query.scala` maps the command and its `(limit with_dups)` options to their arguments), so a fill job does not refuse them; probe_transient (POST /diagnostic's `thm`, `term`, `print_*`, …) is the one insertion-based probe left
- server/repl/src/main/scala/repl/document/thy_parsing.scala - Theory headers read by Isabelle's `Thy_Header` (`header_json`: one stateless gateway call, no session; name, imports, keywords, abbrevs, the sessions the imports name with the sessions each requires in Isabelle's session graph, or Isabelle's error); it serves `POST /api/v1/parse_theory_header` and the full-file document load's theory name
- server/repl/src/ml/ - the ML side, one file per function of the system (restructure step 13, owner 1a = M1), each query's Query_Operation registration beside the code it calls, at the top level after the file's structure. `server/repl/thys/init.thy` is the one list of them, loaded in its order: `IPS_Strict.ML`, `IPS_Text.ML` (plain text, Sledgehammer's outcome lines), `IPS_Sorry_Check.ML` (fill_check, fact_records), `IPS_State_Queries.ML` (isabelle_pool_server_goals / in_proof / global_facts; the state and local facts are Isabelle's own `print_state` / `print_operation`), `IPS_Sledgehammer.ML` (sledgehammer / sledgehammer_fill (isar flag)), `IPS_Fill_Probe.ML` (fill_probe: try0, goal shape and `intro` leaf count, nitpick), `IPS_Prover_Pid.ML` (the pid's protocol command), `IPS_Strict_Queries.ML` (strict_before / strict_after) (NOTE: path is src/ml/, not src/main/ml/). Every theory a session starts on is made from `init.thy` by `server/app/gateway/thy_init.py` (owner 1b = (c)): a generated `wrap_<hash>.thy` for its imports, or for a session with none the default theory `IsabelleREPL` (`DEFAULT_THEORY`, imports `HOL.Main`), both untracked; a wrapper is written only when its text differs (a temporary file and `os.replace`). The sorry-check harness builds its base theory the same way (`tests/ml_harness/ml_template.py`)
- server/repl/src/ml/IPS_Strict.ML - the strict mode's checks, one source for big-step's check theory (strict/strict_check.py) and small-step (every session's theory loads it first; the `strict_before` / `strict_after` queries of IPS_Strict_Queries.ML; strict/strict_steps.py): Isabelle's lexer finds the cheat words and unnamed goals, and the oracle walk finds facts resting on `sorry` (skip_proof) or another oracle
- server/repl/src/ml/IPS_Sorry_Check.ML holds the sorry check, design A (the replacement round; owner, 2026-11-24): the query `isabelle_pool_server_fill_check` replays a found proof at its host on a goal of its own (Isabelle's `subgoal` without its focus: `Proof.internal_goal` of the host's subgoals, its context and chained facts, unforked) and reads `Thm_Deps.all_oracles` of the theorem it closes (Q1; the Scala answer is `{checked, skip_proof, oracles, rests_on, error}`); the interactive Sledgehammer filter reads the same on its subgoal; `fact_records` lists Isabelle's record of every fact the theory stores, with the report index of the command that bound it (Q3, the fill job's lemma verdicts). No hypothesis, enclosing goal or parallel node is read: the old detection (the climb, case premises, obtain levels, the parallel recogniser, `may_rest_on`, `prior`) was removed (then REPL.ML, 1477 → 821 lines). The record's pin covers every ML file `init.thy` loads. The harness `tests/ml_harness/` records every case in three modes (plain; the document in parallel; the document in parallel with the check in an interactive worker), all equal, in `tests/fixtures/sorry_check_record.txt`. The known limits are Isabelle's own blind spots, listed once in `client/fill_limits.py`.
- server/repl/src/main/scala/repl/document/thy_*.scala - Theory parsing, status tracking, and checkpoint utilities
- server/app/gateway/repl_backend_gateway.py - Python wrapper (ReplBackendGatewayProcess) that spawns the Scala gateway as a subprocess and manages the Py4J bridge; the bridge is authenticated by a per-start token that reaches the JVM with IPS's `ISABELLE_*` settings as one JSON line on its stdin (never argv, logs or any environment; Scala `Repl_Settings`). Every `isabelle` process the server starts (gateway, big-step, heap pool) gets only `HOME`, `PATH`, `USER`/`LOGNAME` from the server's environment (`server/app/core/isabelle_env.py`, REPL-34), so a theory cannot read a server variable through `$VAR`
- server/repl/etc/build.props - Isabelle component build description: `isabelle scala_build` compiles the backend into server/repl/lib/repl.jar (run automatically by `isabelle scala` at gateway start; the Dockerfile and native_setup.sh run it eagerly) and registers the component's Isabelle tools, each a fixed-argument call of an Isabelle function with the user's preferences file off (`Options.init(prefs = "")`; round 7b, sheet 3.1 (b)): `isabelle ips_process_theories`, Isabelle's `process_theories`, big-step's build (`Heap.PROCESS_THEORIES_TOOL`); `isabelle ips_build_heap`, Isabelle's `Build.build` of one session with its heap stored, the heap pool's build (`Heap.BUILD_TOOL`), and with `-n` (no build) the heap's staleness check at every session start on a project heap (round 7c, sheet 2.5: exit 0 current, else 422 `heap_not_ready` stale with Isabelle's reason; no answer 502 `heap_check_failed`; one check at a time, `Heap.CHECK_TIMEOUT_S`); and `isabelle ips_global_theories`, Isabelle's table of global theory names (`Main`, `Pure`, …), which big-step refuses as `theory_name` (`Heap.GLOBAL_THEORIES_TOOL`; IR-20). server/repl/build.gradle is IDE-only.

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
- server/app/api/v1/routes/*.py - HTTP endpoints, one module per concern (health, sessions, execution, inspection, positional, automation, checkpoints, heaps, memory, fill — `POST/GET/DELETE /api/v1/sessions/{id}/fill_sorries`, the server-side sledgehammer job on every `sorry` of a submitted proof); server/app/api/v1/router.py aggregates them; api/v1/deps.py holds the `LeasedSession` dependency (lease check + session resolution + log context), the admin-token / path-segment guards and the app's session manager and heap pool (`get_session_manager`, `get_heap_pool`); api/v1/serializers.py holds response-shaping helpers. No line cap; files are organised by function (see Code organisation below).
- server/app/api/v1/schemas/*_models.py - Pydantic models for requests/responses, one module per route module (health, session, execution, inspection, positional, checkpoint, automation, fill, heap, symbol; `field_validators.py` the request fields' shared validators, `answer_fields.py` the shared field descriptions and `FailureAnswer`, the failure body a route's `responses=` names). Every route of the API router but `GET /api/v1/memory` declares a `response_model`; one whose answers `json.dumps` writes names `answers.JSON_DUMPS` as its `response_class`, so the model does not change a byte of them
- server/app/sessions/session_manager.py - Session pool lifecycle and lease management (the sessions in an OrderedDict); which idle sessions a create or the relief closes is the relief's choice (`memory/memory_plan.py`, largest RSS first, one at a time; docs/MEMORY.md)
- server/app/smallstep/session.py - Per-session state, small-step command execution, checkpoints, rollback; a whole-document load resets the backend first only when it is not pristine (`_load_resets`: a call that may change the document reached it since its prover started, the session's creation or the last reset; `backend_used`, set in `gateway/backend_waits.call_backend` by every call but a read, `reads=True`: the snapshot reads, the overlay queries, the header read), when a new lease's clean start is owed, or with the Scala session cache on
- server/app/bigstep/build_verify.py - Big-step verification via Isabelle's `process_theories` (the component's `ips_process_theories`)
- server/app/gateway/threaded_backend.py - Thread pool wrapper for concurrent backend operations
- server/app/core/config.py - The settings: one pydantic-settings model per group (`Server`, `Heap`, `Repl`, `Memory`, `Timeouts`, `Logging`; `Gateway`, the settings only the Scala gateway reads; `Isabelle`, `ISABELLE_HOME`), each field naming its variable and describing itself, read once at the server's start (no other module reads a setting from the environment). `deploy/env_example.py` writes `.env.example` from the field descriptions (`python -m deploy.env_example`; `tests/repo/test_env_example.py` fails when the committed file differs). The MCP servers' settings are typed the same way, each in its own `config.py`

### Client Layer: client/ (Async Python)

Async HTTP client for end-users. Provides high-level workflows for session creation, command execution, and theory verification.

**Key file:**
- client/async_client.py - PoolAsyncClient class with methods:
  - Session lifecycle: create_session(), acquire_session(), release_session(), close_session()
  - Small-step: execute_command(), enter_theory(), get_proof_state()
  - Automation: sledgehammer() - runs Isabelle's sledgehammer on the current proof goal; returns success/suggestions/raw_output/execution_time plus outcome (`proved` | `none` | `timeout` | `error`) and method — `success` is true only when a proof was found ("No proof found" used to count as success; changed 2026-10-18)
  - Fill job: fill_sorries() starts the server-side job on every `sorry` of a text (202; per-sorry results, ETA, `patched_text`), fill_status() polls it, fill_cancel() stops it. Staged since 2026-11-10 (fill/fill_stages.py): try0 -> nitpick on failure (outcome `false`) -> sledgehammer -> isar retry -> intro-split with a second pass on the leaves; `parallel` siblings; options `try0_s`/`nitpick_s`/`isar`/`split`/`parallel`; rows carry `stage`, `goal`, `shape`, `split`, `nitpick`, and a split row its `leaves` (each leaf's outcome, method, reason, nitpick); `pass` says which pass runs, `current` stays an index into the targets; a cancel keeps the proof of the step it waited for, and every untried row says why (results round B5). `max_total_s` covers the parallel helpers (none is acquired after it, each load gets the time left), the probe and the split-pass reload check it again once they hold the session, and work it cuts never reads as tried and failed: an untried leaf, a split with untried leaves and a skipped isar retry say `max_total_s` in their reason and carry `cut_by: max_total_s`, which the LSP advice reads (never the reason's words) and answers with "call again" (round 2 C1–C3). A split row is closed whenever its pass ends or is cut (`fill/fill_splits.py`, `close_split`): no leaf tried, back to the hammer's verdict; some, kept with its proved leaves or reverted; a cancel or an error closes it too, a leaf's late result closes it again, and `patched_text` never keeps a skeleton Isabelle did not check (round 2 C4). `pass` says 2 from the split pass's reload on: the LSP MCP then refuses file reads, since the session holds the job's text (round 2 D1). **The sorry check is design A** (the replacement round; owner, 2026-11-24: "Adapte A"; `claude-work/2026-11-24-plan-sorry-check-rethink/PROPOSAL.md`): IPS reads Isabelle's own two records and rebuilds no third. **Per row** (and per interactive suggestion): a found proof is `proved` when Isabelle accepts it at its place and its own closed theorem holds no `skip_proof` oracle (IPS_Sorry_Check.ML replays it on a goal of its own, Isabelle's `subgoal` without its focus, unforked, and reads `Thm_Deps.all_oracles`; no hypothesis is read); else `rests_on_sorry` with `rests_on` the sorried theorems the walk names, or `error` "could not be read: …" when a fact it uses has a failed proof. Another oracle than `skip_proof` (`eval`, `normalization`; permissive mode) is accepted, as Isabelle accepts it: the row is `proved` and names it in `oracles` (owner D3, seventh round). Sledgehammer's `using <facts> prefer i apply <method>` line runs its leading `using` and `prefer` at the host (ROW8-1). A proof that uses another target of the same job reads `rests_on_sorry` (that target still has `sorry` in the job's document; the split pass checks its leaves against the submitted text with only the split skeletons in, owner D2, seventh round, and the LSP advises "this job proved X; call again" when the final load proved it); no row waits on another ("a lemma should never be proven by some lemma that contains sorry", owner 2026-11-21, held per row for a sorried theorem used and per lemma by Isabelle's record). **Per lemma**, after the final load of `patched_text`: `lemmas: [{name, line, verdict, cause, rests_on, sorry_lines, oracles, error}]`, one per goal statement (Isabelle's goal-statement kind, `thy_goal_stmt`), from Isabelle's record of every stored fact (`fact_records`, each fact placed only by the report index of the command that bound it; `sorry_check/fill_lemmas.py`), the names each statement binds as Isabelle's statement grammar reads them (IPS_Sorry_Check `goal_names`), and the skip-proof commands left in each lemma's text (`sorry` and `\<proof>`; an Isabelle build rejects them; owner decision 3, LEMMA8-2): `proved` (another oracle named in `oracles`, owner D3), `rests_on_sorry`, or `cannot_be_read` with its `cause` (owner D4, seventh round): `failed_proof` (a failed proof or command in it, Isabelle's error; `oops`), `unnamed` (an unnamed statement stores no fact), `read_failed` (IPS could not read the record); the LSP words each cause; `lemmas: null` when no final load ran or a proof landed after it (then `late_proof`, unless the check already had a cause, which a late proof never replaces; the document flag reads false), `final_check.cause` says why. A `sorry` that an `obtain`, `consider`, case premise or `subgoal` premise carries shows at the lemma, not the row: Isabelle records it there. **The final load** (`fill/fill_final.py`) runs when the job ends by itself, by a DELETE, or with only a helper lost, once, and confirms the rows: `confirmed: true`; a row it rejects is dropped from `patched_text` (`confirmed: false`, Isabelle's error in its reason) and the text loaded again; `confirmed: null` when no final load ran; it never re-reads a row. The job's sledgehammer gets `del:` for every fact resting on sorry. Known limits (Isabelle's own blind spots): the one list `client/fill_limits.py` (`FILL_CHECK_LIMITS`), from which the LSP's tool description is generated. Every fill load and step reads its memory error the same way: the split reload as the final load (`load_undone` with its `since`; the pass ends with the reason, and `split_end` gives it as fields); a prover found dead in a step, the probe, the split reload, the final load or the fill POST is judged by the memory hooks, as every route's is (`docs/MEMORY.md` §8); a living prover's memory error is that step's or load's own, nothing else stops (the memory round, sub-decision ①). No final load starts once the job's prover died of memory, or past `max_total_s` (`why_not`, read under the session's lock before each load); a final load that runs out of memory reads Poly/ML's own line; the ETA counts the check (A4). Rows carry `confirmed`, the body `final_check: {status, loads, reason, cause, document_holds_patched_text, note}`, `lemmas`, `stopped_by`, `memory_scope` (a job a memory error stopped: `prover_cap`, `container`, or `gateway` after its gateway's memory end) and `split_end` (null, or why the split pass ended early: `cause`, `reason`, a timed-out reload's `memory_state`, `heap_mb`, `probe_age_s`, `memory_record`). Two fields say why a job ended, as words defined once (`fill/fill_ends.py`; owner Q4, fourth fix round C1): `stopped_by`, on the body and the 404 `fill_job` of a discard, a gateway restart or the reap (for the lease that held it; the reaper re-judges a session under the pool's lock before it cancels the job and again in its close, and skips a session another lease took meanwhile or its judged lease used since the judgment, where every call under the lease is a use (`deps.leased_session` moves the activity time; owner D5, seventh round): `sessions/reap.py`, fifth fix round C1, FILLEND6-2, FILLEND6-5), null when the job ended by itself, else `memory_error`, `cancel`, `release`, `close`, `reap` or `session_lost`; `final_check.cause`, null when the check confirmed or was not needed, else `max_total_s`, `memory_error`, `release`, `close`, `reap`, `session_lost`, `job_error`, `load_failed` or `second_check`. A caller reads these, never the `error` or `reason` texts. A job being stopped says `stopping: true` with ETA 0, and a second cancel, a release or a close waits for the same end (owner Q7, C2). The LSP MCP reads `stopping` (the job is ending: poll, do not resubmit) and reads only fields, never a phrase of `reason` or `error`: `stopped_by`, `final_check.cause`, per row and leaf `outcome`, `rests_on`, `tried`, `cut_by` (an end word of `fill_ends`) and `confirmed`, and the lemma verdicts: after `memory_error` in any of them no new job is advised (whether one helps is unknown), also on a DELETE's 404 record, `max_total_s` names the budget; its fill advice lives in `mcp_servers/lsp/fill_advice.py`.
  - Big-step: verify_bigstep_text(), verify_bigstep_file()
  - Checkpointing: checkpoint_session(), rollback_to_checkpoint()

### Evaluation & Benchmarking: a repository of its own

The benchmark scripts and their consolidated results, the cross-MCP comparison harness, the
memory-scaling (`memscale`) and training-metrics (`trainmetrics`) experiments moved to a repository
of their own on 2026-11-27 (round E): [Isabelle-Pool-Server-Evaluation-Tools](https://github.com/FullBackward/Isabelle-Pool-Server-Evaluation-Tools), with
`evaluation/`'s history and the tests of that code, cloned beside this checkout. Its
`README.md` holds the scripts and the evaluation workflow, its `ISSUES.md` the open EVAL rows. It
imports IPS's client only, installed from an IPS checkout (a path, or a git URL at a commit), and one
setting names that checkout (`IPS_CHECKOUT`, default `../Isabelle-Pool-Server`) where it starts
IPS's server or MCP servers or reads its files. Nothing here imports it (`tests/repo/test_dependency_rules.py`).
Its published results are in [Isabelle-Pool-Server-results](https://github.com/FullBackward/Isabelle-Pool-Server-results).
A checkout from before the move may still hold untracked data in `evaluation/` (ignored, `.gitignore`).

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

# Install dependencies: the lock (exact versions with their hashes, Linux x86_64/arm64; what CI runs),
# then the server and the client without dependencies
pip install pip==26.3
pip install -r pylock.dev.toml
pip install --no-deps -e . -e ./client
# or, on any platform, the ranges of pyproject.toml, the single list (extras: mcp, dev)
pip install -e ".[mcp,dev]" -e ./client

# Set PYTHONPATH for imports
export PYTHONPATH="$PWD:${PYTHONPATH:-}"
```

**Requirements:**
- Python 3.11+ (`requires-python >=3.11`; Docker uses 3.12; Python 3.10 is past its end of life and the code relies on 3.11's `TimeoutError`)
- No JDK: Isabelle bundles its own (a foreign `JAVA_HOME` breaks it)
- Isabelle2026 (the version the Dockerfile builds; 2025-2 and earlier do not build this backend) installed and on PATH as `isabelle`
- Scala 3 (compiled by Isabelle's bundled toolchain)

### Building & Testing

**Scala/REPL build:**
```bash
isabelle scala_build        # after changes under server/repl/src/, then restart the server
```

**Python linting & formatting (dev dependencies):** ruff formats and lints the Python files
(`[tool.ruff]` in `pyproject.toml`: 100 columns; what the lint checks is its `select`); it replaces
black and isort.
```bash
ruff format                       # Format (line-length=100); `ruff format --check` only reports
ruff check                        # Lint (the import order, the line length, ...); --fix sorts imports
pylint server client mcp_servers  # Lint (ignores venv, import-error, line-too-long)
mypy                              # Type check ([tool.mypy]: server, client, mcp_servers; strict)
mypy | mypy-baseline filter       # The type check against its baseline (what CI runs)
mypy | mypy-baseline sync         # After a fix: drop the fixed errors from the baseline
```
The type check is a ratchet: `mypy-baseline.txt` lists the errors mypy finds today, each as its
file, message and error code (no line number), and may only shrink. `mypy-baseline filter` fails on
an error the baseline does not list, and on a listed error mypy no longer finds, until `sync` drops
it. A new error is fixed, not added to the baseline.
`git blame` on GitHub skips the reformatting commits listed in `.git-blame-ignore-revs`; locally,
once per clone: `git config blame.ignoreRevsFile .git-blame-ignore-revs`.

**CI and pre-commit:** `.github/workflows/ci.yml` runs on every push and pull request, on
`ubuntu-latest` with Python 3.11 and 3.12: the install from the lock (`pip install -r pylock.dev.toml`,
then `pip install --no-deps -e . -e ./client`), the unit suite (`python -m pytest -q -p no:cacheprovider --ignore=tests/live`), `lint-imports`,
`ruff format --check`, `ruff check` and the type check (`mypy | mypy-baseline filter`). No Isabelle,
no Docker, no secrets: the unit suite fakes the backend, and the `/proc` tests run natively on the
Linux runner; the live layer stays local. `.pre-commit-config.yaml` holds the fast checks:
`lint-imports`, the type check (as CI runs it, a few seconds), the repository gates (`tests/repo/`, a
few seconds), ruff's `ruff-check` and `ruff-format` (the dev pin's version) and the YAML, TOML,
merge-conflict, large-file, trailing-whitespace and end-of-file checks of `pre-commit-hooks`.
`ruff-format`, `trailing-whitespace` and `end-of-file-fixer` rewrite a file they find wrong: commit
again after they did. Its local hooks run in the environment pre-commit is started from (the dev
install; on the host, `IsabelleGym`):
```bash
pre-commit install            # once per clone: the checks run on every git commit
pre-commit run --all-files    # the whole tree
```

**The lock:** `uv.lock` is one resolution of every dependency of `pyproject.toml` (the runtime, the
`mcp` and `dev` extras), with each wheel's hash, for Linux x86_64 and aarch64 on every supported
Python (`[tool.uv]`); its two PEP 751 exports are what plain pip installs: `pylock.toml` (the runtime
and `mcp`: the image) and `pylock.dev.toml` (and `dev`: CI and development). After a change of a
dependency in `pyproject.toml`, in the dev install (uv is a pinned dev tool; nothing installs with it):
```bash
python -m deploy.lock             # uv.lock again (pins that still satisfy are kept), then the exports
python -m deploy.lock --upgrade   # the same, every package at its newest allowed version
python -m deploy.lock --check     # what tests/repo/test_lock.py runs: uv's own check, offline
```

**Releases** (`CHANGELOG.md`, Keep a Changelog 1.1.0, Semantic Versioning): the version has one source,
`pyproject.toml`'s `[project] version`. The server reads it at its start (`GET /`, the OpenAPI
document); `python -m deploy.version` copies it into `client/pyproject.toml`; `tests/repo/` fails when
the copy, or `CHANGELOG.md`'s latest release, is another version. The owner's steps for a release:
1. `CHANGELOG.md`: move the entries of `[Unreleased]` into a new `## [X.Y.Z] - YYYY-MM-DD` section,
   with the tag day's date, and add its compare link (`[X.Y.Z]: …/compare/vPREV...vX.Y.Z`; the
   `[unreleased]` link compares `vX.Y.Z...HEAD`);
2. set `version = "X.Y.Z"` in `pyproject.toml` and run `python -m deploy.version`;
3. commit (CI green), then `git tag vX.Y.Z` and `git push origin vX.Y.Z` (and the branch);
4. `.github/workflows/release.yml` makes the GitHub Release, its notes the section: it fails, and
   makes none, when the tag is not `v` + the version, the date is still `YYYY-MM-DD` or the file
   breaks its form (`python -m deploy.release_notes vX.Y.Z` shows the same locally).

**Tests** (`tests/`, about 2800 unit tests, no Isabelle needed — they stub the backend/HTTP layer).
They are organised by component (round 8, 2026-11-28): `tests/<component>/` holds the tests of
`server/app/<component>/` (`api`, `automation`, `bigstep`, `core`, `fill`, `gateway`, `heaps`,
`memory`, `sessions`, `smallstep`, `sorry_check`, `strict`), `tests/mcp/{common,lsp,stepwise}/` and
`tests/client/` those of the MCP servers and the client, and `tests/repo/` the repository's own
gates (dependency rules, import layers, finding IDs, the caller contract, the docs and source
gates). Each file is named by the rule it tests; a test's docstring may name the finding it pins.
`tests/fakes/` holds the shared fakes (the hosts the components read, each checked against its
Protocol by `tests/repo/test_host_protocols.py`; a session's prover memory; the prover world; the
header read; the process table). Shared fixtures are in `tests/conftest.py`. `tests/live/`,
`tests/ml_harness/` and `tests/fixtures/` are as before. `docs/MOVED_PATHS.md` maps the old test
files to the new. Run from the repo root, on the host with `conda run -n IsabelleGym pytest` or inside the
container with `docker exec isabelle-pool-server python -m pytest` — the image ships the runtime
and `mcp` dependencies only, so run `docker exec isabelle-pool-server pip install pytest` once per
container first:
```bash
pytest                       # whole suite
pytest tests/fill -q         # one component
pytest tests/mcp/lsp/test_lsp_pool.py -q
```
The tests that read `/proc` (a prover's start time and dying records, `server/app/core/procfs.py`) run
only on Linux and are skipped on a Mac (the process-tree tests, through psutil, run on both), so **every round's gates include one run of the unit suite in the container**
beside the host run (owner, 2026-11-27; about 3 minutes; the container runs it as root):
`docker exec isabelle-pool-server bash -lc 'cd /app && PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider --ignore=tests/live'`.
One of them is a repository gate, not a feature test: `tests/repo/test_dependency_rules.py`
(package import direction). The 600-line cap (`tests/test_source_limits.py`) was removed on
2026-11-25 (owner; see Code organisation). The opt-in live layer `tests/live/` runs against the
container's server (`docker exec isabelle-pool-server bash -lc 'cd /app && ISABELLE_LIVE_TESTS=1 python -m pytest tests/live -q'`);
normal runs skip it. It is light by default (owner, 2026-11-19): the main server alone, no second
server, own gateway or `isabelle build`. The permissive pass, about 10 minutes, is the gate; the strict pass
(the main server restarted with `ISABELLE_ALLOW_ML_COMMANDS=false`, about 10 minutes) runs on the owner's
request, since the step-by-step strict mode is frozen (owner, 2026-11-19). Each test runs in the mode it
targets (strict tests use the main server when it is strict; mode-neutral ones run in the permissive pass). Tests that need a second server,
an own gateway or a build are `heavy`, skipped unless `ISABELLE_LIVE_HEAVY=1`: an experiment, run only on
the owner's request, never on the owner's Mac. Run it on an idle local container only. Seeds for pending fixes
are `xfail(strict=True)` until their fix lands. A test fails when a session it used could not be closed (`LiveSession` asserts its close, waiting out a 409) or when it leaves a prover running (the poly guard kills it and fails the test; TEST-3). Two live modules are corpora: `test_verdict_corpora_live.py` (strict small-step and strict big-step must give every body of `tests/live/verdict_corpus.py` its label — honest, failing, cheats — and agree on agent-written runs, read from the folder `ISABELLE_LIVE_AGENT_RUNS` names (the evaluation repository's `evaluation/MCP-comparison/runs`; none without it); add a cheat there when a review finds one) and `test_features_notebook.py` (runs `examples/features.ipynb` headless against the main server; needs `pip install nbclient ipykernel` in the container, as for pytest). The fill job's deadline tests run on `tests/fill/test_fill_isolation.FakeClock` (`time.time` moves only when a fake advances it; round 2 fixes E3), so CPU load cannot change their verdict. One-off smoke scripts still live under
`claude-work/<task>/` and are not collected.

### Code organisation (owner, 2026-11-25)

Owner: "the 600 line cap is gone, but huge file is still bad practice." These rules hold for every
change, by any agent:
- **No line cap.** The 600-line gate is removed: it split files by size, not by function, and left
  mixin chains (`SessionManager` of six classes) and re-export shims.
- **A huge file is still bad practice.** Keep each file to one function of the system (one
  component, one concern). When a file grows large, split it by function inside its component,
  never by size into a sibling module, a mixin or a re-export "for the old home".
- **Organise by function.** One Python package, or one Scala folder (each path listed in
  `server/repl/etc/build.props`), per component: gateway, sessions, smallstep, strict,
  sorry_check, automation, fill, bigstep, heaps, memory, with `core/` for shared utilities and
  `api/v1/` as the HTTP layer. A new file goes into its component's package. (The restructure
  runs in phases after the merge of `impl-scala-backend-fixes`; owner, 2026-11-25. Phase 1 part 1
  moved every component but sessions and memory; memory moved in step 9 and the session pool in
  step 10 (`sessions/`; `services/` is gone); `docs/MOVED_PATHS.md` maps the old paths to the new.)
- **Composition, not mixins**, when one object needs several components; give them typed
  interfaces, and let test fakes implement them in full instead of product code guarding with
  `getattr` defaults.
- **No shims.** A move rewrites every importer, tests included: a re-export keeps an import
  working but silently stops a test's `monkeypatch` of the old module from reaching the code.
- **History stays out of the code.** A comment says what the code does and, briefly, why. Finding
  IDs, review rounds and owner decisions go to `docs/ISSUES.md` and `docs/DESIGN_CHOICES.md`.
- **Reuse before rebuild** (owner, 2026-11-24): "when something is out there with example and
  other people using, but concrete standarised mantained works, it is better to reuse their work
  insead of rebuilding things." Prefer a maintained library or Isabelle's own tool, as
  distributed, to new IPS code.
- **Do not rebuild Isabelle** (owner, 2026-11-27, the core rule): "It is the design of IPS's core
  that we do not rebuild what is already provided by Isabelle." Where Isabelle provides the
  mechanism (its session start, query operations, header reader, build), IPS uses it, as
  distributed and never patched; a caller-visible change is a cost to state, not a reason to keep
  IPS's copy.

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

Every setting is declared once, in a settings model (`server/app/core/config.py`, and each MCP
server's `config.py`), with its type, default and description; `.env.example` lists every one,
generated from the models (`python -m deploy.env_example`). The rules of the values, checked at
the start: a boolean is pydantic's (`1`, `true`, `yes`, `on`, `t`, `y` or `0`, `false`, `no`,
`off`, `f`, `n`, any case; anything else, the empty value included, is refused); a number is
pydantic's (`30.0` is a whole number, a blank-padded value is not); a setting the Scala gateway
also reads takes the gateway's spelling (digits for a whole number); a path setting is not
empty; a heap root is absolute. A value a setting does not accept stops the server's start with
one error that names every such setting, its value and what it accepts (`SettingsError`); an MCP
server's start stops with pydantic's error, which names the variable and its value. Known limit:
a name no model declares is not read, so a misspelt setting name is ignored. The old heap-pool
names (`ISABELLE_HEAP_BUILD_TIMEOUT_S`, `_GC_IMAGES`, `_ALLOWED_ROOTS`) are no longer read: use
`ISABELLE_HEAP_POOL_*`. A selection, set before starting the server:

```bash
# Pool and concurrency
ISABELLE_POOL_SIZE=24              # Max concurrent sessions (default 24)
ISABELLE_INITIAL_SESSIONS=8        # Pre-warm sessions on startup (default 3)
ISABELLE_IDLE_TIMEOUT=1800         # Session idle timeout in seconds (default 1800)
ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER=4  # Sledgehammer slots, a fixed count whatever the tier (default ~cores/8); prevents
                                   # gateway OOM. The count is fixed (automation/sledgehammer_slots.py); no new
                                   # solver starts while a fresh reading says critical: fill-job steps park
                                   # until it drops, interactive /sledgehammer calls are refused (503) on
                                   # arrival, wherever they would wait.

# fill_sorries job (POST /api/v1/sessions/{id}/fill_sorries; fill/fill_sorries.py)
ISABELLE_FILL_TIMEOUT_S=30         # Default per-sorry sledgehammer budget (s); request fields try0_s (5) / nitpick_s (10) /
                                   # isar (true) / split (true) / parallel (1) select the stages (fill/fill_stages.py)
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

# Per-session parallel proof checking (server/repl/src/main/scala/repl/prover/session_manager.scala; Scala reads its settings from
# the gateway's stdin message, `Repl_Settings`, which carries every ISABELLE_* variable of the server's environment)
ISABELLE_PARALLEL_PROOFS=2         # Isabelle parallel_proofs per session (default 2): 0=sequential,
                                   # 1=fork top-level proofs, 2=also fork nested have/show bodies.
                                   # VERIFIED effective: ~8x on independent structured proofs.
ISABELLE_SESSION_THREADS=4         # Isabelle `threads` per session (default 4). Effective: Isabelle2026
                                   # routes it to the ML scheduler. Measured 2026-11-15 (one HOL
                                   # session each): threads=2 -> 4 workers, 9 ML threads; threads=8
                                   # -> 16 workers, 21 ML threads (the earlier "no-op" note was wrong).

# Prover wait budgets (Scala side; every wait on the prover is wall-bounded — ISSUES.md Bug 15)
ISABELLE_REPL_SETTLE_TIMEOUT=60    # Settle budget (s) for waits with no request timeout (rollback)
ISABELLE_REPL_SUBGOALS_TIMEOUT=20  # Overlay query budgets (s): subgoals/in_proof/state; also the
                                   # post-report probe budget Python passes to the report calls
                                   # (verify_chunk, step/sync report: probe_budget_ms; REPL-11)
ISABELLE_REPL_LOCAL_FACTS_TIMEOUT=20        #   LOCAL_FACTS, GLOBAL_FACTS_TIMEOUT_MINUTES (5)
ISABELLE_REPL_MEM_TIMEOUT=5        # Per-session memory probe budget (pid + Poly/ML heap stats)
ISABELLE_TIMEOUT_BACKEND_GRACE=10  # Python waits: one rule, each call's JVM budget + this grace
                                   # (server/app/gateway/backend_waits.py: a report call waits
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
# nothing idle remains. See server/app/memory/ and docs/MEMORY.md.
ISABELLE_MEMORY_PRESSURE_THRESHOLD=85.0 # Block new sessions above this used% (default 85.0)
ISABELLE_MEMORY_MIN_AVAILABLE_MB=512    # Also block if available memory below this (default 512)
ISABELLE_MEMORY_WARNING_THRESHOLD=70.0  # X-Memory-State header: warning from this used%; critical = the rule refuses
                                        # with nothing added (a create, which adds its size, can be refused below it)
ISABELLE_MEMORY_FACTS_LIST_CAP=50       # Max evictable/leased rows in memory 503 bodies and GET /api/v1/memory
ISABELLE_GATEWAY_UNCOMMIT_DELAY_S=30    # the gateway JVM's ZGC uncommit delay (its own launch option; IPS requests no GC)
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
  ML process + children, read by the pid asked once at the prover's start; `heap_mb` = Poly/ML `size_heap` from Isabelle's statistics stream, from the session's start), plus `background_since` (a kept document run, SRV-23); also `admission` (`sessions.<field>.{admit, reason}` and `build.{admit, reason}`: whether a new session or a build would be admitted on this reading, `reason` `pool_full`, `host_floor` or `memory`; facts only, a create decides on its own fresh reading and runs the relief first) and `safety_net` (the recent relief closes, out-of-store lines and `oom_score_adj` changes, and its `oom_score_adj` table). Never lease ids, never advice: the MCP
  words the advice. Every response also carries the `X-Memory-State` header (cached tier, no I/O),
  every 503 body carries `error` (`memory_pressure` with the same facts, `pool_full`,
  `gateway_unavailable`; the first two say `retry: unknown` with no wait, `gateway_unavailable` carries `Retry-After`), and step/chunk/document results carry `error_kind`
  (`prover_died` | `probe_failed` (a post-report probe failed: verify_chunk rolled the chunk back, a document report has `proof_open: null`) | `session_poisoned` (the rollback failed too; the session was discarded) | null). Leased sessions are never evicted (owner decision), with one exception (decision B-22, 2026-11-14): a gateway that runs out of memory is replaced (`ISABELLE_GATEWAY_FATAL_ON_OOM`, default on), and every session on it ends, leased ones included. A second exception (B-23, 2026-11-15): a run kept by an incremental `PUT …/document` that outlives `ISABELLE_KEEP_MAX_S` is stopped by a reset of that session's document, leased or not (the session stays; the next load says why it starts fresh). Two discards apply to leased sessions too, as no eviction does (IR-58): a session whose prover died (`prover_died`; the sweep also judges one whose fill step is parked for a slot, IR-43) and one whose state is unknown (`session_poisoned`: a Py4J network error, a failed rollback or reset, and in the strict mode a wait that expired while the backend ran, IR-48).
  **A memory error** (owner, round 2 decision 1, its server-wide part removed by the memory round's sub-decision ①; `memory/memory_error.py`; the full rule: `docs/MEMORY.md` §7). It is decided by the prover's own records only (owner, 2026-11-26, decision 4): for a prover that lives, Poly/ML's own out-of-store line on the session's prover stderr since the call began; a prover found dead is judged once, as `docs/MEMORY.md` §8 states (the prover-death round, 2026-11-26: one record, one judge, three answer shapes, the kill rule, the life window, the 13 read routes; its known limits are the one list there); no message text decides it (`exception Size raised` is a failed step), and a Poly/ML record that could not be read is said so in the answer's `note`; for a big-step build only the build tool's own exit by signal 9 (137/−9), judged by the sessions' kill rule (memory only when the container's OOM-kill count rose during the build, else 503 `build_killed`; `docs/MEMORY.md` §7): a build at its own prover's heap cap is a failed build (200 `change_input`). The failing call is undone in its own operation and answers 503 `memory_pressure` (`state`, `retry: unknown`, `memory_scope` prover_cap | container | unknown, the prover's last heap and RSS readings with their ages, `check`; a fill job's body also carries `memory_scope`, `gateway` there after its gateway's memory end). That call only: no other session is marked, no fill job stopped, no kept run reset, and the session's next call runs as any call does.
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
provisioning). `docker-compose.yml` mounts the checkout read-only (writable binds for `logs/`, `server/repl/lib/` and `server/repl/thys/`; SRV-32) and also sets `mem_limit: 14g` on `isabelle-pool-server` so the
memory admission gate has a real cgroup ceiling and cAdvisor can report OOM events.
Note: the compose service runs `bash`; start the server manually (`python -m
server.app.main`) or Prometheus targets show DOWN until it is up.

### Evaluation Workflow

In the evaluation repository: its `README.md` states the harnesses' rules (no automatic retry: a
refused or failed IPS call is recorded with the server's `status`, `error`, `detail`, `state`,
`retry`, never sent again on its own; the MCP-comparison runs, their preflight, arbiter and
`--resume`) and the benchmark scripts' commands. What they read from IPS is the caller contract
below and `GET /api/v1/memory`'s `admission` facts.

## Key Architectural Decisions

### Session Management
The session manager keeps the pool in an OrderedDict (recency order, O(1) moves). Which idle sessions are closed for memory or for the pool size is the relief's choice, not the recency order: the largest RSS first (the heap where no RSS can be read), one at a time with a fresh reading after each (`memory/memory_plan.py`; `docs/MEMORY.md`).

### Lease-based Concurrency
A session has at most one lease (an `X-Lease-Id` that one client holds; a second acquire is refused while it is held, round 3 review IR-58). Releasing a lease keeps the session for reuse instead of destroying it. Any call under a lease marks the session used and moves its activity time, which the reaper reads (`deps.LeasedSession`; owner D5, seventh round), and `acquire` with `reuse_dirty: false` never hands out a used session, reads included (SRV-41, audit F13: `enter_theory` and `verify_chunk` used to leave a session looking clean). A used session that goes to a new lease starts clean (owner, 2026-11-20, A3 (a); `smallstep/clean_start.py`): its history, last report, checkpoints and fill job are cleared at acquire, and its document is reset (a new prover) before the new holder's first operation, unless that operation is a whole-document load, which resets anyway; `reuse_dirty` chooses only whether a used session may be reused. A fill job ends with its lease (release forgets it), and a 404 `session_gone` carries an ended session's `fill_job` only for the lease that held it (J11, J11b). A request's operations check its lease again once they hold the session's lock (`session_ops.check_request`, round 2 A1, re-audit ISO-2): the previous holder's late request runs nothing on the next holder's session and gets the answer of a wrong lease. The lease dependencies are async (`deps.leased_in_request`, `editing_in_request`): FastAPI runs a sync dependency in a copy of the request's context, which the handler never sees, so the request's claim (its lease, and whether it changes the document) is recorded there.

One operation per session at a time (SRV-26, 2026-11-15): every session route, every fill-job step and the sweep go through `smallstep/session_ops.py` (`run_op` / `start_op`), an `asyncio.Lock` per session held until the operation's thread ends; the session is `in_use` meanwhile, reads included. A request waits at most its own wait budget, then gets 409 `error: "session_busy"` with `Retry-After` (nothing ran; retry). Two more 409s say why nothing ran: `sledgehammer_slots_busy` (every server-wide sledgehammer slot stayed in use for the request's wait, which the lock wait and the slot wait share; IR-55) and `snapshot_outdated` (the document was still being updated, so nothing was read; `Retry-After: 1`; IR-52). While a fill job runs on a session (or its POST loads the text), a call that changes the document (step, `verify_chunk`, `PUT …/document`, `enter_theory`, checkpoint restore, rollback, diagnostic) answers 409 `fill_in_flight` (nothing ran; `deps.EditingSession`, results round B6; checked again once the operation holds the session's lock, so a fill POST that arrives between the check and the lock is seen, round 2 A2, re-audit ISO-1): the job's steps use the command indices of the document it loaded. `start_op`/`run_op` take a `check` that runs under the lock too (a fill job's probe and reload refuse to start past `max_total_s`). A route that calls `asyncio.to_thread` on a session directly fails `tests/smallstep/test_session_ops.py`.

### The caller contract (owner, 2026-11-17)
Every call that fails or does nothing tells the caller why, what it left and whether a retry helps. Every non-2xx body is `{error, detail, state, retry}` (+ `retry_after_s` and `Retry-After` when the retry waits): `state` is unchanged | rolled_back | kept | reset | discarded | unknown, `retry` is safe | after_seconds | larger_timeout | change_input | new_session | check_state | never | unknown. `unknown` (owner, 2026-11-20, round 2 decision 3: "it is up to the caller whether to retry, so no automatic retry should be allowed") says the server cannot tell whether a retry helps: the memory answers (`memory_pressure`, `pool_full`, `bigstep_time_cut`, `heap_busy`, `bigstep_busy` for its memory check, round 2 fixes B5) carry it with their facts and no wait, as does 503 `build_killed` (a build killed by signal 9 whose sender the server cannot tell), and nothing in the server, the client, the MCP servers or the evaluation harnesses repeats a refused or failed call by itself (a session create decides on one memory reading; `ISABELLE_MEMORY_ADMISSION_RETRIES` is gone). Fill-step parking stays: a parked step never ran. Every error class in `server/app/errors.py` (and `heaps/heap_errors.py`) states the four in its own body, every answer is built by `api/v1/answers.py`, and `tests/repo/test_caller_contract.py` fails a hand-built `HTTPException` or 4xx/5xx `JSONResponse`. Step, chunk, document and big-step answers carry `state`, `retry` and `note` (`api/v1/outcomes.py`; Scala `Repl_Result.in_node/inserted/timed_out`); sledgehammer answers `outcome: not_run` with `error` when there is no goal. A session the server ended answers 404 `session_gone` with when and why (and a fill job's last state); a backend error is 502 `backend_error` with Isabelle's own line; the memory 503's tier is `memory_state`. A rollback never removes a document load (409), a rejected theory header inserts nothing (rolled back in both modes), `enter_theory` with imports never inserts a second header (the same header again is a no-op; a theory that holds other text is 409 `theory_already_begun`, SRV-42), a `report: false` load that timed out or inserted nothing answers `reset` (SRV-40), checkpoint ids are never reused. Cancelling a fill job (`DELETE …/fill_sorries`, release, either close) returns once its last step has left the session, and release and both closes report the job as `fill_job` (SRV-39). The MCP servers pass the fields through with advice (`mcp_servers/common/memory_advice.contract_answer`): `retry: unknown` gets no time, the advice gives the facts and leaves the choice to the caller; in the MCP's memory answer `state` is what the call left and `memory_state` the tier; neither MCP server repeats a caller's call (a lost scratch or file session answers `session_gone` and the next call takes a fresh one; an answer whose `state` is `discarded`, a 200 as well as an error, drops the session at once in both MCP servers (only the session it was about: a late answer never drops a theory entered after it, MCP5-1), and a fill status or cancel that answers 404 `session_gone` drops the file's binding, MCP4-1; a read during which the fill job ended answers `fill_ended_during_call`) (owner, round 2 decision 3); they pass a memory answer's `memory_scope`, `heap_mb`, `rss_mb` and `probe_age_s` through and word the advice by scope (`prover_cap`: change or split the text, no release advice; `container`: it may work once memory frees, read the memory tool first); `check` names the MCP's own memory tool, and their memory status tools show `admission` as facts (`mcp_servers/common/memory_facts.py`; round 2 fixes B1–B3, MCP side); an LSP load that a memory error reset makes the next sync load the file again (A8); the client raises `client._base.ServerError` with them. Audit and evidence: `claude-work/2026-11-17-plan-caller-reporting-and-features/`, `claude-work/2026-11-17-impl-caller-reporting/`.

### The memory design (B) (owner, 2026-11-25: "Keep the 12 core design recorded")
**The memory workflow is documented in one place, `docs/MEMORY.md`** (owner, 2026-11-24: "all the memory related designs should be stated in the memory section of the note and later be displayed on to the website"; the docs site renders it at site P1): each design with its rule and its reason. In short (the memory round, 2026-11-25, code in `server/app/memory/` and Scala `memory/heap_watch.scala`): the measurement (the cgroup minus reclaimable cache, else the host; critical when the admission rule refuses); each prover's heap from Isabelle's statistics stream and its RSS by the pid asked once at its start (④); Poly/ML's own `--maxheap` per prover; a create or a build admitted on a fresh reading alone, no size estimated, creates one at a time, the pool by count (③); one relief procedure for a refused create and for the sweep at critical: idle unleased sessions closed one at a time, the largest first, a fresh reading after each (also after a skipped candidate), a failed close stops it, never for memory others hold; one admission or relief at a time (`relief_lock`; the sweep skips its relief while another runs); a create cancelled after its prover started closes that prover on a thread of its own; a fixed Sledgehammer slot count and no new solver at critical (an interactive call is refused on arrival, wherever it would wait; the parked reason is a fact about the queue); a memory error is decided by the prover's own records only (for a living prover, Poly/ML's out-of-store line since the call began; an unreadable record is said so) and answers its own call only (①; the fix round's owner decision 4, 2026-11-26); a prover's death is judged once from its records, and a gateway's end with the cause the server saw (`docs/MEMORY.md` §8, the prover-death round's owner decisions 0–5, 2026-11-26); a timed-out answer adds `memory_state`, `heap_mb`, `probe_age_s` (decision 3); the fill job's final load runs at any tier, its memory failures told (decision 2); no GC request of any kind (②); the dead-prover discard, the `oom_score_adj` ranking, the gateway replaced on its own OOM and the kept-run bound stay; the MCP servers' memory mechanisms are `docs/MEMORY.md` §14. Each relief close, out-of-store line and score change is recorded (`memory/safety_net.py`) and shown in `GET /api/v1/memory`, never with a process id.

### Pooling and Idle Cleanup
The server maintains a pool of warm Isabelle sessions. Idle sessions (older than IDLE_TIMEOUT_SECONDS) are automatically cleaned up by a background task. When the pool is exhausted, new sessions are created on-demand up to POOL_SIZE; past it a create closes idle unleased sessions as its plan says (largest RSS first), else answers 503 `pool_full`.

### Small-step vs Big-step Verification
- **Small-step** (execute_command): Interactive, maintains session state, allows checkpoints and rollback. Used for step-by-step proof development. The request `timeout` is a JVM wall budget: a command still running when it expires is ROLLED BACK and reported as `success=false` with a timeout error (retry with a larger timeout) — it never keeps running in the background (ISSUES.md Bug 15). The one exception, a timed-out incremental `PUT …/document`, keeps its command, shows it as `background_since` and is bounded by `ISABELLE_KEEP_MAX_S` (SRV-23). A `PUT …/document` restarts the prover only when it must: a fresh session's first load starts no second prover, and an incremental load (`report: true`, the same theory) falls back to the reset path only for a header change, i.e. a first change before the end of `begin` (the texts are diffed after their common prefix, `Edit_Utils.text_diff_edits`) or an edit at its end that leaves no whitespace after `begin` (`Repl_Session.replace_document`). Ported from Zhicheng Hui's fork, PR #3 (round 6).
  Every step, chunk and document reports `used_sorry` (a `sorry` in the text, or a fact it added that rests on one, also an earlier one; both modes) and `oracles` (U16, SRV-33). The strict mode below is best effort, with known holes (SRV-36: a step read after a document that ends inside an open literal; SRV-37: a theory imported by path), so it is not a guard against an adversarial agent; it is frozen (owner, 2026-11-19). In the strict mode a cheat word (`quick_and_dirty`, `skip_proof`, `smt_oracle`, `eval`, `normalization`, `inductify`) or an unnamed top-level goal (keyword kind `thy_goal_stmt`, names read with Isabelle's own statement grammar, so `lemma "":` is unnamed) is refused with 422 `strict_refused`: before the step runs, on its text, and again after it, on the step's own commands as PIDE parsed them (round 3 review IR-18, IR-19); `sorry` stays a flagged placeholder (owner O9); a fact resting on any other oracle, or on a proof that failed, fails the step; and every failed step is rolled back in the same call (owner O15 (a)), with Isabelle's own error. A step or chunk must start at a token boundary as PIDE reads the node: one whose text continues a comment, string or cartouche the earlier text left open fails with a plain error, in both modes (strict rolls it back; permissive keeps it as Isabelle reads it; IR-40, owner O21). Responses also carry `failed_proofs`, the facts the text added that rest on a proof that failed, with Isabelle's error (IR-44). A strict document keeps Isabelle's errors, also with `report: false` (IR-41), and is reset on a door finding, an oracle, a check that could not run or a load that timed out (owner Q1); the fill input is refused (IR-47), and a fill job whose split-pass reload is refused or times out (also reset) ends `status: "error"`, its `error` saying why and that the document was reset, its rows and `patched_text` kept with the splits reverted (IR-61, owner 2026-11-17). A failed proof is a row of the walk, never `probe_failed`. Cost: two overlay queries per step; the fact names stay in the prover (IR-37).
- **Big-step** (verify_bigstep_text): Batch verification via Isabelle's build, no session reuse, good for whole-theory checking and parallelization. It runs Isabelle's `process_theories` through the component's fixed-argument tool `ips_process_theories -l <field> -D <dir> <theory>` (round 7b, sheet 3.1 (b)): Isabelle builds the theory as its private `Draft` session on the field's image, in a folder it creates and deletes with the session's build database, and the tool exits with the build's return code; no ROOT is written and no build database stays (a build IPS kills at its deadline leaves that folder in Isabelle's temporary directory). In the strict mode (`ISABELLE_ALLOW_ML_COMMANDS=false`) the build also runs a server-written check theory, a second theory of the `Draft` session that imports `Draft.<theory>` (`strict/strict_check.py`, ML in `server/repl/src/ml/IPS_Strict.ML`; S3f, SRV-25): it refuses `sorry`/`\<proof>`, the tokens `quick_and_dirty`, `skip_proof`, `smt_oracle`, `eval`, `normalization`, `inductify` (Isabelle's own lexer, every spelling), unnamed top-level goals, and any fact resting on any oracle (quickcheck's generator equations excepted), and the error says which. `field` and `theory_name` are validated (SRV-27), and in both modes a `theory_name` Isabelle declares global (`Main`, `Complex_Main`, `Pure`, …) is refused with 422 `theory_name_refused`: the build would check the library's theory, not the text (IR-20). In the permissive mode big-step is a plain build with Isabelle's own verdict. Big-step runs no walk, so its answers carry `used_sorry`, `oracles` and `failed_proofs` as `null` (B4). A build killed by signal 9 is no verdict on the text, judged by the sessions' kill rule (`docs/MEMORY.md` §7; the big-step kill rule (a), round 7a): the kill is the build tool's own exit code, 137 or −9 (Isabelle's build tool exits with the largest return code of its sessions; no build log database is read, sheet 2.6 (a)), and the container's OOM-kill count is read at the build's start and end. Killed while the count rose, it answers 503 `memory_pressure` (`state: unchanged`, `retry: unknown`) (round 2 decision 1, replacing B2's 200 `after_seconds`; that build's own error: nothing else stops); killed while it did not rise, or with no count to compare, 503 `build_killed` (`state: unchanged`, `retry: unknown`, `killed_by: signal_9`, `memory_cause: unknown`: the server cannot tell who sent the signal). This is told by process facts only, never the log's text (second fix round B1, MEM3-1). A build whose prover reached its own heap cap (Poly/ML prints "Run out of store", then "Failed to recover", and exits 1) is a failed build: 200, `success: false`, `retry: change_input`, as a failed proof answers; the same text fails again at the same cap, and the MCP-comparison arbiter scores it unsolved (MEM4-3). The project's client waits for a big-step answer for the request's `timeout` plus `client.execution.BIGSTEP_ANSWER_GRACE_S` (60 s, at least the server's kill of a timed-out build), so the 200 `larger_timeout` and the 503 `bigstep_time_cut` reach the caller (round 2 fixes C1). Its `timeout` is bounded (`> 0`, at most `ISABELLE_REQUEST_TIMEOUT_CAP`, finite) and covers the whole request: the waits for a build slot and for the same text's earlier build count in it, and a request whose budget runs out while waiting answers 409 `bigstep_busy` (nothing was built, `retry: after_seconds`); the memory gate runs again once the build's slot is held, for heap builds too (B9). Both memory checks keep the request's deadline too (a check that cannot finish in time answers 409 `bigstep_busy` naming the memory check) and run on two threads of their own (`MemoryPolicy._admission_executor`), so a default thread pool full of session operations cannot hold a big-step or heap admission (isolation round 2 E1, BIG-2); the heap route's first check runs there too, bounded by `Heap.ADMISSION_WAIT_S` (30 s; past it 409 `heap_busy`, `retry: unknown`, nothing built; round 2 decision 4 (b)). A build that times out answers in one of two ways (owner Q2 = (c), isolation round 2 B3): when the waits before it started (a build slot, the same text's build, the memory admission, the first read of Isabelle's global-theory table) took at most max(`Timeouts.BIGSTEP_SETUP_ALLOWANCE_S` = 1 s, `BIGSTEP_SETUP_ALLOWANCE_FRACTION` = 5% of the timeout) (`build_verify.setup_allowance`; round 2 decision 2 (b)), the build had its full time and the answer is 200, `success: false`, `state: unchanged`, `retry: larger_timeout`; when they took more, the build did not have its full time and the answer is 503 `bigstep_time_cut` (`state: unchanged`, `retry: unknown`; `build_s`, `waited_s`, `timeout_s` in the body): nothing was verified, a server error, not a verdict. Its cache is keyed by the text, `theory_name`, the field, its dependencies and the mode, and capped (B3). The MCP-comparison arbiter records the server's `ml_mode` with every score (audit F7); it scores by the answer's `retry` (solved: `theory_verified`; unsolved: `change_input`, `larger_timeout`; no verdict: any other word, `unknown` included, or no answer at all), and it stops the run (exit 2) only on an answer that proves the setup wrong (no `retry`, as from a server older than the caller contract such as `main` at c723e06, a body that is not JSON, `retry: never`, a 422 on its own input, `theory_name_refused`; round 2 fixes D2), keeping the attempt unscored for `--resume` (the evaluation repository's `common/arbiter.py` `ArbiterStop`, `run_until_stopped`); no check says whether a permissive score rests on ML in the text (the gate that tried was removed, owner 2026-11-19; a checker is designed and frozen, 2026-11-20). A timed-out build is killed with its Poly/ML process (each build carries a marker in its environment, SRV-38). IPS's kill at the request's deadline is the build's only time limit: Isabelle's build `timeout` option is not passed, since its timer starts only after the JVM and the session setup, so it cannot keep the request's deadline (sheet 2.6 (d)).

### Sledgehammer Integration
Sledgehammer is exposed end-to-end as a small-step automation primitive: the `isabelle_pool_server_sledgehammer` Query_Operation in server/repl/src/ml/IPS_Sledgehammer.ML runs Isabelle's sledgehammer as a PIDE overlay on a host command (Document_Utils.overlay_query), Backend_Probes.sledgehammer hosts it on the document's last command (the LSP-like sledgehammer_at hosts it on the command at a given line — same operation), and the FastAPI endpoint POST /api/v1/sessions/{session_id}/sledgehammer (routes/automation.py, schemas SledgehammerRequest/SledgehammerResponse) runs it on the current proof goal under a lease. Outside a proof it returns no suggestions. No text edit is made, so nothing can leak into the proof script. `success` (and `found` of `/sledgehammer_at`) is true only for a `Try this:` line; both carry `outcome`/`method` from success_checker.classify_sledgehammer. The server-side **fill_sorries job** (merged 2026-10-21 from impl-de-sorry) builds on the same mechanism: the `isabelle_pool_server_sledgehammer_fill` Query_Operation (max_proofs, optional prover list, a `subgoals=N` line) hosted on a command by chunk-report index (Document_Utils.sledgehammer_at_command_json, the session's `FillQueries` in fill/fill_queries.py); fill/fill_sorries.py runs it sequentially on every `sorry` of a submitted text, patches the proof, reports an ETA, and is started/polled/cancelled via routes/fill.py; automation/sledgehammer_slots.py is the one counter for interactive sledgehammers and fill steps (a fixed `ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER`; no new solver while a fresh reading says critical — jobs park, interactive calls are refused; with memory management off a wait for a slot is a queue, never a park); memory/atp_attribution.py walks the gateway JVM's descendants (the solvers run in their own sessions under `bash_process`) and attributes their RSS to the session whose step runs (`sledgehammer_mb` / `_peak_mb` / `_shared_with` in `GET /api/v1/memory`). The LSP MCP exposes it as `isabelle_fill_sorries` / `isabelle_fill_status` / `isabelle_fill_cancel`. Each interactive suggestion is checked the same way (owner ii (a); 10 s in all; design A: Isabelle's oracles of the suggestion's own closed theorem on its subgoal, no hypothesis read): `success` / `found` / `outcome: proved` only for one whose theorem holds no `skip_proof`; the others are listed only in `rests_on_sorry: [{method, lemmas, reason}]`, never in `suggestions`, `results` or `raw_output` (an unchecked one too; owner Q3, second fix round A5; both MCP sledgehammer tools filter the same way, `mcp_servers/common/proof_search.py`); their `Try this:` line, and the status line of a prover that is that proof's method ("simp found a proof...", "simp: Duplicate proof"; Isabelle2026 runs try0's methods as provers), are in none of `suggestions`, `results`, `raw_output` (fourth fix round R-1); an `apply` or `prefer i apply` suggestion (sledgehammer prints one for a goal with two or more subgoals) is checked on its subgoal like a `by` (owner, third fix round A2, SORRY4-2); a check that could not run is said apart from one that rests on sorry, with `retry: unknown` (`change_input` when every proof rests on sorry; never `safe`), and `/sledgehammer_at` carries `state` and `retry` then; when all rest on sorry, `outcome: rests_on_sorry`, `error` names the lemmas, `retry: change_input` (no `del:` there; FILL2-10). NOTE: the Query_Operation registrations are intentionally at the top level of each ML file, after its structure (the structure only holds the functions); see commit ca73379 for the original placement conflict.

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
- There is no requirements file: every dependency lives in pyproject.toml, and the lock pins it (`pip install -r pylock.dev.toml`, pip 26.3 or later, Linux only; or `pip install -e ".[mcp,dev]"`, extras `mcp`, `dev`).

**Docker container is up but API not responding**
- The entrypoint starts the server automatically; the gateway JVM takes 1-2 min. Check `docker compose logs -f isabelle-pool-server` and `curl localhost:8000/readyz` (503 until the gateway is up). If you overrode `command:` to `bash`, start it yourself: `python -m server.app.main`.

**pip install -e . fails with dependency issues**
- Ensure pip is upgraded: pip install --upgrade pip.
- Runtime deps (pyproject.toml): fastapi[standard] (brings uvicorn, httpx, watchfiles), py4j, prometheus-client, prometheus-fastapi-instrumentator, psutil (>=7.2.2,<8; the process trees), pydantic-settings (>=2.14,<3).
- Extras: `mcp` (`mcp>=1.14.1,<2` — mcp 2.0 removed `mcp.server.fastmcp`; older versions do not pass `Optional[Context]` to a tool, MCP-2), `dev` (pytest, ruff, pylint, mypy, pre-commit).

## File Structure Summary

```
repo_root/
├── server/repl/                   # Scala/ML backend with Py4J gateway (Isabelle component; moved under server/ 2026-09-27)
│   ├── src/main/scala/repl/       # The gateway JVM, `package repl`, in folders by function (each path in etc/build.props):
│   │                              #   gateway/ (entry point, settings, ReplBackend, results), prover/ (Isabelle sessions,
│   │                              #   teardown), document/ (Repl_Session, edits, theory status, document_utils, the
│   │                              #   Backend_* document surfaces), queries/ (Backend_Probes), build/ (the tools
│   │                              #   ips_process_theories, ips_build_heap, ips_global_theories), memory/ (Heap_Watch)
│   ├── src/ml/                    # the ML side, one file per function, in init.thy's order: IPS_Strict,
│   │                              #   IPS_Text, IPS_Sorry_Check, IPS_State_Queries, IPS_Sledgehammer,
│   │                              #   IPS_Fill_Probe, IPS_Prover_Pid, IPS_Strict_Queries (each query
│   │                              #   registered beside its code)
│   ├── thys/                      # init.thy (the template, the one list of ML files); generated
│   │                              #   wrappers and the default theory IsabelleREPL (untracked)
│   ├── Admin/                     # init (component registration), ensure_settings.sh (ML heap cap + GC logs),
│   │                              #   container_entrypoint.sh (init -> settings -> exec server)
│   ├── etc/build.props            # Isabelle component build (isabelle scala_build); build.gradle is IDE-only
│   └── README.md
├── server/                        # FastAPI server
│   └── app/                       # one package per function; a module imports only from its own layer and the
│       │                          #   layers below it (Import Linter, [tool.importlinter] in pyproject.toml)
│       ├── main.py                # FastAPI app, middleware, exception handlers
│       ├── errors.py              # the caller contract: State/Retry words, error_kind words, every error class
│       ├── api/v1/                # the HTTP layer: router.py (routes/*.py, one module per concern, in order),
│       │                          #   deps.py (+ the app's manager and heap pool), serializers.py, answers.py, outcomes.py,
│       │                          #   schemas/ (one *_models.py per route module, field_validators.py, answer_fields.py)
│       ├── core/
│       │   ├── config.py          # the settings models (pydantic-settings), read once at the start
│       │   ├── logging.py         # Structured logging setup
│       │   ├── metrics.py         # Prometheus counters/gauges
│       │   ├── validate.py        # names and paths a request carries: safe names, import names, heap roots (422)
│       │   ├── budgets.py         # wall budgets: sledgehammer, the fill probe and check, import coverage, kept runs
│       │   ├── process_tree.py    # the process table through psutil (trees, markers, RSS, kills)
│       │   └── procfs.py          # the Linux /proc records psutil lacks (stat in one read, SigPnd/ShdPnd,
│       │                          #   oom_score_adj, meminfo, own cgroup)
│       ├── gateway/
│       │   ├── repl_backend_gateway.py  # spawns the gateway JVM, the Py4J bridge, the Protocols of the wire
│       │   ├── thy_init.py        # wrapper theories for import sets
│       │   ├── threaded_backend.py  # one worker thread per session for backend ops
│       │   ├── backend_waits.py   # Python waits from the JVM budgets; the state-unknown discard
│       │   └── backend_reaper.py  # tagged creations, the orphan backend reaper
│       ├── strict/                # the strict mode (frozen)
│       │   ├── input_guards.py    # strict-mode verdict filter (ML, ML antiquotations, axiomatization; not a security boundary)
│       │   ├── diagnostic_guard.py # /diagnostic command allowlist
│       │   ├── strict_steps.py    # the step door and the oracle walk
│       │   └── strict_check.py    # big-step's check theory
│       ├── smallstep/
│       │   ├── session.py         # Per-session state, small-step execution
│       │   ├── session_ops.py     # one operation per session (the lock), clean_start.py, kept_runs.py
│       │   ├── internal_models.py # Internal domain models
│       │   ├── theory_chunks.py   # Command preview helpers
│       │   ├── theory_parsing.py  # Isabelle's header read as a TheoryHeader, suggested_field by the session graph, build_theory_header
│       │   ├── import_coverage.py, unicode_normaliser.py
│       │   └── success_checker.py # Result classification (error kinds, warnings)
│       ├── automation/
│       │   ├── sledgehammer_slots.py  # the fixed slot counter; no new solver at critical (sledgehammer + fill steps)
│       │   └── sledgehammer_results.py  # the outcome words and classify_sledgehammer
│       ├── sorry_check/
│       │   ├── fill_checks.py     # design A, per row: a found proof's step verdict (Isabelle's oracles of its own theorem)
│       │   └── fill_lemmas.py     # design A, per lemma: the verdicts from Isabelle's record after the final load
│       ├── heaps/heap_pool.py     # Verified per-project heaps (Isabelle's build -b, ips_build_heap; staleness by its -n); heap_errors.py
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
│   ├── async_client.py            #   never imports server code (tests/repo/test_dependency_rules.py)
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
│                                  #   release_notes.py (the release: Releases above)
├── docker-compose.yml             # root; build context . with dockerfile deploy/Dockerfile
├── examples/                      # demo.ipynb (API walkthrough incl. sledgehammer), figs, heap_demo_project
├── docs/                          # MEMORY.md (the memory designs, one source), DESIGN_CHOICES.md, ISSUES.md, devnote.md, INSTALL_MANUAL.md
├── archive/                       # frozen material: rc0-image/ (how the RC0 image was built)
├── tests/                         # unit tests by component (<component>/, mcp/, client/), repo/ (the gates),
│                                  #   fakes/ (the shared fakes), live/, ml_harness/, fixtures/
├── pyproject.toml                 # package + ALL deps (extras mcp/dev), tool config; the version source
├── uv.lock, pylock.toml, pylock.dev.toml  # the lock (python -m deploy.lock; never edited by hand)
├── CHANGELOG.md                   # each release's changes (Keep a Changelog); its GitHub Release notes
└── README.md                      # User documentation
```

## Additional Resources

- **API Documentation**: the live spec at /openapi.json (Swagger UI at /docs)
- **Isabelle Proof Engine**: See the official Isabelle 2026 documentation for proof state semantics
- **Evaluation**: the evaluation repository (benchmarks, the MCP comparison, memory scaling, training metrics; its `README.md`); the tracker rows it took are marked "moved to the evaluation repository" in docs/ISSUES.md
- **History**: the two earlier REPL prototypes this server grew out of were removed from the repository on 2026-11-10 (unpublished); `archive/rc0-image/` keeps the RC0 image notes
- **Demo**: examples/demo.ipynb walks through the API (including a sledgehammer-via-step example); examples/figs/ holds report write-up material
- **Feature tour**: examples/features.ipynb, one section per caller-visible feature, raw HTTP (helpers in examples/features_support.py), each ending in an `assert`; light (owner, 2026-11-19: the one server it is pointed at, `IPS_URL`; one session; no build, no ATP; a mode-specific section shows the server's own mode). **Every new caller-visible feature adds a section there** (owner, 2026-11-17), as light as the feature allows, and the live layer runs it
- **Known Issues**: docs/ISSUES.md tracks open bugs and design discussions

## Response Style

End every response with: 喵(ゝ∀･)⌒☆
