"""A stand-in for the gateway's header read (Scala ``Thy_Parsing.header_json``: Isabelle's
``Thy_Header`` and its session graph) in tests that run no Isabelle. It reads only the simple
headers the tests write (``theory N imports A "B.C" begin``); the real reader's answers on a
corpus of hard headers are ``tests/fixtures/header_corpus.json``, checked live by
``tests/live/test_header_corpus_live.py``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from server.app.smallstep.theory_parsing import read_header

#: The sessions each tested session requires (`Sessions.Structure.imports_requirements`, the
#: session itself included), as Isabelle2026's session graph gives them.
GRAPH: Dict[str, List[str]] = {
    "HOL": ["Pure", "Tools", "HOL"],
    "HOL-Library": ["Pure", "Tools", "HOL", "HOL-Library"],
    "HOL-Analysis": [
        "Pure",
        "Tools",
        "HOL",
        "HOL-Library",
        "HOL-Combinatorics",
        "HOL-Computational_Algebra",
        "HOL-Cardinals",
        "HOL-Number_Theory",
        "HOL-Algebra",
        "HOL-Decision_Procs",
        "HOL-Real_Asymp",
        "HOL-Analysis",
    ],
    "HOL-Algebra": [
        "Pure",
        "Tools",
        "HOL",
        "HOL-Cardinals",
        "HOL-Library",
        "HOL-Combinatorics",
        "HOL-Computational_Algebra",
        "HOL-Number_Theory",
        "HOL-Algebra",
    ],
    "HOL-Probability": [
        "Pure",
        "Tools",
        "HOL",
        "HOL-Library",
        "HOL-Combinatorics",
        "HOL-Computational_Algebra",
        "HOL-Cardinals",
        "HOL-Number_Theory",
        "HOL-Algebra",
        "HOL-Decision_Procs",
        "HOL-Real_Asymp",
        "HOL-Analysis",
        "HOL-Probability",
    ],
    "HOL-Number_Theory": [
        "Pure",
        "Tools",
        "HOL",
        "HOL-Library",
        "HOL-Computational_Algebra",
        "HOL-Number_Theory",
    ],
    "HOL-Computational_Algebra": [
        "Pure",
        "Tools",
        "HOL",
        "HOL-Library",
        "HOL-Computational_Algebra",
    ],
    "HOL-Cardinals": ["Pure", "Tools", "HOL", "HOL-Cardinals"],
    "HOL-ex": [
        "Pure",
        "Tools",
        "HOL",
        "HOL-Library",
        "HOL-Combinatorics",
        "HOL-Computational_Algebra",
        "HOL-Number_Theory",
        "HOL-ex",
    ],
}

_SIMPLE = re.compile(r"theory\s+(\S+)\s+(?:imports\s+(.*?)\s+)?begin", re.S)


def sessions(imports: List[str], graph: Dict[str, List[str]] = GRAPH) -> List[Dict[str, Any]]:
    """The gateway's ``sessions``: each session a qualified import names, with the sessions it
    requires from ``graph`` (None for a session the graph does not hold)."""
    named: List[str] = []
    for imp in imports:
        if "/" not in imp and "." in imp and imp.split(".")[0] not in named:
            named.append(imp.split(".")[0])
    return [{"name": s, "requires": graph.get(s)} for s in named]


def gateway_json(text: str) -> str:
    """The gateway's JSON for a simple header; no header: Isabelle's error for that case."""
    m = _SIMPLE.search(text)
    if m is None:
        return json.dumps(
            {
                "ok": False,
                "error": '[line 1] error: command "theory" expected,\nbut end-of-input was found',
            }
        )
    imports = [i.strip('"') for i in (m.group(2) or "").split()]
    return json.dumps(
        {
            "ok": True,
            "name": m.group(1).strip('"'),
            "imports": imports,
            "keywords": [],
            "abbrevs": [],
            "sessions": sessions(imports),
        }
    )


def endpoint_answer(text: str) -> Dict[str, Any]:
    """What ``POST /api/v1/parse_theory_header`` answers for a simple header (200)."""
    h = read_header(gateway_json(text))
    return {
        "theory_name": h.name,
        "imports": h.imports,
        "keywords": h.keywords,
        "abbrevs": h.abbrevs,
        "suggested_field": h.suggested_field,
    }
