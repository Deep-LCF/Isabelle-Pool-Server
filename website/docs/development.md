---
title: Development
sources:
  - docs/DEVELOPMENT.md
---

# Development

The developer's workflow: setup, checks, the lock, the tests and the website.
[Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/DEVELOPMENT.md).
The code's layout is on [Architecture](overview/architecture.md).

## From a checkout to a running server

| Platform | The dependencies |
|---|---|
| Linux (x86_64, arm64): the lock, as CI installs it | `python -m pip install pip==26.3`, then `python -m pip install -r pylock.dev.toml` and `python -m pip install --no-deps -e . -e ./client` |
| a Mac, or any other platform: the ranges of `pyproject.toml` | `pip install -e ".[mcp,dev]" -e ./client` |

In a venv (`python -m venv .venv && source .venv/bin/activate`), install the dependencies as the
table says, then:

```bash
export PYTHONPATH="$PWD:${PYTHONPATH:-}"
./server/repl/Admin/init
isabelle scala_build
python -m server.app.main
```

| Need | Version |
|---|---|
| Python | 3.11+ (`requires-python >=3.11`; Docker uses 3.12) |
| Isabelle | Isabelle2026, on `PATH` as `isabelle` |
| JDK | none: Isabelle bundles its own |

## The checks

| Check | Command | Where it runs |
|---|---|---|
| Unit suite | `python -m pytest -q -p no:cacheprovider --ignore=tests/live` | CI, pre-commit (`tests/repo/` only) |
| Format | `ruff format --check` in CI; pre-commit's `ruff-format` rewrites a file it finds wrong (commit again) | CI, pre-commit |
| Lint | `ruff check` | CI, pre-commit |
| Types | `mypy | mypy-baseline filter` | CI, pre-commit |
| Import rules | `lint-imports` | CI, pre-commit |
| The lock | `python -m deploy.lock --check` | the unit suite |
| The website | `python -m deploy.website --check` | the website workflow |

The type check is a ratchet: `mypy-baseline.txt` may only shrink.

## The tests

| Folder | Holds |
|---|---|
| `tests/<component>/` | the tests of `server/app/<component>/` |
| `tests/mcp/{common,lsp,stepwise}/`, `tests/client/` | the MCP servers' and the client's tests |
| `tests/repo/` | the repository's own gates |
| `tests/fakes/` | the shared fakes |
| `tests/live/` | the opt-in live layer, against a running server (`ISABELLE_LIVE_TESTS=1`) |

## The website

| Step | Command |
|---|---|
| Generate the pages | `python -m deploy.website` |
| Check them | `python -m deploy.website --check` |
| Build the site | `zensical build --strict -f website/zensical.toml` |
| Preview it | `zensical serve -f website/zensical.toml` |

The generated pages are committed; run the generator after a change of a route, a model, an MCP
tool or a word list.
