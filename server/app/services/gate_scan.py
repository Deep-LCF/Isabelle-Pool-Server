"""Is a theory text inside the experiments' gate? (REVIEW_FULL_OPERATION.md §5; audit F7)

In the permissive mode, ML in a theory runs in the prover that checks it and can change what
the server reports, ``used_sorry`` and ``oracles`` included; so no verdict on such a text holds
against an adversarial agent. A score can be trusted only for a text that contains no ML, no
``axiomatization``, no oracle declaration and no import by file path (a theory loaded from a
file brings its own ML: SRV-37), checked in a fresh build.

``gate_report`` says which of these a text holds. It refuses nothing and reads the text the
same way in both modes, so it is a report for the caller (the MCP-comparison arbiter records it
with every score), not a strict-mode check. It reuses the strict mode's denylist
(``input_guards.find_code_execution``: ML commands and antiquotations, ML tactics,
``code_printing``, file IO, ``axiomatization``, ``oracle``) and the canonical header parse, so
it is best effort with the same known holes; it never sees what a path-imported file holds.
"""

from __future__ import annotations

from typing import Any, Dict, List

from server.app.core.input_guards import find_code_execution
from server.app.services.theory_parsing import parse_theory_header


def is_path_import(name: str) -> bool:
    """An import that names a file rather than a theory: ``"~~/src/HOL/…"``, ``"$AFP/…"``,
    ``"../Other"``, ``"Dir/Other"``. Theory names (``Main``, ``HOL-Library.Multiset``) hold no
    ``/`` and start with neither ``~`` nor ``$``."""
    return "/" in name or name.startswith(("~", "$"))


def gate_report(text: str) -> Dict[str, Any]:
    """``{"inside": bool, "findings": [str]}``: why the text lies outside the gate, if it does.
    The code finding names the first construct the denylist matches; each path import is named."""
    findings: List[str] = []
    construct = find_code_execution(text or "")
    if construct is not None:
        findings.append(f"runs ML, adds an axiom or declares an oracle: {construct}")
    _name, imports = parse_theory_header(text or "")
    findings += [f"imports a file by path: {imp}" for imp in imports if is_path_import(imp)]
    return {"inside": not findings, "findings": findings}
