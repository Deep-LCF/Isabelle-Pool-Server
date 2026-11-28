"""Theory headers: Isabelle reads them, IPS writes them.

Reading is Isabelle's: the gateway reads a header with Isabelle's ``Thy_Header`` (Scala
``Thy_Parsing.header_json``, one stateless call with no session) and answers its name, imports,
keywords and abbrevs, and the sessions its imports name with the sessions each requires in
Isabelle's session graph, or Isabelle's own error. ``read_header`` turns that answer into a
``TheoryHeader`` or raises ``HeaderUnreadable`` (422) with Isabelle's error, and
``suggested_field`` picks the session image from the graph. It serves
``POST /api/v1/parse_theory_header`` and the full-file document load's theory name.

Writing is IPS's: ``build_theory_header`` writes the header of an ``imports`` load.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from server.app.errors import HeaderUnreadable


@dataclass(frozen=True)
class TheoryHeader:
    """A header as Isabelle read it (``Thy_Header``)."""

    name: str
    imports: List[str]
    keywords: List[Dict[str, Any]] = field(default_factory=list)
    abbrevs: List[Dict[str, str]] = field(default_factory=list)
    suggested_field: Optional[str] = None


def suggested_field(sessions: List[Dict[str, Any]]) -> Optional[str]:
    """The session image a header's imports name, by Isabelle's session graph: of the named
    sessions (``{name, requires}``, in import order; ``requires`` is
    ``Sessions.Structure.imports_requirements``, its build ancestors and the sessions they take in
    through ``sessions``, the session included, or None for a session the
    graph does not hold), the first that requires every named one, else the
    first named; None when none is named."""
    names = [str(s["name"]) for s in sessions]
    for s in sessions:
        ancestors = s.get("requires")
        if ancestors is not None and set(names) <= set(ancestors):
            return str(s["name"])
    return names[0] if names else None


def read_header(answer: str) -> TheoryHeader:
    """The gateway's JSON answer (``Thy_Parsing.header_json``) as a ``TheoryHeader``; Isabelle's
    error raises ``HeaderUnreadable`` (422, nothing changed, ``retry: change_input``)."""
    body = json.loads(answer)
    if not body.get("ok"):
        raise HeaderUnreadable(f"Isabelle could not read the theory header: {body.get('error')}")
    return TheoryHeader(name=str(body["name"]), imports=[str(i) for i in body["imports"]],
                        keywords=list(body.get("keywords") or []),
                        abbrevs=list(body.get("abbrevs") or []),
                        suggested_field=suggested_field(body.get("sessions") or []))


def build_theory_header(name: str, imports: List[str]) -> str:
    """Build a valid Isar `theory <name> imports ... begin` header. Session-qualified
    imports (HOL-Number_Theory.Number_Theory) contain '-'/'.' and MUST be quoted, else
    Isabelle splits them; the quoting lives here so every client gets it right."""
    def q(i: str) -> str:
        return i if re.fullmatch(r"[A-Za-z][\w']*", i) else f'"{i}"'
    names = [n for n in (imports or []) if n] or ["Main"]
    return f"theory {name} imports {' '.join(q(n) for n in names)} begin"
