"""The API document's grouping: one tag per operation, by what a caller does, and the five
categories the tags sit in.

Each route takes its tag where it is declared (its router's ``tags``, or its decorator's when the
routes of one module differ). ``OPENAPI_TAGS`` is FastAPI's ``openapi_tags``: the tags in this
order, each with its description. ``install_tag_groups`` adds the categories to the document as
Redoc's ``x-tagGroups`` vendor extension, through an ``openapi()`` override (FastAPI's
"Extending OpenAPI") on FastAPI's own method, which builds and caches the document."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Tuple

from fastapi import FastAPI


class Tag(str, Enum):
    """The operations' tags."""

    SESSION_POOL = "Session pool"
    EXECUTE = "Execute"
    CONTROL = "Control"
    INSPECT = "Inspect"
    POSITION_QUERIES = "Position queries"
    AUTOMATION = "Automation"
    BIG_STEP = "Big-step"
    HEAP_IMAGES = "Heap images"
    OPERATIONS = "Operations"


DESCRIPTIONS: Dict[Tag, str] = {
    Tag.SESSION_POOL: "Create, acquire, release and close sessions, and read a session's record.",
    Tag.EXECUTE: "Run text in a session: a command, a chunk, a whole document, a theory's start.",
    Tag.CONTROL: "Save a checkpoint of a session, restore it, or roll the session back.",
    Tag.INSPECT: "Read a session's proof state, subgoals, facts, source and last report; run a "
    "diagnostic command.",
    Tag.POSITION_QUERIES: "Read the goals, a hover, a definition or the command at a place in the "
    "document.",
    Tag.AUTOMATION: "Run Sledgehammer on a goal, or the fill job on every sorry of a text.",
    Tag.BIG_STEP: "Check a whole theory with Isabelle's build, without a session.",
    Tag.HEAP_IMAGES: "Build, list and delete the heap images that sessions start on.",
    Tag.OPERATIONS: "Health, readiness, memory facts, the symbol table and a theory header's "
    "parse.",
}

#: The categories (Redoc's tag groups), each with its tags, in the document's order.
CATEGORIES: Tuple[Tuple[str, Tuple[Tag, ...]], ...] = (
    ("Session pool", (Tag.SESSION_POOL,)),
    (
        "Small-step",
        (Tag.EXECUTE, Tag.CONTROL, Tag.INSPECT, Tag.POSITION_QUERIES, Tag.AUTOMATION),
    ),
    ("Big-step", (Tag.BIG_STEP,)),
    ("Heap images", (Tag.HEAP_IMAGES,)),
    ("Operations", (Tag.OPERATIONS,)),
)

#: FastAPI's ``openapi_tags``: every tag, in the categories' order, with its description.
OPENAPI_TAGS: List[Dict[str, Any]] = [
    {"name": tag.value, "description": DESCRIPTIONS[tag]}
    for _category, tags in CATEGORIES
    for tag in tags
]


def tag_groups() -> List[Dict[str, Any]]:
    """The document's ``x-tagGroups``: each category's name and its tags' names."""
    return [{"name": name, "tags": [tag.value for tag in tags]} for name, tags in CATEGORIES]


def install_tag_groups(app: FastAPI) -> None:
    """Make ``app.openapi()`` add ``x-tagGroups`` to the document. FastAPI's own ``openapi()``
    builds the document and caches it in ``app.openapi_schema`` (so every other part stays as
    FastAPI writes it); the categories are added once to each document it builds."""
    build = app.openapi

    def openapi() -> Dict[str, Any]:
        schema = build()  # FastAPI's: the cached document, or a new one it caches
        if "x-tagGroups" not in schema:
            schema["x-tagGroups"] = tag_groups()
        return schema

    app.openapi = openapi  # type: ignore[method-assign]  # FastAPI's documented override
