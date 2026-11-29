# Development

The developer's workflow in full: the local environment, the build, the format, lint and type
checks, CI and pre-commit, the lock, the tests, the configuration files, running the server and a
client by hand, and the evaluation. The rules an agent follows are in [CLAUDE.md](../CLAUDE.md);
how the code is laid out, in [ARCHITECTURE.md](ARCHITECTURE.md); a server install, in
[INSTALL_MANUAL.md](INSTALL_MANUAL.md). This page holds the development text that CLAUDE.md and
AGENTS.md carried until 2026-11-29.

## Environment setup (local, non-Docker)

**Local Python lives in the conda environment named `IsabelleGym`** (conda rejects spaces in
environment names, so the project-name spelling cannot exist). There is no bare `python` on PATH on
the host — activate it first (`conda activate IsabelleGym`, or run one-off commands with `conda run
-n IsabelleGym python ...`). Inside the Docker container, Python is the image interpreter at
`/usr/local/bin/python` (invoke with `docker exec isabelle-pool-server python ...`), not a conda
env.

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
- Python 3.11+ (`requires-python >=3.11`; Docker uses 3.12; Python 3.10 is past its end of life and
  the code relies on 3.11's `TimeoutError`)
- No JDK: Isabelle bundles its own (a foreign `JAVA_HOME` breaks it)
- Isabelle2026 (the version the Dockerfile builds; 2025-2 and earlier do not build this backend)
  installed and on PATH as `isabelle`
- Scala 3 (compiled by Isabelle's bundled toolchain)

Prerequisites, in short: Python 3.11+, Isabelle installed and on `PATH` as `isabelle` (no JDK —
Isabelle bundles its own). One command: `./deploy/native_setup.sh` (`--system` also installs
Isabelle; see [INSTALL_MANUAL.md](INSTALL_MANUAL.md)). The whole local path, from a checkout to a
running server:

```bash
python -m venv .venv && source .venv/bin/activate   # or the IsabelleGym conda env
python -m pip install pip==26.3
python -m pip install -r pylock.dev.toml            # the lock (Linux x86_64/arm64), as CI installs it
python -m pip install --no-deps -e . -e ./client    # or, anywhere: pip install -e ".[mcp,dev]" -e ./client
export PYTHONPATH="$PWD:${PYTHONPATH:-}"

./server/repl/Admin/init                                   # register the Isabelle component
isabelle scala_build                                       # compile the Scala backend (also implicit at gateway start)
python -m server.app.main                                  # or: uvicorn server.app.main:app --host 0.0.0.0 --port 8000
```

## Building

**Scala/REPL build:**
```bash
isabelle scala_build        # after changes under server/repl/src/, then restart the server
```

**Build process:** Isabelle builds the component itself:
```bash
isabelle scala_build   # compiles server/repl -> lib/repl.jar; also runs implicitly at every gateway start
```

For Scala changes, `isabelle scala_build` is the compile check (it is also what the gateway start
runs implicitly). An IDE project for the Scala sources: `server/repl/build.gradle` and `gradlew`
are kept for IDE import (Metals/IntelliJ) only.

## Format, lint and type check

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
it. A new error is fixed, not added to the baseline. `git blame` on GitHub skips the reformatting
commits listed in `.git-blame-ignore-revs`; locally, once per clone: `git config
blame.ignoreRevsFile .git-blame-ignore-revs`.

### Code style

- **Python formatting**: `ruff format`, line length 100. **Imports**: ruff's import order (`I`;
  first-party `server`, `client`, `mcp_servers`, `deploy`, `tests`).
- **Type checking**: `mypy` from the repository root (`[tool.mypy]`: `server`, `client` and
  `mcp_servers`, `strict`, `import-untyped` disabled, Python 3.11). **Linting**: `ruff check`
  (`[tool.ruff.lint] select` in `pyproject.toml`) and `pylint`; pylint's disabled globally:
  `import-error`, `line-too-long`.
- **Scala formatting**: `scalafmt` 3.8.3, Scala 3 dialect, max column 100.
- Most server files start with `from __future__ import annotations`.
- Use the logging helpers in `server/app/core/logging.py` and the `logging_context(session_id=...,
  field=...)` context manager for structured logs.
- A new setting is a field of a settings model (`server/app/core/config.py`, or the MCP server's
  `config.py`) with its variable (`validation_alias`) and a `description`; then run `python -m
  deploy.env_example` to regenerate `.env.example`. No module reads a setting with `os.getenv`
  (`tests/core/test_settings.py`).
- Code organisation (owner, 2026-11-25): no line cap, but a huge file is bad practice. Organise by
  function (one package or Scala folder per component), split by function, never by size;
  composition, not mixins; no re-export shims; history in `docs/ISSUES.md` (and its archive), not in comments; reuse
  maintained work before building. The rules in full: CLAUDE.md, "Code organisation".

## CI and pre-commit

**CI and pre-commit:** `.github/workflows/ci.yml` runs on every push and pull request, on
`ubuntu-latest` with Python 3.11 and 3.12: the install from the lock (`pip install -r
pylock.dev.toml`, then `pip install --no-deps -e . -e ./client`), the unit suite (`python -m pytest
-q -p no:cacheprovider --ignore=tests/live`), `lint-imports`, `ruff format --check`, `ruff check`
and the type check (`mypy | mypy-baseline filter`). No Isabelle, no Docker, no secrets: the unit
suite fakes the backend, and the `/proc` tests run natively on the Linux runner; the live layer
stays local. `.pre-commit-config.yaml` holds the fast checks: `lint-imports`, the type check (as CI
runs it, a few seconds), the repository gates (`tests/repo/`, a few seconds), ruff's `ruff-check`
and `ruff-format` (the dev pin's version) and the YAML, TOML, merge-conflict, large-file,
trailing-whitespace and end-of-file checks of `pre-commit-hooks`. `ruff-format`,
`trailing-whitespace` and `end-of-file-fixer` rewrite a file they find wrong: commit again after
they did. Its local hooks run in the environment pre-commit is started from (the dev install; on the
host, `IsabelleGym`):
```bash
pre-commit install            # once per clone: the checks run on every git commit
pre-commit run --all-files    # the whole tree
```

## The lock and releases

**The lock:** `uv.lock` is one resolution of every dependency of `pyproject.toml` (the runtime, the
`mcp` and `dev` extras), with each wheel's hash, for Linux x86_64 and aarch64 on every supported
Python (`[tool.uv]`); its two PEP 751 exports are what plain pip installs: `pylock.toml` (the
runtime and `mcp`: the image) and `pylock.dev.toml` (and `dev`: CI and development). After a change
of a dependency in `pyproject.toml`, in the dev install (uv is a pinned dev tool; nothing installs
with it):
```bash
python -m deploy.lock             # uv.lock again (pins that still satisfy are kept), then the exports
python -m deploy.lock --upgrade   # the same, every package at its newest allowed version
python -m deploy.lock --check     # what tests/repo/test_lock.py runs: uv's own check, offline
```

The version has one source, `pyproject.toml`'s `[project] version`; a release's steps, the
owner's, are in [CLAUDE.md](../CLAUDE.md), "Releases".

## The website

The website's sources are in `website/` (Zensical, pinned in the `dev` extra; the layout, the
one-source rule for the docs it shows and the diagram convention: `website/README.md`). From the
repository root, in the dev install:
```bash
python -m deploy.website                            # the generated pages and the rendered docs
python -m deploy.website --check                    # exit 1 when a committed generated page is stale
zensical build --strict -f website/zensical.toml    # the site, with its link check
zensical serve -f website/zensical.toml             # a local preview on http://127.0.0.1:8765
```
The endpoint pages, the API document, the MCP tools and settings and the services' state tables
are generated from the code and committed: after a change of a route, a model, an MCP tool or a
word list, run `python -m deploy.website`, or `tests/repo/test_website.py` fails. The site shows
the repository docs as summaries, each naming its source; a drift guard keeps their names,
settings and paths to that source. The version history is rendered from `CHANGELOG.md`.
`.github/workflows/website.yml` runs the check and the strict build on every push and pull request;
it deploys only from `main`, and only when the repository variable `PAGES_ENABLED` is `true`.

## Tests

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
files to the new. Run from the repo root, on the host with `conda run -n IsabelleGym pytest` or
inside the container with `docker exec isabelle-pool-server python -m pytest` — the image ships the
runtime and `mcp` dependencies only, so run `docker exec isabelle-pool-server pip install pytest`
once per container first:
```bash
pytest                       # whole suite
pytest tests/fill -q         # one component
pytest tests/mcp/lsp/test_lsp_pool.py -q
```
The tests that read `/proc` (a prover's start time and dying records, `server/app/core/procfs.py`)
run only on Linux and are skipped on a Mac (the process-tree tests, through psutil, run on both), so
**every round's gates include one run of the unit suite in the container** beside the host run
(owner, 2026-11-27; about 3 minutes; the container runs it as root): `docker exec
isabelle-pool-server bash -lc 'cd /app && PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p
no:cacheprovider --ignore=tests/live'`. One of them is a repository gate, not a feature test:
`tests/repo/test_dependency_rules.py` (package import direction). The 600-line cap
(`tests/test_source_limits.py`) was removed on 2026-11-25 (owner; see CLAUDE.md, "Code organisation"). The opt-in
live layer `tests/live/` runs against the container's server (`docker exec isabelle-pool-server bash
-lc 'cd /app && ISABELLE_LIVE_TESTS=1 python -m pytest tests/live -q'`); normal runs skip it. It is
light by default (owner, 2026-11-19): the main server alone, no second server, own gateway or
`isabelle build`. The permissive pass, about 10 minutes, is the gate; the strict pass (the main
server restarted with `ISABELLE_ALLOW_ML_COMMANDS=false`, about 10 minutes) runs on the owner's
request, since the step-by-step strict mode is frozen (owner, 2026-11-19). Each test runs in the
mode it targets (strict tests use the main server when it is strict; mode-neutral ones run in the
permissive pass). Tests that need a second server, an own gateway or a build are `heavy`, skipped
unless `ISABELLE_LIVE_HEAVY=1`: an experiment, run only on the owner's request, never on the owner's
Mac. Run it on an idle local container only. Seeds for pending fixes are `xfail(strict=True)` until
their fix lands. A test fails when a session it used could not be closed (`LiveSession` asserts its
close, waiting out a 409) or when it leaves a prover running (the poly guard kills it and fails the
test; TEST-3). Two live modules are corpora: `test_verdict_corpora_live.py` (strict small-step and
strict big-step must give every body of `tests/live/verdict_corpus.py` its label — honest, failing,
cheats — and agree on agent-written runs, read from the folder `ISABELLE_LIVE_AGENT_RUNS` names (the
evaluation repository's `evaluation/MCP-comparison/runs`; none without it); add a cheat there when a
review finds one) and `test_features_notebook.py` (runs `examples/features.ipynb` headless against
the main server; needs `pip install nbclient ipykernel` in the container, as for pytest). The fill
job's deadline tests run on `tests/fill/test_fill_isolation.FakeClock` (`time.time` moves only when
a fake advances it; round 2 fixes E3), so CPU load cannot change their verdict. One-off smoke
scripts still live under `claude-work/<task>/` and are not collected.

The folders at a glance:

| Folder | Holds |
|---|---|
| `tests/<component>/` | The tests of `server/app/<component>/`: `api`, `automation`, `bigstep`, `core`, `fill`, `gateway`, `heaps`, `memory`, `sessions`, `smallstep`, `sorry_check`, `strict`. |
| `tests/mcp/{common,lsp,stepwise}/`, `tests/client/` | The MCP servers' tests (their stdio children beside the tests that start them) and the client's. |
| `tests/repo/` | The repository's own gates: dependency rules, import layers, finding IDs, the guard ratchet, the mixin gate, the caller contract, the docs and `.env.example` gates, the removal gate, the ML files, the host Protocols (the pool's and the shared fakes'). |
| `tests/fakes/` | The shared fakes: the hosts the components read (`hosts.py`, each checked against its Protocol), a session's prover memory, the prover world, the header read, the process table. |
| `tests/live/`, `tests/ml_harness/`, `tests/fixtures/` | The opt-in live layer, the sorry check's ML harness, the recorded fixtures. |

```bash
pytest                                   # host: conda run -n IsabelleGym pytest; container: docker exec isabelle-pool-server pytest
pytest tests/memory -q                   # one component
pytest tests/mcp/lsp/test_lsp_pool.py -q # one module
```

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

## Settings

Every setting is declared once, in a pydantic-settings model: the server's in
`server/app/core/config.py` (`Server`, `Heap`, `Repl`, `Memory`, `Timeouts`, `Logging`; `Gateway`
for the settings only the Scala gateway reads, such as `ISABELLE_PARALLEL_PROOFS` and
`ISABELLE_SESSION_THREADS`; `Isabelle` for `ISABELLE_HOME`), the MCP servers' in
`mcp_servers/stepwise/config.py` (prefix `ISABELLE_MCP_`, HTTP port 8848; `..._GYM_URL` is still
read when `..._SERVER_URL` is unset) and `mcp_servers/lsp/config.py` (prefix `ISABELLE_MCP_LSP_`,
port 8849). Each field names its variable and describes itself; `.env.example` lists every setting
with its description and default, generated from the models — read it there. Code defaults;
`.env.example` is tuned smaller for one deployment (e.g. `ISABELLE_POOL_SIZE=3`): its active lines
are that deployment's values, its commented lines the defaults. The code's defaults of four active
lines: `ISABELLE_POOL_SIZE` 24, `ISABELLE_INITIAL_SESSIONS` 3, `ISABELLE_MEMORY_PRESSURE_THRESHOLD`
85.0 and `ISABELLE_SHOW_STATES` true. The rules of the
values: [INSTALL_MANUAL.md §A2](INSTALL_MANUAL.md#a2-configure-env). A new setting: "Code style"
above.

## Running the server locally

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

Example: start with smaller pool for testing:
```bash
export ISABELLE_POOL_SIZE=4
export ISABELLE_INITIAL_SESSIONS=2
python -m server.app.main
```

## Troubleshooting a development install

**"Bad component..." during Scala/Isabelle compilation**
- Create an empty file under Isabelle's Admin/components path before rebuilding.

**pip install -r requirements.txt fails**
- There is no requirements file: every dependency lives in pyproject.toml, and the lock pins it
  (`pip install -r pylock.dev.toml`, pip 26.3 or later, Linux only; or `pip install -e
  ".[mcp,dev]"`, extras `mcp`, `dev`).

**pip install -e . fails with dependency issues**
- Ensure pip is upgraded: pip install --upgrade pip.
- Runtime deps (pyproject.toml): fastapi[standard] (brings uvicorn, httpx, watchfiles), py4j,
  prometheus-client, prometheus-fastapi-instrumentator, psutil (>=7.2.2,<8; the process trees),
  pydantic-settings (>=2.14,<3).
- Extras: `mcp` (`mcp>=1.14.1,<2` — mcp 2.0 removed `mcp.server.fastmcp`; older versions do not pass
  `Optional[Context]` to a tool, MCP-2), `dev` (pytest, ruff, pylint, mypy, pre-commit).

Troubleshooting a running server: [deploy/README.md](../deploy/README.md#troubleshooting).

## Evaluation

The benchmark scripts and their consolidated results, the cross-MCP comparison harness, the
memory-scaling (`memscale`) and training-metrics (`trainmetrics`) experiments moved to a repository
of their own on 2026-11-27 (round E):
[Isabelle-Pool-Server-Evaluation-Tools](https://github.com/FullBackward/Isabelle-Pool-Server-Evaluation-Tools),
with `evaluation/`'s history and the tests of that code, cloned beside this checkout. Its
`README.md` holds the scripts and the evaluation workflow, its `ISSUES.md` the open EVAL rows. It
imports IPS's client only, installed from an IPS checkout (a path, or a git URL at a commit), and
one setting names that checkout (`IPS_CHECKOUT`, default `../Isabelle-Pool-Server`) where it starts
IPS's server or MCP servers or reads its files. Nothing here imports it
(`tests/repo/test_dependency_rules.py`). Its published results are in
[Isabelle-Pool-Server-results](https://github.com/FullBackward/Isabelle-Pool-Server-results). A
checkout from before the move may still hold untracked data in `evaluation/` (ignored,
`.gitignore`).

In the evaluation repository: its `README.md` states the harnesses' rules (no automatic retry: a
refused or failed IPS call is recorded with the server's `status`, `error`, `detail`, `state`,
`retry`, never sent again on its own; the MCP-comparison runs, their preflight, arbiter and
`--resume`) and the benchmark scripts' commands. What they read from IPS is the caller contract
([DESIGN_CHOICES.md §4.3](DESIGN_CHOICES.md#43-the-caller-contract-owner-2026-11-17)) and `GET /api/v1/memory`'s `admission` facts.

The experiment write-ups stay here: `docs/experiments/*.md`, indexed by `docs/devnote.md`. The
cross-MCP comparison harness is documented in the evaluation repository's
`evaluation/MCP-comparison/README.md`. The evaluation repository's MCP-comparison harness additionally uses `DEEPSEEK_API_KEY` or
`KIMI_API_KEY` and, for the AutoCorrode I/Q runner, `IQ_AUTH_TOKEN` / `IQ_MCP_ALLOWED_ROOTS`.
