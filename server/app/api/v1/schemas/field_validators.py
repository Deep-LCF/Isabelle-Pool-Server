"""The field validators the request models share (``session_models``, ``execution_models``): an
optional value checked by ``core.validate``, passed to pydantic's ``field_validator`` as a
classmethod."""

from typing import Any, Callable, List, Optional

from server.app.core.validate import (
    validate_import_name,
    validate_import_names,
    validate_project_path,
    validate_safe_name,
)


def opt_safe_name(what: str) -> Callable[[Any, Optional[str]], Optional[str]]:
    """Field validator factory: optional path-segment-safe identifier."""

    def _v(cls: Any, v: Optional[str]) -> Optional[str]:
        return None if v is None else validate_safe_name(v, what)

    return _v


def opt_project(cls: Any, v: Optional[str]) -> Optional[str]:
    return None if v is None else validate_project_path(v)


def opt_imports(cls: Any, v: Optional[List[str]]) -> Optional[List[str]]:
    return None if v is None else validate_import_names(v)


def opt_theory_name(cls: Any, v: Optional[str]) -> Optional[str]:
    """A single theory name that gets spliced into a generated header /
    ROOT — same character policy as import names (no quotes, whitespace)."""
    return None if v is None else validate_import_name(v)
