"""The mixins' class-level declarations (CLAUDE.md, "Code organisation": composition, not mixins;
typed interfaces): an AST check over every class named ``*Mixin`` in the product packages.

A mixin is a class whose name matches pylint's own ``mixin-class-rgx`` default (``.*[Mm]ixin``).
A bare class-level annotation on a mixin (``name: T``, no value) is

- *own*: the mixin sets ``self.name`` itself (a field of its own);
- *xref*: the mixin reads ``self.name`` but another class sets it (a cross-reference);
- *unused*: the mixin neither reads nor sets it.

Rule 1: no mixin declares a name it never uses. Rule 2, a ratchet: the cross-references are the
ones of ``baseline_mixin_xrefs.txt``, which may only shrink (a new one fails; one gone from the
code fails until it is dropped from the baseline).

Rule 3: no class named ``*Mixin`` in ``server/`` or ``mcp_servers/`` (composition: a component
held by its host, typed by the host's Protocol). The client SDK's four parts (``client/``) are
one HTTP API split by file, each a ``ClientBase`` subclass that declares no host attribute; they
stay, as the public client API.

Residual: a class not named ``*Mixin`` is not checked (a host-interface annotation on any other
class passes)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterator, Tuple

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = ("server", "client", "mcp_servers")
MIXIN = re.compile(r".*[Mm]ixin")
BASELINE = set(
    (Path(__file__).parent / "baseline_mixin_xrefs.txt").read_text(encoding="utf-8").split()
)


def declarations() -> Iterator[Tuple[str, int, str, str, str]]:
    """``(path, line, class, name, kind)`` for every bare class-level annotation of a mixin."""
    for pkg in PACKAGES:
        for path in sorted((ROOT / pkg).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for cls in (
                n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and MIXIN.fullmatch(n.name)
            ):
                used = {
                    (a.attr, type(a.ctx))
                    for a in ast.walk(cls)
                    if isinstance(a, ast.Attribute)
                    and isinstance(a.value, ast.Name)
                    and a.value.id in ("self", "cls")
                }
                for node in cls.body:
                    if (
                        isinstance(node, ast.AnnAssign)
                        and node.value is None
                        and isinstance(node.target, ast.Name)
                    ):
                        n = node.target.id
                        kind = (
                            "own"
                            if (n, ast.Store) in used
                            else "xref"
                            if (n, ast.Load) in used
                            else "unused"
                        )
                        yield str(path.relative_to(ROOT)), node.lineno, cls.name, n, kind


def test_no_mixin_declares_a_name_it_never_uses() -> None:
    bad = [f"{p}:{ln} {c}.{n}" for p, ln, c, n, k in declarations() if k == "unused"]
    assert not bad, "\n".join(bad)


def test_no_new_mixin_cross_reference() -> None:
    now = {f"{c}.{n}" for _p, _ln, c, n, k in declarations() if k in ("xref", "unused")}
    assert now <= BASELINE, ("a new cross-reference", sorted(now - BASELINE))
    assert now == BASELINE, (
        "gone from the code: drop it from the baseline",
        sorted(BASELINE - now),
    )


def test_no_mixin_class_in_the_server_or_the_mcp_servers() -> None:
    found = [
        f"{path.relative_to(ROOT)}:{cls.lineno} {cls.name}"
        for pkg in ("server", "mcp_servers")
        for path in sorted((ROOT / pkg).rglob("*.py"))
        for cls in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(cls, ast.ClassDef) and MIXIN.fullmatch(cls.name)
    ]
    assert not found, found
