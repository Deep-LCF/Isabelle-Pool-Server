"""The theory sources of a project and of a heap built from it, with their content hashes."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict, List

from server.app.core.logging import get_logger

logger = get_logger(__name__)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def theory_files(project: Path) -> List[Path]:
    """Top-level .thy files of the project (v1: non-recursive)."""
    return sorted(project.glob("*.thy"), key=lambda p: p.name)


def session_files(name: str, project: Path, files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The sources of the theories that the built heap `name` contains (also from
    subdirectories of the project).  Other files next to them, such as drafts, are not part
    of the heap: a session must not load them, and a change to them does not make it stale."""
    from server.app.services import image_select  # it imports this module

    try:
        image = image_select.images().get(name)
        built = image_select._db_theories(image)[0] if image is not None else set()
    except Exception:
        logger.exception("cannot read the theories of heap %s", name)
        return files
    stems = {t.split(".", 1)[1] for t in built if t.startswith(name + ".")}
    found: Dict[str, Path] = {}
    for p in sorted(project.rglob("*.thy"), key=lambda p: (len(p.parts), str(p))):
        if p.stem in stems:
            found.setdefault(p.stem, p)
    return hashes(list(found.values())) if stems and set(found) == stems else files


def scan_sources(project: Path) -> List[Dict[str, Any]]:
    return hashes(theory_files(project))


def hashes(paths: List[Path]) -> List[Dict[str, Any]]:
    return [
        {
            "path": str(p),
            "sha256": sha256_file(p),
            "mtime": p.stat().st_mtime,
        }
        for p in paths
    ]
