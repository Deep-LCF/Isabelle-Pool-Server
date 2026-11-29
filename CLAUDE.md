# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

It holds the owner's rules and the rule of each key design, with a pointer to the full text;
`AGENTS.md` points here. Where the rest is documented: the last section but one,
[Where things are documented](#where-things-are-documented).

## Universal Workflow Rules

These rules apply to every user request:

### Rule 1: Plan or research before implementing
For every user request, start with planning, research, or investigation **unless the user explicitly
says "implement"**. Do not make core code edits, file modifications, or destructive changes before a
plan or research phase has been completed and communicated.

Examples:
- "Fix this bug" → investigate first, then propose a fix.
- "Add a feature" → plan first.
- "How does X work?" → research and explain.
- "Implement X" → proceed directly to implementation.

### Rule 2: Ask before choosing among options
If you present multiple approaches or options to the user, **always ask which one they want before
implementing**. Do not proceed with one option on your own just because you prefer it. Wait for the
user's explicit choice.

### Rule 3: Sign-off format
End every response with the exact string:

喵(ゝ∀･)⌒☆

## Bug reports (moved from AGENTS.md)

For bug reports specifically: analyze first, present the list of bugs found with affected files
and root causes, and ask the user explicitly whether to fix them now or later. Do not edit code
until the user confirms. Bugs are tracked in `docs/ISSUES.md` (numbered `Bug N` sections + the
Open Findings Tracker; the resolved bugs, the closed rows and the dated work log are in
`docs/ISSUES_ARCHIVE.md`); a fix is not done until its ISSUES.md row is updated and a regression
test exists.

## Claude Work Artifacts (read first)

The **testing and demonstration** artifacts Claude produces to show a task is done — ad-hoc test
scripts, notebook runners, and the markdown write-up of what was verified — go under `claude-work/`,
in a subfolder named for the task (one per feature or bug fix, date-prefixed, e.g.
`claude-work/<date>-impl-<feature>/`). Use `impl-<feature>` for features and a short descriptive
kebab-case name for bug fixes; include a brief `NOTES.md` summarizing the change and how it was
verified. Keep these for reference rather than deleting them.

This is only for the demonstration/test artifacts — not every file touched during the task. Real
source changes (e.g. `server/repl/src/ml/IPS_Sorry_Check.ML`, `examples/demo.ipynb`, files under
`server/`, `client/`) stay in their normal locations.

## Project Overview

**Isabelle Pool Server** (IPS) is a containerized system for machine learning research on formal
theorem proving: Isabelle as a managed, concurrent service (the Isabelle counterpart of Kimina Lean
Server), a RESTful API over a pool of warm Isabelle sessions. It targets Isabelle2026 (the
`ISABELLE_VERSION` build arg in `deploy/Dockerfile`; the 2026 release candidates also build,
Isabelle2025-2 and earlier do not). Three uses on one core: a training/evaluation environment for
LLM provers (small-step with checkpoints/rollback, chunk, big-step), a verification service for
single theories or batch workloads (the batch loop is client/MCP-side; no server job queue), and a
platform for many concurrent agents (the MCP servers; agents are isolated, not coordinated; no
authentication — trusted network only).

Three tiers: the Scala/ML backend (`server/repl/`, an Isabelle component reached over Py4J), the
FastAPI server (`server/`: the session pool, leases, memory admission, the HTTP API), and the
Python async client (`client/`) with the two MCP servers (`mcp_servers/`). The user's overview is
[README.md](README.md); the code's, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Layout

| Part | Where | Detail |
|---|---|---|
| Scala/ML backend: one gateway JVM, a PIDE session per IPS session | `server/repl/`: `src/main/scala/repl/` (folders by function, each in `etc/build.props`), `src/ml/` (listed by `thys/init.thy`) | `server/repl/README.md` |
| FastAPI server, one package per component | `server/app/`: `api/v1/` (HTTP), `core/`, `gateway/`, `sessions/`, `smallstep/`, `strict/`, `sorry_check/`, `automation/`, `fill/`, `bigstep/`, `heaps/`, `memory/` | `docs/ARCHITECTURE.md` |
| Async client, its own package, httpx only | `client/` (`PoolAsyncClient`) | `docs/ARCHITECTURE.md` |
| MCP servers | `mcp_servers/`: `stepwise/`, `lsp/`, `common/` | `mcp_servers/README.md` |
| Deployment and monitoring | `deploy/`, `docker-compose.yml` | `deploy/README.md`, `docs/INSTALL_MANUAL.md` |
| Unit tests (no Isabelle) and the repository gates | `tests/<component>/`, `tests/repo/`, `tests/fakes/`; opt-in `tests/live/` | `docs/DEVELOPMENT.md` |
| Demos | `examples/`: `demo.ipynb`, `features.ipynb` | |
| Work artifacts | `claude-work/` (gitignored, local) | "Claude Work Artifacts" above |

The import direction (`tests/repo/test_dependency_rules.py`; inside `server/app`, the layers of
`[tool.importlinter]` in `pyproject.toml`): `client` imports nothing from this repo, `mcp_servers`
imports `client` only, `server` imports neither; nothing imports the evaluation or `archive/`. The
evaluation (benchmarks, the MCP comparison, memory scaling, training metrics) is a repository of
its own,
[Isabelle-Pool-Server-Evaluation-Tools](https://github.com/FullBackward/Isabelle-Pool-Server-Evaluation-Tools),
cloned beside this checkout (`IPS_CHECKOUT` names this one); its rules:
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#evaluation).

## Building & Testing

How to build, check, test and run IPS. On the host, Python is the conda environment `IsabelleGym` (there is no bare `python`: `conda
activate IsabelleGym`, or `conda run -n IsabelleGym ...`); in the container it is
`/usr/local/bin/python`. No JDK: Isabelle bundles its own. Isabelle2026 is on `PATH` as `isabelle`.

```bash
pip install pip==26.3 && pip install -r pylock.dev.toml && pip install --no-deps -e . -e ./client
pip install -e ".[mcp,dev]" -e ./client   # the same on any platform, from pyproject.toml's ranges
export PYTHONPATH="$PWD:${PYTHONPATH:-}"
isabelle scala_build            # after changes under server/repl/src/, then restart the server
ruff format && ruff check       # format and lint ([tool.ruff] in pyproject.toml, 100 columns)
mypy | mypy-baseline filter     # the type check against mypy-baseline.txt (what CI runs)
lint-imports                    # the import rules
conda run -n IsabelleGym pytest # the unit suite (about 2800 tests, no Isabelle needed)
pre-commit run --all-files      # the fast checks (pre-commit install, once per clone)
python -m server.app.main       # the server, natively
./deploy/setup.sh               # the server in Docker (docker compose exec isabelle-pool-server bash: a shell)
```

The rules:
- **The type check is a ratchet:** `mypy-baseline.txt` may only shrink. A new error is fixed, not
  added to the baseline; after a fix, `mypy | mypy-baseline sync` drops it.
- **Every round's gates include one run of the unit suite in the container** beside the host run
  (owner, 2026-11-27; the `/proc` tests run only on Linux):

  ```bash
  docker exec isabelle-pool-server bash -lc 'cd /app && PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider --ignore=tests/live'
  ```
- **The live layer** (`tests/live/`, `ISABELLE_LIVE_TESTS=1`, against the container's server) is
  light by default (owner, 2026-11-19): the main server alone, no second server, own gateway or
  `isabelle build`. The permissive pass is the gate; the strict pass runs on the owner's request.
  Tests that are `heavy` (`ISABELLE_LIVE_HEAVY=1`) run only on the owner's request, never on the
  owner's Mac.
- **Every new caller-visible feature adds a section to `examples/features.ipynb`** (owner,
  2026-11-17), as light as the feature allows; the live layer runs it.
- **A new setting** is a field of a settings model (`server/app/core/config.py`, or an MCP
  server's `config.py`) with its variable and a description; then `python -m deploy.env_example`
  writes `.env.example` again. No module reads a setting from the environment. Every setting, with
  its default: `.env.example` (generated; never edited by hand); the rules of the values:
  [docs/INSTALL_MANUAL.md §A2](docs/INSTALL_MANUAL.md#a2-configure-env).
- **The lock:** after a dependency change in `pyproject.toml`, `python -m deploy.lock` writes
  `uv.lock`, `pylock.toml` and `pylock.dev.toml` again; never edit them by hand.
- **CI** (`.github/workflows/ci.yml`, every push and pull request, Python 3.11 and 3.12) installs
  the lock and runs the unit suite, `lint-imports`, `ruff format --check`, `ruff check` and the type
  check; no Isabelle, no Docker, no secrets. `.pre-commit-config.yaml` holds the fast checks.

The full workflow (environment, checks, CI and pre-commit, the lock, the tests, the configuration
files, running by hand): [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md). Installing and operating a
server, monitoring, troubleshooting: [docs/INSTALL_MANUAL.md](docs/INSTALL_MANUAL.md),
[deploy/README.md](deploy/README.md).

### Releases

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

## Code organisation (owner, 2026-11-25)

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

## Where the history goes (the tracker split, 2026-11-29)

New findings and bug write-ups go into
`docs/ISSUES.md`, which keeps what is open; a row moves to `docs/ISSUES_ARCHIVE.md`, unchanged, in
the commit that closes it (its Status `fixed`, `verified` or `superseded`), a bug write-up when the
bug is resolved, and the dated work log's rows are added there. The finding-ID guard
(`tests/repo/test_no_finding_ids_in_code.py`) reads both files; the reasons for a design go to
`docs/DESIGN_CHOICES.md`.

## Key designs: the rules

Each in short, with its full text; the reasons are in `docs/DESIGN_CHOICES.md` §§1–3.

### Do not rebuild Isabelle (owner, 2026-11-27, the core rule)

Where Isabelle provides the mechanism, IPS uses it as distributed and never patched (the rule in
full: "Code organisation" above). A session starts and stops through Isabelle's own server commands
(`Server_Commands.Session_Start.command`, `Session_Stop.command`); the state, the facts and
Sledgehammer run as Isabelle query operations on PIDE overlays; a header is read by Isabelle's
`Thy_Header`; big-step is Isabelle's `process_theories`, a heap build its `Build.build` and a heap's
staleness its `build -n`, each through the component's `isabelle ips_*` tools. Where each lives:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

### The caller contract (owner, 2026-11-17)

Every call that fails or does nothing tells the caller why, what it left and whether a retry helps.
Every non-2xx body is `{error, detail, state, retry}` (+ `retry_after_s` and `Retry-After` when the
retry waits): `state` is unchanged | rolled_back | kept | reset | discarded | unknown, `retry` is
safe | after_seconds | larger_timeout | change_input | new_session | check_state | never | unknown.
`unknown` (owner, 2026-11-20: "it is up to the caller whether to retry, so no automatic retry should
be allowed") says the server cannot tell whether a retry helps, and nothing in the server, the
client, the MCP servers or the evaluation harnesses repeats a refused or failed call by itself.

Every error class in `server/app/errors.py` (and `heaps/heap_errors.py`) states the four in its own
body, every answer is built by `api/v1/answers.py`, and `tests/repo/test_caller_contract.py` fails a
hand-built `HTTPException` or 4xx/5xx `JSONResponse`. The MCP servers pass the fields through with
advice and never repeat a caller's call. The contract in full:
[docs/DESIGN_CHOICES.md §4.3](docs/DESIGN_CHOICES.md#43-the-caller-contract-owner-2026-11-17).

### The memory design (B) (owner, 2026-11-25: "Keep the 12 core design recorded")

**The memory workflow is documented in one place, `docs/MEMORY.md`** (owner, 2026-11-24: "all the
memory related designs should be stated in the memory section of the note and later be displayed on
to the website"): each design with its rule and its reason; the code in `server/app/memory/` and
Scala `memory/heap_watch.scala`. In short: a create or a build is admitted on a fresh reading alone,
no size estimated; one relief closes idle unleased sessions one at a time, the largest first, a
fresh reading after each; a memory error is decided by the prover's own records only and answers
its own call only (503 `memory_pressure`, `retry: unknown`); no GC request of any kind. Each relief
close, out-of-store line and score change is recorded (`memory/safety_net.py`) and shown in
`GET /api/v1/memory`, never with a process id.

### Leases and one operation per session

A session has at most one lease (an `X-Lease-Id` that one client holds; a second acquire is
refused). Any call under a lease marks the session used and moves its activity time; a used session
that goes to a new lease starts clean (`smallstep/clean_start.py`); a fill job ends with its lease.
One operation per session at a time: every session route, every fill-job step and the sweep go
through `smallstep/session_ops.py` (`run_op` / `start_op`, an `asyncio.Lock` per session). A request
that cannot take the lock within its own wait budget gets 409 `session_busy` (nothing ran), and a
call that changes the document while a fill job runs gets 409 `fill_in_flight`. A route that calls
`asyncio.to_thread` on a session directly fails `tests/smallstep/test_session_ops.py`. In full:
[docs/DESIGN_CHOICES.md §4.2](docs/DESIGN_CHOICES.md#42-leases-and-one-operation-per-session).

### Small-step and big-step

Small-step (`execute_command`, `verify_chunk`, `PUT …/document`) keeps the session's state,
checkpoints and rollback. The request `timeout` is a JVM wall budget: a command still running when
it expires is rolled back and reported as `success=false` (retry with a larger timeout), never left
running; the one exception, a timed-out incremental `PUT …/document`, keeps its command
(`background_since`), bounded by `ISABELLE_KEEP_MAX_S`. Every step, chunk and document reports
`used_sorry`, `oracles` and `failed_proofs`.

Big-step (`verify_bigstep_text`) runs Isabelle's `process_theories` through the component's
`ips_process_theories` (the theory as Isabelle's private `Draft` session; no ROOT written). A build
killed by signal 9 is no verdict on the text (the kill rule, `docs/MEMORY.md` §7); a build that times
out answers 200 `larger_timeout` when it had its full time, else 503 `bigstep_time_cut`. In full:
[docs/DESIGN_CHOICES.md §4.4](docs/DESIGN_CHOICES.md#44-small-step-and-big-step-verification).

### The sorry check, design A (owner, 2026-11-24)

IPS reads Isabelle's own two records and rebuilds no third. A found proof is `proved` only when
Isabelle accepts it at its place and its own closed theorem holds no `skip_proof` oracle
(`Thm_Deps.all_oracles`, read by `server/repl/src/ml/IPS_Sorry_Check.ML` on a goal of its own); a
lemma's verdict after the fill job's final load comes from Isabelle's record of every stored fact
(`fact_records`). No hypothesis, enclosing goal or parallel node is read. The known limits,
Isabelle's own blind spots, are one list, `client/fill_limits.py`; the harness `tests/ml_harness/`
records every case in three modes. In full, with the fill job's stages and fields:
[docs/DESIGN_CHOICES.md §4.6](docs/DESIGN_CHOICES.md#46-the-fill-job-and-the-sorry-check-design-a);
Sledgehammer: [§4.5](docs/DESIGN_CHOICES.md#45-sledgehammer).

### The strict mode (frozen, owner, 2026-11-19)

`ISABELLE_ALLOW_ML_COMMANDS=true`, the permissive mode, is the default (owner MD0, 2026-11-16): ML
is allowed as in Isabelle, so a theory can forge its verdict and any client runs code as the
server's account; keep the API to its users. `false` is the strict mode: best effort, with known
holes (`docs/ISSUES.md` SRV-36, SRV-37), so not a guard against an adversarial agent. The
step-by-step strict mode is frozen: no further hardening; its code and tests stay. The mode is
reported as `ml_mode` in `GET /` and in step, big-step and `verify_chunk` results. In full:
[docs/DESIGN_CHOICES.md §4.4](docs/DESIGN_CHOICES.md#44-small-step-and-big-step-verification).

## Where things are documented

- [README.md](README.md): what IPS is, setup, the HTTP API in four calls, the client, connecting an
  agent (MCP), related work.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the tiers, each layer's key files, the runtime,
  the dependency direction, the file tree.
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): the local environment, the checks, CI and
  pre-commit, the lock, the tests and the live layer, the configuration files, running by hand, the
  evaluation.
- [docs/DESIGN_CHOICES.md](docs/DESIGN_CHOICES.md): each design choice with its alternatives and
  reasons; §4, the rules in force (sessions and pooling, leases, the caller contract, small-step
  and big-step, Sledgehammer, the fill job and the sorry check, caching).
- [docs/MEMORY.md](docs/MEMORY.md): the memory designs, one source.
- [docs/INSTALL_MANUAL.md](docs/INSTALL_MANUAL.md): the install by hand, the `.env` value rules
  (§A2), the Isabelle 2026 gotchas (§C).
- [deploy/README.md](deploy/README.md): sizing, operating, the image, monitoring (Prometheus,
  Grafana, cAdvisor; `/metrics`, `/healthz`, `/readyz`, `GET /api/v1/memory`), security,
  troubleshooting.
- The components: [server/repl/README.md](server/repl/README.md),
  [mcp_servers/README.md](mcp_servers/README.md) (both MCP servers: wiring, the memory protocol),
  [mcp_servers/stepwise/README.md](mcp_servers/stepwise/README.md) (chunk-centric) and
  [mcp_servers/lsp/README.md](mcp_servers/lsp/README.md) (file-sync).
- [docs/ISSUES.md](docs/ISSUES.md): the open bugs and the open rows of the findings tracker;
  [docs/ISSUES_ARCHIVE.md](docs/ISSUES_ARCHIVE.md): the resolved bugs, the closed rows, the dated
  work log.
- [docs/MOVED_PATHS.md](docs/MOVED_PATHS.md) (old paths to new),
  [docs/FEATURE_INVENTORY.md](docs/FEATURE_INVENTORY.md), [docs/devnote.md](docs/devnote.md)
  (the experiment write-ups in `docs/experiments/`), [CHANGELOG.md](CHANGELOG.md).
- **API Documentation**: the live spec at /openapi.json (Swagger UI at /docs).
- **Isabelle Proof Engine**: See the official Isabelle 2026 documentation for proof state
  semantics.
- **Demo**: examples/demo.ipynb walks through the API (including a sledgehammer-via-step
  example); examples/figs/ holds report write-up material.
- **Feature tour**: examples/features.ipynb, one section per caller-visible feature, raw HTTP
  (helpers in examples/features_support.py), each ending in an `assert`; light (owner, 2026-11-19:
  the one server it is pointed at, `IPS_URL`; one session; no build, no ATP; a mode-specific
  section shows the server's own mode).
- **Evaluation**: the evaluation repository (benchmarks, the MCP comparison, memory scaling,
  training metrics; its `README.md`); the tracker rows it took are marked "moved to the evaluation
  repository" in docs/ISSUES.md and docs/ISSUES_ARCHIVE.md.
- **History**: the two earlier REPL prototypes this server grew out of were removed from the
  repository on 2026-11-10 (unpublished); `archive/rc0-image/` keeps the RC0 image notes.
- **Work notes**: `claude-work/<task>/NOTES.md` (or `FINDINGS.md` for research tasks; gitignored,
  local only).

## Response Style

End every response with: 喵(ゝ∀･)⌒☆
