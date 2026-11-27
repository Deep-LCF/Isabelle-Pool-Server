"""Success evaluation helpers with explicit warning separation (server-side
classifier for small-step / bigstep results; formerly server_gym/, moved into
the server package 2026-09-27 so the server has no dependency outside itself).
The sledgehammer answers' classifier is ``server/app/automation/sledgehammer_results.py``.
"""
import json
from typing import Dict, List, Optional, Tuple

from server.app.gateway.repl_backend_gateway import ReplResult


def get_raw_error_output(result: ReplResult) -> str:
    """Return raw stderr-like output without filtering."""
    try:
        separated = result.separated_output()
        value = separated.error()
        return "" if value is None else value.strip()
    except Exception:
        return ""


def _normalized_prefix(line: str) -> str:
    stripped = line.strip()
    while stripped.startswith("*"):
        stripped = stripped[1:].lstrip()
    return stripped.lower()


def _is_warning_line(line: str) -> bool:
    prefix = _normalized_prefix(line)
    if prefix == "" or prefix.startswith("###"):
        return True
    warning_prefixes = (
        "warning:",
        "warning -",
        "warning —",
        "ml warning",
        "note:",
        "introduced fixed type variable(s):",
    )
    return any(prefix.startswith(p) for p in warning_prefixes)


def split_error_and_warning_output(result: ReplResult) -> Tuple[str, str]:
    """
    Split stderr-like output into:
      (error_text, warning_text)

    Success checking only consults the error half.
    """
    raw = get_raw_error_output(result)
    if not raw:
        return "", ""

    lines = raw.splitlines()
    significant = [ln for ln in lines if ln.strip() and not ln.strip().startswith("###")]
    if not significant:
        return "", ""

    # If the first significant line is warning-like, treat the whole diagnostic
    # block as a warning. This covers messages like:
    #   *** Introduced fixed type variable(s): ...
    first_prefix = _normalized_prefix(significant[0])
    if (
        first_prefix.startswith("warning:")
        or first_prefix.startswith("warning -")
        or first_prefix.startswith("warning —")
        or first_prefix.startswith("ml warning")
        or first_prefix.startswith("note:")
        or first_prefix.startswith("introduced fixed type variable(s):")
    ):
        return "", raw.strip()

    warning_lines = []
    error_lines = []
    for line in lines:
        if _is_warning_line(line):
            warning_lines.append(line)
        else:
            error_lines.append(line)

    return "\n".join(error_lines).strip(), "\n".join(warning_lines).strip()


def result_messages(result: Optional[ReplResult]) -> List[Dict[str, str]]:
    """The call's errors and warnings with their severity (REPL-25, D9):
    ``[{"sev": "error" | "warning", "text": ...}]``; [] for no result."""
    if result is None:
        return []
    try:
        msgs = json.loads(str(result.messages_json()))
    except Exception:  # pylint: disable=broad-exception-caught
        raw = get_raw_error_output(result)  # a result without severities: errors only
        return [{"sev": "error", "text": raw}] if raw else []
    return [m for m in msgs if isinstance(m, dict)]


def result_statuses(result: Optional[ReplResult]) -> List[str]:
    """The PIDE status of each of the call's own commands ([] when unknown)."""
    if result is None:
        return []
    try:
        return [str(s) for s in json.loads(str(result.statuses_json()))]
    except Exception:  # pylint: disable=broad-exception-caught
        return []


def has_error_output(result: Optional[ReplResult]) -> bool:
    """A step fails on an error-severity message among its own commands, or an own
    command whose PIDE status is ``failed`` (D9 with I-4 (d)); warnings never fail it.
    The text heuristics (``split_error_and_warning_output``) are off this path."""
    return (any(m.get("sev") == "error" for m in result_messages(result))
            or "failed" in result_statuses(result))


def is_syntax_successful(result: Optional[ReplResult]) -> bool:
    """Check if syntax execution is successful (no error, no failed own command). No result
    (the JVM returned null) is not a success: nothing vouches for the step (round 3, U13)."""
    return result is not None and not has_error_output(result)


def get_error_message(result: Optional[ReplResult]) -> str:
    """The step's error messages (severity error), or a note when an own command failed
    with no error message (D9 with I-4 (d))."""
    errors = [m.get("text", "") for m in result_messages(result) if m.get("sev") == "error"]
    if errors:
        return "\n".join(errors).strip()
    if "failed" in result_statuses(result):
        return "a command of this step failed (PIDE status failed) without an error message"
    return ""


def get_warning_message(result: Optional[ReplResult]) -> str:
    """The step's warning messages (severity warning)."""
    return "\n".join(m.get("text", "") for m in result_messages(result)
                     if m.get("sev") == "warning").strip()


def get_output_message(result: ReplResult) -> str:
    """Get output message from ReplResult."""
    try:
        separated = result.separated_output()
        value = separated.output()
        return "" if value is None else value.strip()
    except Exception:
        return ""


def step_flags(result: object) -> Dict[str, bool]:
    """What a step left, as the backend says (``Repl_Result``): its text is in the node, it
    was inserted at all, its budget expired. False for a result without them (test fakes)."""
    return {k: bool(getattr(result, k, lambda: False)()) for k in ("in_node", "inserted", "timed_out")}
