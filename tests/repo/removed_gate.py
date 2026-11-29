"""The removal gate derived from a commit range's own deletions (``test_removed_names.py``).

``derive(repo, ranges)``: for each range ``base..head`` (``head`` may be ``WORKTREE``), every
definition of a product module (``server``, ``mcp_servers``, ``client``) that the range removed
from its file: a module's ``def``, ``class`` and assignment, a class's methods, assignments and
annotations. Dunders are left out. ``gone`` marks a removed name whose bare name appears nowhere
in the head's product code. Read from git objects only (``git diff``, ``git show``); the output is
the committed ``removed_names_derived.json``.

``check(root, derived)`` gives each place a removed name came back:

- qualified, everywhere: ``from <old module> import <name>`` (any alias), ``<alias of the old
  module>.<name>``, ``<old class>.<member>``, and a removed member defined again in its old class
  or a subclass of it;
- bare, only in the old module: a removed name defined again there, and any use of a gone name;
- in the docs: a code span naming ``<module>.<name>``, ``<Class>.<name>`` or a gone name.

Residual (by design): a removed name under another name (an alias of a different name), a gone
name outside its old module (generic words such as ``died`` or ``noted`` stay free elsewhere), a
dunder, a method called on an untyped receiver (``watch.begin()``), a paraphrase of a removed rule
and a removed behaviour. The hand list of ``test_removed_names.py`` holds the wordings; the
tests hold the behaviours.

usage: python -I tests/repo/removed_gate.py derive <base>..<head> [<base>..<head> ...] > <out.json>
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

PKGS = ("server", "mcp_servers", "client")
DOCS = (
    "docs/MEMORY.md",
    "CLAUDE.md",
    "AGENTS.md",
    "docs/ARCHITECTURE.md",
    "docs/DEVELOPMENT.md",
    "README.md",
    "mcp_servers/README.md",
    "mcp_servers/lsp/README.md",
    "mcp_servers/stepwise/README.md",
    "client/README.md",
)
WORKTREE = "WORKTREE"
Entry = Dict[str, Optional[str]]  # {"module", "class", "name", "gone"}


def _dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _targets(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Assign):
        for t in node.targets:
            if isinstance(t, ast.Name):
                yield t.id
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        yield node.target.id


def _defs(tree: ast.Module) -> Set[Tuple[Optional[str], str]]:
    """``(class or None, name)`` of every definition of a module (dunders left out)."""
    out: Set[Tuple[Optional[str], str]] = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add((None, n.name))
            if isinstance(n, ast.ClassDef):
                for m in n.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        out.add((n.name, m.name))
                    out.update((n.name, t) for t in _targets(m))
        out.update((None, t) for t in _targets(n))
    return {(c, x) for c, x in out if not _dunder(x)}


def _module(path: str) -> str:
    return path[:-3].replace("/", ".")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


def _source(repo: Path, rev: str, path: str) -> Optional[str]:
    if rev == WORKTREE:
        p = repo / path
        return p.read_text(encoding="utf-8") if p.exists() else None
    try:
        return _git(repo, "show", f"{rev}:{path}")
    except subprocess.CalledProcessError:
        return None


def _identifiers(root: Path) -> Set[str]:
    out: Set[str] = set()
    for pkg in PKGS:
        for path in sorted((root / pkg).rglob("*.py")):
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    out.add(n.name)
                elif isinstance(n, ast.Name):
                    out.add(n.id)
                elif isinstance(n, ast.Attribute):
                    out.add(n.attr)
                elif isinstance(n, ast.alias):
                    out.add(n.name.split(".")[-1])
                    out.add(n.asname or "")
                elif isinstance(n, ast.arg):
                    out.add(n.arg)
    return out


def derive(repo: Path, ranges: List[str]) -> Dict[str, object]:
    """The removed definitions of each range (module docstring); ``gone`` against the worktree."""
    removed: Set[Tuple[str, Optional[str], str]] = set()
    for rng in ranges:
        base, head = rng.split("..")
        diff = ["diff", "--name-only", "--no-renames", "--diff-filter=DM", base]
        diff += [] if head == WORKTREE else [head]
        for path in _git(repo, *diff, "--", *PKGS).split():
            if not path.endswith(".py"):
                continue
            old, new = _source(repo, base, path), _source(repo, head, path)
            if old is None:
                continue
            gone_here = _defs(ast.parse(old)) - (_defs(ast.parse(new)) if new else set())
            removed.update((_module(path), c, x) for c, x in gone_here)
    used = _identifiers(repo)
    names: List[Entry] = [
        {"module": m, "class": c, "name": x, "gone": "yes" if x not in used else None}
        for m, c, x in sorted(removed, key=lambda e: (e[0], e[1] or "", e[2]))
    ]
    return {"ranges": ranges, "names": names}


def _aliases(tree: ast.AST) -> Dict[str, str]:
    """local name -> dotted target, for ``import a.b as x`` and ``from a import b [as x]``."""
    out: Dict[str, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                out[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom) and n.module:
            for a in n.names:
                out[a.asname or a.name] = f"{n.module}.{a.name}"
    return out


def _class_of(full: str) -> Tuple[str, str]:
    return (full.rsplit(".", 1)[0], full.rsplit(".", 1)[1]) if "." in full else ("", full)


def check(root: Path, derived: Dict[str, object]) -> List[Tuple[str, int, str]]:
    """Every place a removed name came back (module docstring)."""
    names = derived["names"]
    assert isinstance(names, list)
    top: Dict[str, Set[str]] = {}  # module -> removed top-level names
    members: Dict[Tuple[str, str], Set[str]] = {}  # (module, class) -> removed member names
    gone: Dict[str, Set[str]] = {}  # module -> gone bare names
    for e in names:
        mod, cls, name = str(e["module"]), e["class"], str(e["name"])
        if cls is None:
            top.setdefault(mod, set()).add(name)
        else:
            members.setdefault((mod, str(cls)), set()).add(name)
        if e.get("gone"):
            gone.setdefault(mod, set()).add(name)
    hits: List[Tuple[str, int, str]] = []
    for pkg in PKGS:
        for path in sorted((root / pkg).rglob("*.py")):
            rel = str(path.relative_to(root))
            mod = _module(rel)
            tree = ast.parse(path.read_text(encoding="utf-8"))
            aliases = _aliases(tree)
            for n in tree.body:  # a removed top-level name defined again in its old module
                defined = (
                    [n.name]
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    else list(_targets(n))
                )
                hits += [
                    (rel, n.lineno, f"{mod}.{t} defined again")
                    for t in defined
                    if t in top.get(mod, ())
                ]
            for n in ast.walk(tree):
                if isinstance(n, ast.ClassDef):  # a removed member in its old class or a subclass
                    owners = {(mod, n.name)}
                    for b in n.bases:
                        if isinstance(b, ast.Name):
                            owners.add(_class_of(aliases.get(b.id, f"{mod}.{b.id}")))
                    for m in n.body:
                        defined = (
                            [m.name]
                            if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                            else list(_targets(m))
                        )
                        hits += [
                            (rel, m.lineno, f"{o[0]}.{o[1]}.{t} defined again")
                            for o in owners
                            for t in defined
                            if t in members.get(o, ())
                        ]
                elif isinstance(n, ast.ImportFrom) and n.module:
                    hits += [
                        (rel, n.lineno, f"from {n.module} import {a.name}")
                        for a in n.names
                        if a.name in top.get(n.module, ())
                    ]
                elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
                    target = aliases.get(n.value.id, n.value.id if n.value.id in top else "")
                    if n.attr in top.get(target, ()):  # <alias of the old module>.<name>
                        hits.append((rel, n.lineno, f"{n.value.id}.{n.attr}"))
                    full = aliases.get(n.value.id, f"{mod}.{n.value.id}")
                    if n.attr in members.get(_class_of(full), ()):  # <old class>.<member>
                        hits.append((rel, n.lineno, f"{n.value.id}.{n.attr}"))
            here = gone.get(mod, set())
            if here:  # a gone name, anywhere in its old module
                for n in ast.walk(tree):
                    word = (
                        n.name
                        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                        else n.id
                        if isinstance(n, ast.Name)
                        else n.attr
                        if isinstance(n, ast.Attribute)
                        else n.arg
                        if isinstance(n, ast.arg)
                        else None
                    )
                    if word in here:
                        hits.append((rel, getattr(n, "lineno", 0), f"{word} (gone from {mod})"))
    spans = {
        f"{str(e['module']).rsplit('.', 1)[-1]}.{e['name']}" for e in names if e["class"] is None
    }
    spans |= {f"{e['class']}.{e['name']}" for e in names if e["class"] is not None}
    gone_words = {str(e["name"]) for e in names if e.get("gone")}
    for f in DOCS:
        p = root / f
        if not p.exists():
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            for span in re.findall(r"`([^`]+)`", line):
                toks = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", span))
                for tok in toks:
                    tail = ".".join(tok.split(".")[-2:])
                    if tail in spans or tok in gone_words:
                        hits.append((f, i, f"`{span}`"))
    return hits


def main() -> None:
    if sys.argv[1] == "derive":
        repo = Path(__file__).resolve().parents[2]
        print(json.dumps(derive(repo, sys.argv[2:]), indent=1))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
