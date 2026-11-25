"""Validators for the names and paths a request carries (a 422 on a bad value).

1. ``validate_safe_name(value, what)`` — identifiers that become path segments
   or CLI arguments (``task_group``, ``session_name``, heap image ``session`` /
   ``platform``): ``^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$``, and never ``.``/``..``.
   Closes the ``task_group="../../tmp/x"`` manifest write and the
   ``DELETE /heaps/images/..%2F..`` glob-into-rmtree paths. The theory and import names
   quoted into a generated header, and big-step's session and theory names, have
   validators of their own here.

2. ``validate_project_path(path)`` — heap ``project`` directories must be
   absolute and resolve under one of ``Heap.ALLOWED_ROOTS`` (env
   ``ISABELLE_HEAP_POOL_ALLOWED_ROOTS``, colon-separated, default
   ``/app:/root/.isabelle``). ``isabelle build -d <project>`` executes whatever
   theories (and ROOT) live there, so the directory set must be operator-chosen.

All raise ``ValueError`` with a client-readable message; the Pydantic models surface
that as HTTP 422, the router as ``HTTPException(422)``. The strict mode's text guard is
``server/app/strict/input_guards.py``.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional

from server.app.core.config import Heap


# --------------------------------------------------------------------------
# 1. Safe identifiers used as path segments / CLI arguments

SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def validate_safe_name(value: str, what: str = "name") -> str:
    """A single path-segment-safe identifier (no slashes, no whitespace, no
    leading dot, max 64 chars, never ``.`` or ``..``)."""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string")
    # fullmatch: `$` alone would accept a trailing newline.
    if value in {".", ".."} or not SAFE_NAME_RE.fullmatch(value):
        raise ValueError(
            f"invalid {what} {value!r}: use letters, digits, '_', '-', '.', "
            "starting with a letter or digit (max 64 chars)"
        )
    return value


# Theory / import names that get quoted into a generated `theory … imports …`
# header (session.py::_build_theory_header, thy_init wrappers). The builder
# wraps non-identifier names in double quotes WITHOUT escaping, so a name
# containing `"` could close the quote and inject further commands. Allow the
# characters real Isabelle theory names use — identifiers, session-qualified
# `HOL-Analysis.Derivative`, path-like `~~/src/HOL/Foo`, `$AFP/thys/X` — and
# nothing that can break out of a string or span whitespace.
IMPORT_NAME_RE = re.compile(r"^[A-Za-z0-9_'.\-/~$]{1,200}$")


def validate_import_name(value: str) -> str:
    if not isinstance(value, str) or not IMPORT_NAME_RE.fullmatch(value):
        raise ValueError(
            f"invalid theory/import name {value!r}: quotes, whitespace and control "
            "characters are not allowed"
        )
    return value


def validate_import_names(values: Iterable[str]) -> list[str]:
    return [validate_import_name(v) for v in values]


# Big-step writes these two into its generated ROOT and file name (SRV-27, EVAL_S3F R0). A
# `field` holding a quote added session options (`quick_and_dirty`, `skip_proofs`) and a
# second session, and `lemma "False"` built (live); a `theory_name` with `../` wrote the
# file outside the temporary directory. A session name is letters, digits, `_` and `-`
# (HOL-Analysis, the heap pool's names); an unknown one is left to the build, which refuses
# it with Isabelle's own error. A theory name here is a short identifier.
SESSION_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
SHORT_THEORY_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_']{0,99}")


def validate_session_name(value: str, what: str = "field") -> str:
    if not isinstance(value, str) or not SESSION_NAME_RE.fullmatch(value):
        raise ValueError(f"invalid {what} {value!r}: a session name has letters, digits, '_' "
                         "and '-' only")
    return value


def validate_short_theory_name(value: str, what: str = "theory_name") -> str:
    if not isinstance(value, str) or not SHORT_THEORY_NAME_RE.fullmatch(value):
        raise ValueError(f"invalid {what} {value!r}: a theory name starts with a letter and has "
                         "letters, digits, '_' and quote marks only (no path)")
    return value


# --------------------------------------------------------------------------
# 2. Heap project directories

def _allowed_roots(roots: Optional[Iterable[str]] = None) -> list[Path]:
    raw = list(roots) if roots is not None else Heap.ALLOWED_ROOTS
    return [Path(r).resolve() for r in raw if r]


def is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def validate_project_path(project: str, roots: Optional[Iterable[str]] = None) -> str:
    """``project`` must be an absolute path whose resolved form lies under one
    of the allowed roots (``Heap.ALLOWED_ROOTS`` unless ``roots`` is given).
    Existence is NOT checked here (the pool does that with a 404); this is the
    authorization check only. Returns ``project`` unchanged."""
    if not isinstance(project, str) or not project.strip():
        raise ValueError("project must be a non-empty absolute path")
    p = Path(project)
    # The server runs in a Linux container, so "/app/x" is the real shape;
    # accept POSIX-absolute on any host (Windows dev/test) as well.
    if not (p.is_absolute() or project.startswith("/")):
        raise ValueError(f"project must be an absolute path, got {project!r}")
    resolved = p.resolve()
    allowed = _allowed_roots(roots)
    if not any(is_under(resolved, r) for r in allowed):
        raise ValueError(
            f"project {project!r} is outside the allowed heap roots "
            f"({':'.join(str(r) for r in allowed) or '<none>'}); set "
            "ISABELLE_HEAP_POOL_ALLOWED_ROOTS to widen"
        )
    return project


def assert_within(path: Path, root: Path, what: str = "path") -> Path:
    """Defensive containment check for paths the server is about to write or
    delete. Raises ``ValueError`` if ``path`` resolves outside ``root``."""
    rp, rr = path.resolve(), root.resolve()
    if not is_under(rp, rr):
        raise ValueError(f"{what} {path} escapes {root}")
    return rp
