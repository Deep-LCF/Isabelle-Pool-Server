"""The API document groups its operations by what a caller does (``api/v1/tags.py``): every
operation has exactly one tag, every tag is defined and sits in exactly one category, and no
category is empty."""

from __future__ import annotations

import importlib
import pkgutil
from collections import Counter
from typing import Any, Dict, List, Set, Tuple

from fastapi.routing import APIRoute

from server.app.api.v1 import routes, tags
from server.app.main import app


def _document() -> Dict[str, Any]:
    return app.openapi()


def _served() -> Set[Tuple[str, str]]:
    """The server's operations: the routes of the route modules' routers (a test may add a
    route of its own to the app)."""
    out = set()
    for info in pkgutil.iter_modules(routes.__path__):
        module = importlib.import_module(f"{routes.__name__}.{info.name}")
        for route in module.router.routes:
            if isinstance(route, APIRoute) and route.include_in_schema:
                out |= {(method, route.path_format) for method in route.methods}
    return out


def _operations(doc: Dict[str, Any]) -> List[Any]:
    served = _served()
    ops = [
        (method.upper(), path, op)
        for path, item in doc["paths"].items()
        for method, op in item.items()
        if (method.upper(), path) in served
    ]
    assert {(m, p) for m, p, _op in ops} == served  # every operation is in the document
    return ops


def test_every_operation_has_exactly_one_defined_tag() -> None:
    doc = _document()
    defined = [t["name"] for t in doc["tags"]]
    assert len(defined) == len(set(defined)), defined
    ops = _operations(doc)
    assert ops
    wrong = [(m, p, op.get("tags")) for m, p, op in ops if len(op.get("tags") or []) != 1]
    assert wrong == []
    undefined = [(m, p, op["tags"]) for m, p, op in ops if op["tags"][0] not in defined]
    assert undefined == []


def test_every_tag_has_a_description_and_an_operation() -> None:
    doc = _document()
    used = Counter(op["tags"][0] for _m, _p, op in _operations(doc))
    for entry in doc["tags"]:
        assert entry.get("description"), entry
        assert used[entry["name"]] > 0, f"no operation has the tag {entry['name']}"
    assert [t["name"] for t in doc["tags"]] == [t.value for t in tags.Tag]


def test_every_tag_sits_in_exactly_one_category_and_no_category_is_empty() -> None:
    doc = _document()
    groups = doc["x-tagGroups"]
    names = [g["name"] for g in groups]
    assert len(names) == len(set(names)), names
    assert all(g["tags"] for g in groups), groups
    placed = Counter(t for g in groups for t in g["tags"])
    defined = {t["name"] for t in doc["tags"]}
    assert set(placed) == defined
    assert all(n == 1 for n in placed.values()), placed


def test_the_document_is_built_once() -> None:
    assert app.openapi() is app.openapi()
    assert app.openapi()["x-tagGroups"] == tags.tag_groups()
