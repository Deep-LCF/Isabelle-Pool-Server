"""The website's generated pages are current, every operation is on one category page, and each
compound service's diagrams name only the code's words and draw every word of its state table
(website/README.md, "The diagram convention"); the repository docs the site renders link where
they should, and every script the site loads is pinned."""

from __future__ import annotations

import importlib
import os
import pkgutil
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Set, Tuple

import pytest
from fastapi.routing import APIRoute

from deploy import website
from server.app.api.v1 import routes, tags

ROOT = Path(__file__).resolve().parents[2]
SERVICES_DIR = website.PAGES / "services"
MERMAID = re.compile(r"^```mermaid\n(.*?)^```", re.M | re.S)
#: A state word in a diagram: ``field=word`` (website/README.md).
DIAGRAM_WORD = re.compile(r"(?<![\w.=])([a-z_]+(?:\.[a-z_]+)?)=([A-Za-z0-9_]+)(?![\w=])")
INCLUDE = re.compile(r'^--8<-- "states/([a-z0-9-]+)\.md"$', re.M)
NOT_DRAWN_HEAD = '!!! note "Not drawn"'
NOT_DRAWN_ITEM = re.compile(r"^\s+- ((?:`[^`]+`(?:, )?)+): (\S.*)$")
OPERATION = re.compile(
    r'^### `(GET|POST|PUT|DELETE|PATCH) (\S+)` \{ #[\w-]+(?: data-toc-label="[^"]*")? \}$', re.M
)


def test_the_generated_pages_are_current() -> None:
    """``python -m deploy.website --check`` in a process of its own (the app as the code builds
    it, the code's defaults): every committed generated file is what the code gives, and every
    rendered doc's links resolve."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ISABELLE_")}
    done = subprocess.run(
        [sys.executable, "-m", "deploy.website", "--check"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def _served() -> Set[Tuple[str, str]]:
    out = set()
    for info in pkgutil.iter_modules(routes.__path__):
        module = importlib.import_module(f"{routes.__name__}.{info.name}")
        for route in module.router.routes:
            if isinstance(route, APIRoute) and route.include_in_schema:
                out |= {(method, route.path_format) for method in route.methods}
    return out


def test_the_api_documents_packages_are_in_the_lock() -> None:
    """``openapi.json`` is the lock's: each package whose version shapes it is pinned there, so
    an environment tells whether it is the lock's."""
    lock = website.LOCK.read_text(encoding="utf-8")
    for name in website.SCHEMA_PACKAGES:
        assert re.search(rf'^name = "{re.escape(name)}"\nversion = "[^"]+"', lock, re.M), name


def test_every_operation_is_on_exactly_one_category_page() -> None:
    pages = {slug: website.PAGES / "endpoints" / f"{slug}.md" for slug in _category_slugs()}
    found: Counter[Tuple[str, str]] = Counter()
    where: Dict[Tuple[str, str], str] = {}
    for slug, page in pages.items():
        for method, path in OPERATION.findall(page.read_text(encoding="utf-8")):
            found[(method, path)] += 1
            where[(method, path)] = slug
    served = _served()
    assert set(found) == served, (sorted(served - set(found)), sorted(set(found) - served))
    assert all(n == 1 for n in found.values()), [op for op, n in found.items() if n != 1]
    tag_of = _tag_of()
    for op, slug in where.items():
        category = next(name for name, group in tags.CATEGORIES if tag_of[op] in group)
        assert website.slug(category) == slug, (op, category, slug)


def _category_slugs() -> List[str]:
    return [website.slug(name) for name, _tags in tags.CATEGORIES]


def _tag_of() -> Dict[Tuple[str, str], tags.Tag]:
    out = {}
    for info in pkgutil.iter_modules(routes.__path__):
        module = importlib.import_module(f"{routes.__name__}.{info.name}")
        for route in module.router.routes:
            if isinstance(route, APIRoute) and route.include_in_schema:
                for method in route.methods:
                    out[(method, route.path_format)] = tags.Tag(route.tags[0])
    return out


# ---- the compound services' diagrams --------------------------------------------------------


def _service_pages() -> Dict[str, Path]:
    return {p.stem: p for p in sorted(SERVICES_DIR.glob("*.md")) if p.stem != "index"}


def _not_drawn(text: str) -> Dict[Tuple[str, str], str]:
    """The page's "Not drawn" list: each ``field=word`` it names, with the reason."""
    lines = text.splitlines()
    out: Dict[Tuple[str, str], str] = {}
    if NOT_DRAWN_HEAD not in lines:
        return out
    for line in lines[lines.index(NOT_DRAWN_HEAD) + 1 :]:
        if line.strip() and not line.startswith(" "):
            break
        m = NOT_DRAWN_ITEM.match(line)
        if m:
            for word in re.findall(r"`([^`]+)`", m.group(1)):
                field, _, value = word.partition("=")
                out[(field, value)] = m.group(2)
    return out


def test_every_service_has_its_page_and_its_table() -> None:
    pages = _service_pages()
    services = {s.page: s for s in website.services()}
    assert set(pages) == set(services), (sorted(pages), sorted(services))
    for name, page in pages.items():
        assert INCLUDE.findall(page.read_text(encoding="utf-8")) == [name], name


@pytest.mark.parametrize("service", website.services(), ids=lambda s: s.page)
def test_a_service_page_draws_the_code_words(service: website.Service) -> None:
    """Every ``field=word`` a diagram names is a word of the page's state table, and every word of
    the table is in a diagram or in the "Not drawn" list, with a reason; nothing is both."""
    text = (SERVICES_DIR / f"{service.page}.md").read_text(encoding="utf-8")
    table = {(f.name, v) for f in service.fields for v in f.values}
    fields = {f.name for f in service.fields}
    diagrams = MERMAID.findall(text)
    assert diagrams, f"{service.page}: no Mermaid diagram"
    drawn = {(f, w) for d in diagrams for f, w in DIAGRAM_WORD.findall(d)}
    unknown_fields = {f for f, _w in drawn if f not in fields}
    assert not unknown_fields, f"{service.page}: a diagram names fields {sorted(unknown_fields)}"
    assert drawn <= table, f"{service.page}: not the code's words: {sorted(drawn - table)}"
    listed = _not_drawn(text)
    assert set(listed) <= table, f"{service.page}: not drawn, not words: {set(listed) - table}"
    assert not drawn & set(listed), f"{service.page}: drawn and not drawn: {drawn & set(listed)}"
    missing = table - drawn - set(listed)
    assert not missing, f"{service.page}: neither drawn nor listed: {sorted(missing)}"


def test_a_diagram_word_reads_as_the_convention_says() -> None:
    """The convention's reading: a field (with one dot at most), ``=``, a word; ``==>`` and a
    word inside a longer token are not state words."""
    text = 'a["state=rolled_back, final_check.cause=late_proof"] ==> b -->|retry=safe| c x=y=z'
    assert DIAGRAM_WORD.findall(text) == [
        ("state", "rolled_back"),
        ("final_check.cause", "late_proof"),
        ("retry", "safe"),
    ]


# ---- the rendered docs ----------------------------------------------------------------------


def test_the_rendered_pages_are_git_ignored() -> None:
    ignored = (website.SITE / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {f"/docs/{d.page}" for d in website.RENDERED} <= set(ignored)
    assert "/site/" in ignored


def _links() -> website.LinkMap:
    texts = {d.source: "# T\n\n## 4.1 Session management and pooling\n" for d in website.RENDERED}
    return website.LinkMap(website.RENDERED, texts)


def test_a_link_to_a_rendered_doc_goes_to_its_page() -> None:
    links = _links()
    assert links.target("docs/ARCHITECTURE.md", "overview/architecture.md", "MEMORY.md") == (
        "../memory.md"
    )
    assert (
        links.target(
            "docs/ARCHITECTURE.md",
            "overview/architecture.md",
            "DESIGN_CHOICES.md#41-session-management-and-pooling",
        )
        == "rules-in-force.md#41-session-management-and-pooling"
    )


def test_a_link_to_another_file_goes_to_github() -> None:
    links = _links()
    page = "overview/architecture.md"
    assert links.target("docs/ARCHITECTURE.md", page, "../server/repl/README.md") == (
        website.BLOB + "server/repl/README.md"
    )
    # a part of DESIGN_CHOICES the site does not show: its anchor is on GitHub
    assert links.target("docs/ARCHITECTURE.md", page, "DESIGN_CHOICES.md#12-prover-bridge") == (
        website.BLOB + "docs/DESIGN_CHOICES.md#12-prover-bridge"
    )
    assert links.target("docs/ARCHITECTURE.md", page, "../server") == website.TREE + "server"
    assert links.target("docs/ARCHITECTURE.md", page, "https://example.org/x") == (
        "https://example.org/x"
    )


def test_a_link_to_a_missing_file_stops_the_run() -> None:
    with pytest.raises(website.BrokenLink):
        _links().target("docs/ARCHITECTURE.md", "overview/architecture.md", "NO_SUCH_FILE.md")


def test_a_link_inside_code_is_kept() -> None:
    text = "See [m](MEMORY.md) and `[x](NO_SUCH_FILE.md)`.\n```\n[y](NO_SUCH_FILE.md)\n```\n"
    out = website.rewrite_links(text, "docs/ARCHITECTURE.md", "overview/architecture.md", _links())
    assert "[m](../memory.md)" in out
    assert "`[x](NO_SUCH_FILE.md)`" in out and "[y](NO_SUCH_FILE.md)" in out


def test_the_slugs_are_python_markdowns() -> None:
    """The generator's slugify (kept so it runs without the site's packages) is the one the
    site's table of contents uses."""
    toc = pytest.importorskip("markdown.extensions.toc")
    for doc in website.RENDERED:
        for line in (ROOT / doc.source).read_text(encoding="utf-8").splitlines():
            m = website.HEADING.match(line)
            if m:
                plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(2))
                plain = plain.replace("`", "").replace("*", "")
                assert website.slugify(m.group(2)) == toc.slugify(plain, "-"), line


# ---- the scripts the site loads -------------------------------------------------------------

SCRIPT = re.compile(r"<script\b[^>]*\bsrc=\"(https?://[^\"]+)\"[^>]*>", re.S)


def test_every_script_from_a_cdn_is_pinned_by_version_and_hash() -> None:
    files = list((website.SITE / "overrides").rglob("*.html")) + list(website.PAGES.rglob("*.html"))
    seen = 0
    for path in files:
        text = path.read_text(encoding="utf-8")
        for tag in re.findall(r"<script\b[^>]*>", text, re.S):
            m = SCRIPT.match(tag)
            if not m:
                continue
            seen += 1
            assert re.search(r"@\d+\.\d+\.\d+/", m.group(1)), (path, m.group(1))
            assert re.search(r'integrity="sha384-[A-Za-z0-9+/=]+"', tag), (path, tag)
            assert 'crossorigin="anonymous"' in tag, (path, tag)
    assert seen >= 2  # Mermaid and Redoc
