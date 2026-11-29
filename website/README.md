# website/

The sources of the IPS website, built with [Zensical](https://zensical.org/) (pinned in the `dev`
extra of `pyproject.toml`) and published on GitHub Pages by `.github/workflows/website.yml`. This
README is not part of the site.

## Build and serve

From the repository root, in the dev install:

```bash
python -m deploy.website                               # the generated pages and the rendered docs
zensical build --strict -f website/zensical.toml       # the site, into website/site/
zensical serve -f website/zensical.toml                # a local preview on http://127.0.0.1:8765
```

Run them from the repository root: the Snippets extension finds its files from there
(`website/includes`). After a change of a repository doc the site shows, run
`python -m deploy.website` again; a serve picks up the new page. `--strict` makes every warning,
a broken link or anchor among them, fail the build.

`docs/endpoints/openapi.json` is the API document as the lock's FastAPI and pydantic write it
(their versions change its JSON). In an environment with other versions of them
(`SCHEMA_PACKAGES` in `deploy/website.py`) the generator neither compares nor writes that one
file, and says so; CI installs the lock and does both. Every other generated page is the same in
both.

## What is where

| Path | What it holds | Who writes it |
|---|---|---|
| `zensical.toml` | the site's configuration, its navigation and Markdown extensions | by hand |
| `overrides/main.html` | the theme's main template, with Mermaid pinned | by hand |
| `docs/index.md`, `docs/overview/index.md`, `docs/services/*.md`, `docs/mcp/showcase.md`, `docs/statements.md`, `docs/blog/` | the home page, the overview's diagram, the compound services, the MCP showcase, the statements, the news | by hand |
| `docs/endpoints/reference.html` | the interactive reference: Redoc on `openapi.json` | by hand |
| `docs/endpoints/*.md`, `docs/endpoints/openapi.json`, `docs/mcp/*-tools.md`, `includes/states/*.md`, `includes/news.md` | the endpoint pages, the API document, the MCP tools and settings, the state tables, the home page's news list | `python -m deploy.website`, committed; `--check` and `tests/repo/test_website.py` fail when one is stale |
| `docs/overview/architecture.md`, `docs/overview/rules-in-force.md`, `docs/memory.md`, `docs/install/*.md`, `docs/development.md`, `docs/changelog.md`, `docs/mcp/index.md`, `docs/mcp/stepwise.md`, `docs/mcp/lsp.md` | the repository docs the site shows, rendered | `python -m deploy.website` at every build; git-ignored (`.gitignore`) |
| `site/`, `.cache/` | the built site and Zensical's cache | `zensical build`; git-ignored |

## One source for every doc

A repository doc the site shows (`docs/ARCHITECTURE.md`, `docs/DESIGN_CHOICES.md` §4,
`docs/MEMORY.md`, `docs/INSTALL_MANUAL.md`, `deploy/README.md`, `docs/DEVELOPMENT.md`,
`CHANGELOG.md`, the MCP servers' READMEs; the table `RENDERED` of `deploy/website.py`) is written
into the site from its one source at every build, never kept as a copy. The generator copies it
rather than including it with Snippets, because Zensical checks the links of a page's own text,
not of the text a snippet brings in. On the way it rewrites the doc's relative links:

- a link to a doc the site renders becomes a link to its page, with its anchor (an anchor of a
  part the site does not show, such as `DESIGN_CHOICES.md` §1–3, goes to GitHub);
- a link to any other file of the repository points to that file on GitHub
  (`https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/…`, a folder `…/tree/main/…`);
- a link to a file that does not exist stops the generator;
- a link inside code, and a link with a scheme, are kept.

Snippets is used where its text has no link to check: the generated state tables and the news list
the hand-written pages include (`--8<-- "states/fill-job.md"`).

## The diagram convention

Each compound service page (`docs/services/*.md`) has one Mermaid diagram or more, its state table
(`--8<-- "states/<page>.md"`) and, where needed, a "Not drawn" list.

- **A diagram names an answer's word as `field=word`:** the field as the page's state table names
  it (`state`, `retry`, `outcome`, `final_check.cause`, …), `=`, the value, with no space, for
  example `state=rolled_back` or `final_check.status=confirmed`. Text that is not a state word
  never has that form.
- **Every `field=word` of a diagram is a word of the page's table,** whose values come from the
  code (`services()` in `deploy/website.py`: the code's enums, `Literal` lists and word
  constants).
- **Every word of the page's table is drawn, or listed** in the page's admonition
  `!!! note "Not drawn"`, one item per reason: `` - `field=word`, `field=word`: the reason. ``
- `tests/repo/test_website.py` checks the three. A new word in the code makes `--check` fail until
  the table is generated again, and then the diagram test fails until the word is drawn or listed.

## Pinned scripts

The site loads two scripts from a CDN, each by one exact version and checked by its subresource
integrity hash (`tests/repo/test_website.py` checks the form):

- **Mermaid 12.3.0** (`overrides/main.html`), on a page with a diagram only. The theme would load
  Mermaid from a CDN by its major version; with `mermaid` defined first, it uses this one.
- **Redoc 2.5.4** (`docs/endpoints/reference.html`): the 2.x line, which sends no telemetry and
  fetches nothing more (Redoc 3 does both by default).

To move one: download the file, take its hash
(`openssl dgst -sha384 -binary FILE | openssl base64 -A`), and change the version and the hash
together. The site uses no web font (`font = false`), so a page asks no third party for one.

## Publishing

`.github/workflows/website.yml` builds the site on every push and pull request (the generator's
check, the strict build) and, on `main`, uploads it as the Pages artifact. Its deploy job runs only
on `main` and only when the repository variable `PAGES_ENABLED` is `true`; until the owner sets it
(and Settings → Pages → Source: GitHub Actions), nothing deploys.
