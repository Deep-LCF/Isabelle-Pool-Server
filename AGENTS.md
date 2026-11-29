# AGENTS.md — Isabelle Pool Server

> This file is written for AI coding agents. The reader is assumed to know nothing about the project. All commands are given relative to the repository root. `CLAUDE.md` is the companion file (architecture walkthrough, env reference, troubleshooting); this one is the compact reference — when the two disagree, the code wins and both should be fixed.

## Universal Workflow Rules

These rules apply to every user request:

### Rule 1: Plan or research before implementing
For every user request, start with planning, research, or investigation **unless the user explicitly says "implement"**. Do not make core code edits, file modifications, or destructive changes before a plan or research phase has been completed and communicated.

Examples:
- "Fix this bug" → investigate first, then propose a fix.
- "Add a feature" → plan first.
- "How does X work?" → research and explain.
- "Implement X" → proceed directly to implementation.

For bug reports specifically: analyze first, present the list of bugs found with affected files and root causes, and ask the user explicitly whether to fix them now or later. Do not edit code until the user confirms. Bugs are tracked in `docs/ISSUES.md` (numbered `Bug N` sections + the Open Findings Tracker + a dated work log); a fix is not done until its ISSUES.md row is updated and a regression test exists.

### Rule 2: Ask before choosing among options
If you present multiple approaches or options to the user, **always ask which one they want before implementing**. Do not proceed with one option on your own just because you prefer it. Wait for the user's explicit choice.

### Rule 3: Sign-off format
End every response with the exact string:

喵(ゝ∀･)⌒☆

### Work artifacts
Test/demonstration artifacts for a task (ad-hoc smoke scripts, the write-up of what was verified) go under `claude-work/<task>/` with a `NOTES.md` (gitignored, kept for reference). Real source changes stay in their normal locations.

## Project overview

**Isabelle Pool Server** turns Isabelle into a managed, concurrent service — a pool of warm PIDE sessions behind a REST API with lease-based ownership, memory-aware admission control and Prometheus observability (the Isabelle counterpart of Kimina Lean Server). It exposes the prover through the HTTP API, an async Python client (`PoolAsyncClient`), and two MCP (Model Context Protocol) servers, and serves three uses on that core: a **training/evaluation environment** for LLM provers (**small-step** execution with checkpoints/rollback, **chunk** verification via `verify_chunk`, **big-step** whole-`.thy` verification via `isabelle build`), a **verification service** for single or batch workloads (the batch loop is client/MCP-side; there is no server job queue), and a **platform for many concurrent agents** (isolated sessions over a shared pool; no coordination between agents; no authentication — trusted network only).

It grew out of two earlier REPL prototypes by Tom Milan (University of Cambridge) and Zijing Li (University of Edinburgh), unpublished and no longer in this repository; this server is implemented by Xuanwei Ren (University of Edinburgh).

The system has three layers:

1. **Scala/ML backend** (`server/repl/`) — wraps Isabelle as an interactive REPL using Isabelle/Scala and Isabelle/ML, exposed to Python via Py4J. State queries (goals, facts, sledgehammer) run as PIDE overlay `Query_Operation`s — no document edits (since 2026-09-30, ISSUES.md Bug 14).
2. **FastAPI server** (`server/`) — HTTP service with session pooling, lease-based concurrency, big-step/small-step verification, sledgehammer, checkpoints, heap pool, Prometheus metrics.
3. **Python client & MCP layer** (`client/`, `mcp_servers/`) — user-facing SDK and agent bridges.

The evaluation and benchmarking scripts, their consolidated results, the cross-MCP comparison harness and the memory-scaling and training-metrics experiments live in a repository of their own (the evaluation repository, since 2026-11-27; it installs this repository's client and names an IPS checkout with `IPS_CHECKOUT`). This repository contains the deployment files and monitoring stack (`deploy/`), a demo notebook (`examples/`), read-only history (`archive/`), and implementation notes/artifacts from prior agent sessions (`claude-work/`, gitignored).

Design rationale for the architecture lives in `docs/DESIGN_CHOICES.md`; the living bug log is `docs/ISSUES.md`.

## Technology stack

- **Theorem prover**: Isabelle 2026 — the `ISABELLE_VERSION` build arg in `deploy/Dockerfile` (default `Isabelle2026`; the 2026 release candidates also build; `Isabelle2025-2` and earlier do not, the PIDE header API changed in 2026-RC1). Heaps are version-locked: never share a user-data volume across versions.
- **Python**: 3.12 in Docker; 3.11+ for local dev (`requires-python >=3.11`). On the maintainer's host Python lives in the conda env `Isabelle Pool Server` (`conda run -n Isabelle Pool Server ...`); in the container it is `/usr/local/bin/python`.
- **Scala**: Scala 3, compiled by Isabelle itself (`isabelle scala_build` from `server/repl/etc/build.props`; no Gradle/JDK in the install — `build.gradle` is IDE-only). scalafmt 3.8.3.
- **Interop**: Py4J (`server/app/gateway/repl_backend_gateway.py` ↔ one shared gateway JVM).
- **Web framework**: FastAPI + Uvicorn. **HTTP client**: `httpx`.
- **Metrics**: `prometheus-client`, `prometheus-fastapi-instrumentator`; Prometheus + Grafana + cAdvisor in compose.
- **MCP**: `mcp>=1.14.1,<2` (the `mcp` extra in `pyproject.toml`; mcp 2.0 removed `mcp.server.fastmcp`; older versions do not pass `Optional[Context]` to a tool).
- **Formatting/linting/type-checking**: `ruff` (format and lint, 100 columns; it replaces black and isort), `pylint`, `mypy` (strict).
- **Testing**: `pytest` (~380 unit tests, no Isabelle needed).

## Key configuration files

| File | Purpose |
|------|---------|
| `pyproject.toml` | setuptools package `isabelle-pool-server` (packages: `server*` only); its `version` is the release's one source; the **single dependency list** — runtime deps (`fastapi[standard]`, `py4j`, prometheus, `psutil`, `pydantic-settings`) + extras `mcp`, `dev`; tool config for ruff/mypy/pylint/pytest/coverage. `[tool.pytest.ini_options] addopts = ""` — pytest adds no coverage flags by itself. |
| `uv.lock`, `pylock.toml`, `pylock.dev.toml` | The lock (`python -m deploy.lock`; never by hand): uv's resolution and its PEP 751 exports for pip, `pylock.toml` for the image, `pylock.dev.toml` for CI and development. |
| `CHANGELOG.md` | Each release's changes (Keep a Changelog 1.1.0, Semantic Versioning); a release's section is its GitHub Release notes (`.github/workflows/release.yml`). |
| `client/pyproject.toml` | The async client is its own distribution (`pip install -e ./client`), httpx only. |
| `deploy/Dockerfile` | `python:3.12-slim` pinned by digest + fontconfig (no JDK — Isabelle's bundled one compiles the backend via `isabelle scala_build`) + Isabelle tarball for the build arch (x86-64 or ARM, mirror fallback with a 1 MB/s floor, checked against its published SHA-256 in `deploy/isabelle_checksums.txt`); installs the deps from `pylock.toml`, runs `server/repl/Admin/init`, `isabelle scala_build`. `CMD` is `server/repl/Admin/container_entrypoint.sh`, which **starts the server**. |
| `docker-compose.yml` | Services `isabelle-pool-server` (builds natively for the host arch — do not pin `platform: linux/amd64`, qemu emulation makes Isabelle 5–20x slower), `prometheus`, `grafana`, `cadvisor`; `env_file: .env`; named volume `isabelle_user_data` → `/root/.isabelle`; `mem_limit: 14g` so the cgroup memory gate bites at a known ceiling. |
| `.env.example` / `.env` | Every setting with its description and default, generated from the settings models by `python -m deploy.env_example` (never edit it by hand; `tests/repo/test_env_example.py` fails on drift). `.env` is **not** tracked — `./deploy/setup.sh` creates it (with a random `ISABELLE_ADMIN_TOKEN`), or `cp .env.example .env`. Value lines must not carry inline `#` comments: the value would include them, and the start refuses it. |
| `deploy/setup.sh` | Docker path in one command (`--install-docker`, `--verify`, `--build-heaps "..."`, `--no-build`, `--isabelle-version`; refuses a stale image, checks the container's `isabelle version`); noisy output to `logs/setup.log`. Shares `deploy/lib.sh` (status lines, `run_logged`, `wait_healthz`, `smoke_test`) with `native_setup.sh`. |
| `deploy/native_setup.sh` | Native path in one command (`--system` apt + Isabelle under `/opt/<version>` with `/opt/isabelle` a symlink, `--systemd`, `--verify`, `--no-venv`, `--isabelle-version` switches versions side by side); output to `logs/native_setup.log`. By-hand steps: `docs/INSTALL_MANUAL.md`. |
| `deploy/export_turnkey.sh` / `Dockerfile.export` | Turnkey image: the regular image + the heaps/settings of the running deployment baked in (`--save` for a `docker load` tarball). The RC0-era hand-assembly lives in `archive/rc0-image/`. |
| `deploy/apt_packages.txt`, `deploy/isabelle_mirrors.txt` | The ONE apt package list and Isabelle mirror order, read by both the Dockerfile and `native_setup.sh --system`. `ISABELLE_VERSION` lives in `.env`/`.env.example` for both paths. |
| `deploy/isabelle-pool-server.service` | systemd unit template (`@USER@`, `@REPO@`, `@ISABELLE_HOME@`, `@PYTHON@`, `@PYTHON_DIR@`), filled by `native_setup.sh --systemd`. |
| `deploy/monitoring/` | Prometheus scrape config, Grafana datasource + dashboard provisioning. |
| `server/repl/etc/build.props` | Isabelle component build description (`isabelle scala_build` -> `lib/repl.jar`). `build.gradle`/`gradlew` remain for IDE import only. |
| `.scalafmt.conf` | scalafmt 3.8.3, Scala 3 dialect, max column 100. |

## Build and run commands

### Docker (recommended)

```bash
./deploy/setup.sh                      # .env + build + up + health check (add --verify for a smoke test)

# or step by step
cp .env.example .env
docker compose build isabelle-pool-server      # 10–30 min: Isabelle download + Scala build
docker compose up -d isabelle-pool-server      # entrypoint registers components, writes the ML heap cap, starts the server
curl http://localhost:8000/healthz     # {"status":"alive"}
curl http://localhost:8000/readyz      # 200 once the gateway JVM is up (1–2 min), else 503
curl http://localhost:8000/            # full health: version, gateway_alive, pool, memory

docker compose exec isabelle-pool-server bash  # shell for pytest / isabelle build / debugging
docker compose logs -f isabelle-pool-server    # live server log (also logs/server.log, rotating)
docker compose up -d prometheus grafana cadvisor   # Grafana :3000 (admin/admin), Prometheus :9090, cAdvisor :8080
```

`GET /` returns `service`, `version` (the release: `pyproject.toml`'s `version`, read at the start as `server/app/core/config.py::API.VERSION`), `status` (`healthy`/`degraded`), `gateway_alive`, `active_sessions`, `busy_sessions`, `max_pool_size`, `max_concurrent_sledgehammer`, memory fields, `timestamp`. The admin console is `GET /admin`; the OpenAPI spec is `/openapi.json` (Swagger UI `/docs`).

Changing `.env` needs `docker compose up -d --force-recreate isabelle-pool-server`, not a restart.

### Local (non-Docker)

Prerequisites: Python 3.11+, Isabelle installed and on `PATH` as `isabelle` (no JDK — Isabelle bundles its own). One command: `./deploy/native_setup.sh` (`--system` also installs Isabelle; see docs/INSTALL_MANUAL.md).

```bash
python -m venv .venv && source .venv/bin/activate   # or the Isabelle Pool Server conda env
python -m pip install pip==26.3
python -m pip install -r pylock.dev.toml            # the lock (Linux x86_64/arm64), as CI installs it
python -m pip install --no-deps -e . -e ./client    # or, anywhere: pip install -e ".[mcp,dev]" -e ./client
export PYTHONPATH="$PWD:${PYTHONPATH:-}"

./server/repl/Admin/init                                   # register the Isabelle component
isabelle scala_build                                       # compile the Scala backend (also implicit at gateway start)
python -m server.app.main                                  # or: uvicorn server.app.main:app --host 0.0.0.0 --port 8000
```

> **Stale volume (ISSUES.md Bug 7):** if the image is rebuilt while the named volume `isabelle_user_data` still exists, old component state can shadow the new image and the gateway fails with `Not found: py4j`. The container entrypoint re-runs `Admin/init` on every start; the manual fix is `docker compose exec isabelle-pool-server ./server/repl/Admin/init`.

### Isabelle 2026 environment gotchas (cost real time; still apply)

1. **Never export a system `JAVA_HOME` for Isabelle 2026** — it resolves its own bundled JDK and a foreign `JAVA_HOME` fails with `Unknown JAVA_HOME`. There is no system JDK any more (Gradle left the install path 2026-10-07; `isabelle scala_build` compiles the backend).
2. **Pin `HOME=/root` in container builds** — Docker Desktop's BuildKit may run steps with the host user's `HOME`, which makes Isabelle resolve an empty `ISABELLE_HOME_USER`.
3. **Build heavy heaps (e.g. HOL-Analysis) in a dedicated idle container** (`docker run -v isabelle_user_data:/root/.isabelle ... isabelle build -b -j 2 HOL-Analysis`), not inside the serving container — the 14 GB cgroup cap is shared with the running sessions. `./deploy/setup.sh --build-heaps "..."` wraps the common case.
4. **fontconfig + one font family are required** in the image even though the JVM is headless (RC2 image, 2026-09-30; internal working notes).

## Code organisation

Dependency direction (enforced by `tests/repo/test_dependency_rules.py`): `client` imports nothing from this repo; `mcp_servers` imports `client` only; `server` imports neither `client` nor `mcp_servers`; nothing here imports the evaluation (its own repository, where `evaluation` imports `client` only); nothing imports `archive/`. The client gets everything it needs from the server through HTTP endpoints (e.g. the canonical header parser at `POST /api/v1/parse_theory_header`), so the two stay consistent. Source files are capped at 600 lines (`tests/test_source_limits.py`, ratcheting allow-list for the two pre-existing offenders).

```text
repo_root/
├── client/                         # Async Python client — own package, httpx only
│   ├── async_client.py             # PoolAsyncClient = _base + sessions + execution + inspection + heaps mixins
│   └── _base.py, sessions.py, execution.py, inspection.py, heaps.py
├── mcp_servers/                    # MCP servers (import `client` only; NOT named `mcp` — that is the SDK)
│   ├── stepwise/                   # chunk-centric MCP: verify_chunk is the single execution tool; env prefix ISABELLE_MCP_
│   │   app.py / pool.py / config.py / README.md
│   ├── lsp/                        # file-sync (LSP-style) MCP: tools keyed by file path, scratch pool, heap tools;
│   │   app.py / pool.py / config.py / README.md     #   env prefix ISABELLE_MCP_LSP_, HTTP port 8849
│   ├── common/                     # env helpers, GymPool (shared client factory), is_not_found, dump_json
│   └── (deps: the `mcp` extra in pyproject.toml)
├── server/
│   ├── repl/                       # Scala/ML Isabelle REPL backend (an Isabelle component; launched only by the server)
│   │   ├── src/main/scala/repl/    # `package repl`, folders by function (each path listed in etc/build.props)
│   │   │   ├── gateway/                     # repl_backend_gateway.scala (Py4J entry point, the tagged factory, one
│   │   │   │                                #   shared JVM), repl_backend.scala, repl_settings.scala, repl_output.scala,
│   │   │   │                                #   json_reports.scala
│   │   │   ├── prover/                      # session_manager.scala (reads ISABELLE_PARALLEL_PROOFS), prover_sessions.scala,
│   │   │   │                                #   session_teardown.scala
│   │   │   ├── document/                    # repl_session.scala (PIDE document edits, checkpoints, Bug 22),
│   │   │   │                                #   document_utils.scala (overlay_query, settled_node_snapshot, Bug 15),
│   │   │   │                                #   edit_utils.scala (spliff diff → PIDE edits, Bug 18), thy_{info,parsing,status}.scala,
│   │   │   │                                #   backend_{lifecycle,chunk_ops,file_ops}.scala
│   │   │   ├── queries/                     # backend_probes.scala (the overlay queries' surface)
│   │   │   ├── build/                       # ips_process_theories.scala, ips_build_heap.scala, ips_global_theories.scala (the `isabelle ips_*` tools)
│   │   │   └── memory/                      # heap_watch.scala (Heap_Watch, Backend_Memory)
│   │   ├── src/ml/                 # the ML side, one file per function (IPS_Strict, IPS_Text, IPS_Sorry_Check,
│   │   │                           #   IPS_State_Queries, IPS_Sledgehammer, IPS_Fill_Probe, IPS_Prover_Pid,
│   │   │                           #   IPS_Strict_Queries); queries run as PIDE overlays, each registered beside its code
│   │   ├── thys/                   # init.thy (the template, the one list of ML files); generated wrappers and
│   │   │                           #   the default theory IsabelleREPL (untracked)
│   │   ├── Admin/                  # init (component registration, fast no-op when done), ensure_settings.sh
│   │   │                           #   (ML heap cap + GC logs), container_entrypoint.sh (init -> settings -> exec server)
│   │   └── etc/build.props         # isabelle scala_build description (build.gradle: IDE-only)
│   └── app/                        # FastAPI HTTP service
│       ├── main.py                 # app, lifespan, middleware (request id), exception handlers, /admin page
│       ├── api/v1/router.py        # aggregate APIRouter (routes in registration order)
│       ├── api/v1/deps.py          # LeasedSession / admin-token / safe-segment dependencies; the shared SessionManager / HeapPool
│       ├── api/v1/serializers.py   # response-shaping helpers
│       ├── api/v1/routes/          # one module per concern: health, sessions, execution, inspection,
│       │                           #   positional, automation (sledgehammer), checkpoints, heaps
│       ├── api/v1/schemas/         # Pydantic request/response models, one *_models.py per route module
│       ├── core/                   # config.py (the settings models), logging.py (contextvars), metrics.py (Prometheus),
│       │                           #   validate.py (safe names, import names, heap roots), budgets.py (wall budgets),
│       │                           #   process_tree.py (psutil trees), procfs.py (Linux /proc records), isabelle_env.py, uds.py
│       ├── gateway/                # repl_backend_gateway.py (spawns the JVM, Py4J bridge, JVM logs), thy_init.py
│       │                           #   (wrapper theories), threaded_backend.py (one worker thread per session),
│       │                           #   backend_waits.py, backend_reaper.py
│       ├── strict/                 # the strict mode (frozen): input_guards.py (ML-execution denylist),
│       │                           #   diagnostic_guard.py, strict_steps.py, strict_check.py
│       ├── smallstep/              # session.py (per-session state & small-step ops), session_ops.py, clean_start.py,
│       │                           #   kept_runs.py, theory_parsing.py (also POST /parse_theory_header), import_coverage.py,
│       │                           #   success_checker.py, theory_chunks.py, internal_models.py, unicode_normaliser.py
│       ├── automation/             # sledgehammer_slots.py (a fixed slot count), sledgehammer_results.py (the classifier)
│       ├── sorry_check/            # design A: fill_checks.py (per row), fill_lemmas.py (per lemma)
│       ├── heaps/                  # heap_pool.py (verified per-project heaps, task-group tenancy), heap_errors.py
│       ├── bigstep/                # build_verify.py (isabelle build big-step verifier)
│       ├── fill/                   # the fill job: fill_sorries.py, fill_model.py, fill_stages.py, fill_results.py, ...
│       ├── memory/                 # the memory design (B) (docs/MEMORY.md): memory_monitor.py, memory_plan.py (admission, the relief),
│       │                           #   memory_policy.py, memory_hooks.py, memory_error.py, session_memory.py, oom_ranking.py, ...
│       ├── sessions/               # the session pool (restructure step 10):
│       │   ├── session_manager.py  # the pool and the composition root: LRU, leases, discard_dead; its components
│       │   ├── sweep.py, gateway_life.py   # the sweep (cleanup_once()) and the gateway's start, replacement and liveness
│       │   ├── session_class.py    # MemoryAwareSession (the session, its prover memory, its fill queries)
│       │   ├── reap.py             # the reaper's re-check; the fill job record of an end with no check
│       ├── static/admin.html       # admin console
│       └── errors.py               # custom exceptions & HTTP status mapping
├── tests/                          # unit tests (no Isabelle needed) — see "Testing instructions"
├── deploy/                         # Dockerfile, setup.sh, turnkey-image scripts, monitoring/
├── examples/                       # demo.ipynb (HTTP client + both MCP servers), figs/, heap_demo_project/, demo .thy files
├── docs/                           # DESIGN_CHOICES.md, ISSUES.md (bug + work log), devnote.md → experiments/
├── archive/                        # frozen material: rc0-image/ (how the RC0 image was built)
├── docker-compose.yml              # stays at the root (build context .; dockerfile deploy/Dockerfile)
└── claude-work/                    # per-task implementation artifacts (gitignored)
```

The former top-level `mcp_lsp_server/` / `mcp_stepwise_server/` shim packages were removed on 2026-10-05; launch commands are `python -m mcp_servers.stepwise.app` / `python -m mcp_servers.lsp.app`.

## Runtime architecture

- **FastAPI lifespan** (`server/app/main.py`) constructs `SessionManager`, warms `ISABELLE_INITIAL_SESSIONS` sessions, starts the background cleanup task, and registers Prometheus pool gauges. An HTTP middleware attaches a request id (`X-Request-ID` header or generated) to the logging context and logs request start/finish.
- **Session pool** (`sessions/session_manager.py`) keeps warm Isabelle sessions in an `OrderedDict` LRU. Each session wraps a `ThreadedBackend`, which serialises all Py4J calls on a single worker thread. The cleanup sweep (`Sweep.cleanup_once()`, `sessions/sweep.py`) runs every blocking step in `asyncio.to_thread`; `/` and `/readyz` probe the gateway off the loop (Bug 16).
- **Gateway** (`server/app/gateway/repl_backend_gateway.py`) spawns one shared Scala JVM via `isabelle scala` and calls the tagged factory on `repl.ReplBackendGateway`; JVM stdout/stderr go to `logs/gateway-jvm.log`, Py4J reads are bounded by `ISABELLE_PY4J_READ_TIMEOUT` (900 s), backend creation by `ISABELLE_TIMEOUT_SESSION_CREATE` (600 s).
- **Gateway recovery**: if the shared JVM dies or wedges (Bug 9 `Event_Timer` detection), `SessionManager` rebuilds the gateway on the next request; `GET /readyz` returns 503 meanwhile.
- **Lease model**: clients acquire a session with a `lease_id` (`X-Lease-Id` header). A session has at most one lease, held by one client (a second acquire is refused); releasing it returns the session to the pool. Abandoned leased sessions are force-closed after `ISABELLE_MAX_LEASE_AGE`. Lease ids are never published (Bug 10); the admin listing is behind `X-Admin-Token`.
- **Memory gate**: every memory design, with its rule and its reason, is in `docs/MEMORY.md` (the single source; design (B) of the memory round, 2026-11-25, code in `server/app/memory/`). In short: `MemoryMonitor` reads cgroup memory (minus reclaimable `inactive_file`); each prover's heap comes from Isabelle's statistics stream (Scala `memory/heap_watch.scala`) and its RSS by the pid asked once at its start (psutil); a create or a build is admitted on a fresh reading alone (no size estimates), creates run one at a time, the pool is by count; one relief procedure (`memory/memory_plan.py`) closes idle unleased sessions one at a time, largest first, a reading after each, for a refused create and for the sweep at critical; a memory error answers its own call only (503 `memory_pressure`, no suspension); no GC is ever requested; a refusal is not retried (owner, 2026-11-20: the caller decides, `retry: unknown`).
- **Wall budgets (Bug 15)**: the request `timeout` on `POST .../commands`, `verify_chunk`, `diagnostic` is a JVM wall budget — an expired command is **rolled back** and reported `success=false` with a timeout error; it never keeps running. Read-only queries (goals/facts/state) are overlay queries with their own budgets (`ISABELLE_REPL_*_TIMEOUT`) and never wait on a running command. The Python-side future timeout is request timeout + `ISABELLE_TIMEOUT_BACKEND_GRACE`.
- **Sledgehammer**: a PIDE overlay on the current goal (`isabelle_pool_server_sledgehammer` Query_Operation); the sledgehammer slots (`automation/sledgehammer_slots.py`) cap in-flight sledgehammers to a fixed `ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER` to avoid OOM-killing the gateway (Bug 6), and start no new solver while a fresh reading says critical. The overlay budget is the ATP timeout plus a grace of half the timeout, 30 s at least (`Backend_Probes.sledgehammer_grace_ms`, `core/budgets.py`); a budget expiry answers 504 `BackendTimeout` with the budget named, not a generic 500 (2026-11-09).
- **fill_sorries, staged** (2026-11-10, `fill/fill_stages.py`): per sorry, try0 (`isabelle_pool_server_fill_probe` also reports the goal, its conclusion shape and the `intro` leaf count) -> nitpick when try0 fails (a genuine counterexample makes the row `false`) -> sledgehammer per subgoal -> one `isar_proofs = true` retry when a proof did not reconstruct -> intro-split into `apply (intro conjI impI allI ballI iffI)` + `subgoal sorry` x K + `done` with a second pass on the leaves (reverted when none proved); `parallel` sibling sessions with the same imports share the targets, bounded by the slots.
- **Big-step verification**: `BuildVerifier` writes the theory into a temporary folder and runs Isabelle's `process_theories` on it (the component's `isabelle ips_process_theories`: the theory as Isabelle's private `Draft` session, no ROOT, no build database left); results are cached by SHA256. Endpoint `POST /api/v1/sessions/bigstep` (lease-free).
- **Heap pool** (`heaps/heap_pool.py`, routes `heaps.py`): verified per-project heaps built with Isabelle's `build -b` (the component's `isabelle ips_build_heap`; launcher from `ISABELLE_HOME`, else `/opt/isabelle`), stale when Isabelle's own `build -n` of the session says so at a session start (`check_stale`; a project without its own ROOT also has its written ROOT compared), task-group tenancy, destructive endpoints admin-token gated (Bug 13). Its `STATE_DIR` / `ALLOWED_ROOTS` defaults are container paths — native installs override them (README B7).
- **Checkpoints**: issued ids only; an unknown/invalidated id fails all-or-nothing (Bug 22).

## Important environment variables

Every setting is declared once, in a pydantic-settings model: the server's in `server/app/core/config.py` (`Server`, `Heap`, `Repl`, `Memory`, `Timeouts`, `Logging`; `Gateway` for the settings only the Scala gateway reads, such as `ISABELLE_PARALLEL_PROOFS` and `ISABELLE_SESSION_THREADS`; `Isabelle` for `ISABELLE_HOME` and `ISABELLE_HEAPS`), the MCP servers' in `mcp_servers/stepwise/config.py` (prefix `ISABELLE_MCP_`, HTTP port 8848; `..._GYM_URL` is still read when `..._SERVER_URL` is unset) and `mcp_servers/lsp/config.py` (prefix `ISABELLE_MCP_LSP_`, port 8849). Each field names its variable and describes itself; `.env.example` lists every setting with its description and default, generated from the models — read it there, not here. Code defaults; `.env.example` is tuned smaller for one deployment (e.g. `ISABELLE_POOL_SIZE=3`).

The rules, checked when the server (or an MCP server) starts: a boolean is pydantic's (`1`/`true`/`yes`/`on`/`t`/`y` or `0`/`false`/`no`/`off`/`f`/`n`, any case); a number is pydantic's; a setting the Scala gateway also reads takes the gateway's spelling (digits for a whole number); a path is not empty; a heap root is absolute. A bad value stops the start with an error that names the setting, its value and what it accepts. A misspelt name is ignored (a known limit). The evaluation repository's MCP-comparison harness additionally uses `DEEPSEEK_API_KEY` or `KIMI_API_KEY` and, for the AutoCorrode I/Q runner, `IQ_AUTH_TOKEN` / `IQ_MCP_ALLOWED_ROOTS`.

## Code style guidelines

- **Python formatting**: `ruff format`, line length 100. **Imports**: ruff's import order (`I`; first-party `server`, `client`, `mcp_servers`, `deploy`, `tests`).
- **Type checking**: `mypy` from the repository root (`[tool.mypy]`: `server`, `client` and `mcp_servers`, `strict`, `import-untyped` disabled, Python 3.11). **Linting**: `ruff check` (`[tool.ruff.lint] select` in `pyproject.toml`) and `pylint`; pylint's disabled globally: `import-error`, `line-too-long`.
- **Scala formatting**: `scalafmt` 3.8.3, Scala 3 dialect, max column 100.
- Most server files start with `from __future__ import annotations`.
- Use the logging helpers in `server/app/core/logging.py` and the `logging_context(session_id=..., field=...)` context manager for structured logs.
- A new setting is a field of a settings model (`server/app/core/config.py`, or the MCP server's `config.py`) with its variable (`validation_alias`) and a `description`; then run `python -m deploy.env_example` to regenerate `.env.example`. No module reads a setting with `os.getenv` (`tests/core/test_settings.py`).
- Code organisation (owner, 2026-11-25): no line cap, but a huge file is bad practice. Organise by function (one package or Scala folder per component), split by function, never by size; composition, not mixins; no re-export shims; history in `docs/ISSUES.md`, not in comments; reuse maintained work before building. The rules in full: CLAUDE.md, "Code organisation".

## Testing instructions

`tests/` holds about 2800 unit tests, all runnable **without an Isabelle backend** (they stub the backend, the gateway subprocess, or the HTTP transport), organised by component; each file is named by the rule it tests (`docs/MOVED_PATHS.md` maps the files of before round 8 to these). Run from the repo root:

```bash
pytest                                   # host: conda run -n IsabelleGym pytest; container: docker exec isabelle-pool-server pytest
pytest tests/memory -q                   # one component
pytest tests/mcp/lsp/test_lsp_pool.py -q # one module
```

| Folder | Holds |
|---|---|
| `tests/<component>/` | The tests of `server/app/<component>/`: `api`, `automation`, `bigstep`, `core`, `fill`, `gateway`, `heaps`, `memory`, `sessions`, `smallstep`, `sorry_check`, `strict`. |
| `tests/mcp/{common,lsp,stepwise}/`, `tests/client/` | The MCP servers' tests (their stdio children beside the tests that start them) and the client's. |
| `tests/repo/` | The repository's own gates: dependency rules, import layers, finding IDs, the guard ratchet, the mixin gate, the caller contract, the docs and `.env.example` gates, the removal gate, the ML files, the host Protocols (the pool's and the shared fakes'). |
| `tests/fakes/` | The shared fakes: the hosts the components read (`hosts.py`, each checked against its Protocol), a session's prover memory, the prover world, the header read, the process table. |
| `tests/live/`, `tests/ml_harness/`, `tests/fixtures/` | The opt-in live layer, the sorry check's ML harness, the recorded fixtures. |

Shared fixtures are in `tests/conftest.py`.

Live smoke scripts against a running server live under `claude-work/<task>/` (gitignored) and are not collected. For Scala changes, `isabelle scala_build` is the compile check (it is also what the gateway start runs implicitly).

Static checks:

```bash
ruff format
ruff check
mypy | mypy-baseline filter   # mypy against its baseline, mypy-baseline.txt (may only shrink)
pylint server client mcp_servers
```

CI (`.github/workflows/ci.yml`, every push and pull request, Python 3.11 and 3.12 on `ubuntu-latest`) installs the lock (`pip install -r pylock.dev.toml`, then `pip install --no-deps -e . -e ./client`) and runs `python -m pytest -q -p no:cacheprovider --ignore=tests/live`, `lint-imports`, `ruff format --check`, `ruff check` and `mypy | mypy-baseline filter`; no Isabelle, no Docker, no secrets. `.pre-commit-config.yaml` holds the fast checks (`lint-imports`, the type check, `tests/repo/`, ruff's `ruff-check` and `ruff-format`, the YAML, TOML, merge-conflict, large-file, trailing-whitespace and end-of-file checks of `pre-commit-hooks`; `ruff-format` and the two whitespace hooks rewrite a file they find wrong), run in the dev install:

```bash
pre-commit install            # once per clone
pre-commit run --all-files    # the whole tree
```

**The lock and releases.** `uv.lock` resolves every dependency of `pyproject.toml` (runtime, `mcp`, `dev`) with hashes for Linux x86_64 and aarch64; `pylock.toml` (runtime + `mcp`, the image) and `pylock.dev.toml` (+ `dev`, CI) are its PEP 751 exports, installed by plain pip 26.3. `python -m deploy.lock` regenerates all three from `pyproject.toml` (`--upgrade` for newest versions, `--check` for the test's check); never edit them by hand. The version has one source, `pyproject.toml`'s `version` (`python -m deploy.version` copies it into `client/pyproject.toml`). A release: date its `CHANGELOG.md` section (`## [X.Y.Z] - YYYY-MM-DD`, with its compare link), set the version and run `python -m deploy.version`, commit, `git tag vX.Y.Z`, push the tag; `.github/workflows/release.yml` then creates the GitHub Release with that section as its notes (CLAUDE.md, "Releases").

## Evaluation / benchmarking workflow

In the evaluation repository (its `README.md`: the setup with this repository's client, the
`IPS_CHECKOUT` setting, the benchmark scripts, the MCP comparison, memory scaling, training
metrics). The experiment write-ups stay here: `docs/experiments/*.md`, indexed by `docs/devnote.md`.

## Deployment notes

- The image is large because it bundles Isabelle (which bundles its own JDK). Keep it lean: no heavy ML frameworks in the runtime deps of `pyproject.toml` unless required (the image installs only those plus the `mcp` extra).
- The Dockerfile builds from `python:3.12-slim` pinned by its digest (the comment says how to update it), installs the Python packages from `pylock.toml`, and downloads the Isabelle tarball for the build architecture (x86-64 or ARM), falling back across mirrors and abandoning any mirror under 1 MB/s; the tarball must have the SHA-256 Isabelle publishes (`deploy/isabelle_checksums.txt`), else the build stops. Do not pin `platform: linux/amd64` in compose.
- The container entrypoint **starts the server** (`exec python -m server.app.main`) after re-registering components and writing the ML heap cap; `docker compose logs -f isabelle-pool-server` is the live log.
- `mem_limit: 14g` must stay below the Docker VM's own memory or the cgroup gate goes blind; on smaller machines lower it **and** `ISABELLE_POOL_SIZE`.
- Logs rotate by size (`ISABELLE_SERVER_MAX_LOG_SIZE_BYTES`, default 10 MB, 5 backups) in `logs/server.log`.
- **JVM observability (Bug 11):** `ISABELLE_SCALA_JAVA_OPTIONS` in `.env` is **dead config** — nothing in the Isabelle toolchain consumes it, and neither `JAVA_TOOL_OPTIONS` (filtered) nor env-set `ISABELLE_TOOL_JAVA_OPTIONS` (clobbered by settings evaluation) reaches the JVM. The only reliable channel for JVM/ML options is the Isabelle user settings file (`$ISABELLE_HOME_USER/etc/settings`), which the entrypoint manages: it writes the `ML_OPTIONS` heap cap and an `-Xlog:gc*` line producing per-PID rotated GC logs at `logs/isabelle-jvm-gc-<pid>.log`; JVM stdout/stderr land in `logs/gateway-jvm.log`. The gateway JVM runs ZGC with `-Xmx4g` (launcher defaults).
- **ML heap cap:** the entrypoint writes `ML_OPTIONS="--minheap 500 --enablegcsharing --maxheap $ISABELLE_ML_MAXHEAP_MB"` (default 9216) into `/root/.isabelle/etc/settings`, so every poly process (sessions and `isabelle build` children) fails cleanly instead of OOM-killing the cgroup. It must live in the user settings file (the polyml component's `etc/settings` forces `ML_OPTIONS=""`), and it is a full replacement of the platform default, so the defaults are restated. Builds pick it up immediately; running gateway JVMs only after a restart.
- **Turnkey image:** `./deploy/export_turnkey.sh [tag] [--save]` builds it from the running container (docs/INSTALL_MANUAL.md A6); `archive/rc0-image/` holds the RC0-era recipe and runbook.

## Security considerations

- **No authentication/authorisation** is implemented. Do not expose the server directly to untrusted networks; run it behind a firewall / SSH tunnel or a reverse proxy.
- **Leases are the only ownership proof** on mutation paths — and they are never published: the public pool listing (`GET /api/v1/sessions`) carries no `lease_id` fields (Bug 10). The full listing lives behind `GET /api/v1/admin/sessions`, gated by `X-Admin-Token` against `ISABELLE_ADMIN_TOKEN` (empty = disabled; this is the server's only credential, opt-in). Every DELETE is audit-logged and counted (`isabelle_pool_server_sessions_force_closed_total`).
- **CORS** admits only the origins in `ISABELLE_CORS_ORIGINS`, none by default (SRV-32); the TCP bind defaults to `127.0.0.1`, and `ISABELLE_SERVER_UDS` serves the API on a Unix socket whose directory admits only its group instead (`docs/INSTALL_MANUAL.md` B9).
- **Code execution in client text (Bug 12).** Every endpoint that hands client Isar to the prover — `POST .../commands`, `.../verify_chunk`, `PUT .../document`, the lease-free `POST /api/v1/sessions/bigstep`, `POST .../fill_sorries` (its `text` was unguarded until 2026-10-27), and heap-pool project sources — runs `server/app/strict/input_guards.reject_code_execution`, which in the strict mode (`ISABELLE_ALLOW_ML_COMMANDS=false`; permissive is the default) rejects `ML*`, `SML_*`, `setup`/`*_setup`, `declaration`, `oracle`, translation hooks, `*_file`, `compile_generated_files` with HTTP 422 (comments and string/cartouche bodies are ignored first, so prose mentioning ML passes). The denylist is shared with `diagnostic_guard.py` (which additionally allowlists the leading keyword for `/diagnostic`). Policy switch: `ISABELLE_ALLOW_ML_COMMANDS` (default true, permissive, since 2026-11-16, owner MD0) — with it true **any client can execute arbitrary code in the container**; the MCP tools go through the same endpoints, so the guard covers them too. Theory and import names quoted into generated headers are validated (`validate_import_names`, Bug 23) so a name containing `"` cannot inject commands.
- **Heap pool inputs (Bug 13).** `task_group`, `session_name`, image `session`/`platform` must match `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`; `project` must resolve under `ISABELLE_HEAP_POOL_ALLOWED_ROOTS` (default `/app:/root/.isabelle`); manifest and image paths are containment-checked before write/delete; project theories are scanned for code-executing commands before `isabelle build`. The destructive heap endpoints require `X-Admin-Token`; `POST /api/v1/heaps/build` stays open (owner decision) but is path-restricted.
- **The admin console (tracker SEC-1, fixed 2026-11-16, Bug 51):** `GET /admin` no longer carries `ISABELLE_ADMIN_TOKEN`; the console asks for the token and keeps it in the tab's sessionStorage. The page itself is unauthenticated, so keep the port on the trusted network; a real admin login is future work.
- **Sledgehammer and big-step builds** can spawn external ATP provers and consume large amounts of memory/CPU. The sledgehammer slots and the cgroup memory gate limit abuse (`BuildVerifier` is *not* wired to the memory gate; the per-process `ML_OPTIONS --maxheap` cap is the only bound on builds), but resource exhaustion is still possible from trusted clients.
- **MCP servers** run with the privileges of the user invoking them and have access to the underlying Isabelle session. Treat MCP connections as trusted; the streamable-HTTP transports bind 127.0.0.1 by default.
- `.env` is not tracked; `.env.example` is. A checkout from before the evaluation moved may still hold `evaluation/MCP-comparison/{deepseek_api,iq_token}.txt` (eval credentials; `evaluation/` is ignored) — never commit them or reuse them as real credentials.

## Where to find more information

- Human-facing docs: `README.md` (install, MCP wiring), `CLAUDE.md` (architecture walkthrough, env reference, troubleshooting).
- Architecture rationale: `docs/DESIGN_CHOICES.md`.
- Known issues, fixes, tracker, dated work log: `docs/ISSUES.md`.
- Experiment logs: `docs/devnote.md` → `docs/experiments/`.
- API reference: live at `/openapi.json` (Swagger UI at `/docs`).
- MCP usage: `mcp_servers/stepwise/README.md` (chunk-centric) and `mcp_servers/lsp/README.md` (file-sync).
- Cross-MCP comparison harness: the evaluation repository's `evaluation/MCP-comparison/README.md`.
- Per-task implementation artifacts: `claude-work/<task>/NOTES.md` (or `FINDINGS.md` for research tasks; gitignored, local only).
