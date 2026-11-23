"""Patching a fill job's text: the replacement text of a proved ``sorry`` and the patch of the
submitted text (review B5, B6), moved out of fill_sorries.py at its 600-line cap (second fix
round), with the positions the final check needs: where each replacement starts in the patched
text, and the command before it in that text's report (``host_in``)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from server.app.core.logging import get_logger
from server.app.services import fill_stages

logger = get_logger(__name__)


_SINGLE_METHOD_RE = re.compile(r"^(?:(using\s+.+?)\s+)?(by|apply)\s+(.+)$", re.S)
_TOP_LEVEL_GROUPS_RE = re.compile(r"\)\s*\(")


def _split_method(text: str) -> Optional[Tuple[Optional[str], str, str]]:
    """``(using-clause | None, keyword, method)`` for a single-method proof text
    (``by m``, ``using f by m``, ``apply m``); None for anything else — e.g. a
    two-method ``by (m1) (m2)`` — which is left unpatched (review B5)."""
    m = _SINGLE_METHOD_RE.match(text.strip())
    if not m:
        return None
    using, kw, method = m.group(1), m.group(2), m.group(3).strip()
    if _TOP_LEVEL_GROUPS_RE.search(method):
        return None
    return using, kw, method


def _locate_sorry(line_text: str, col: int) -> Optional[Tuple[int, int]]:
    """Start/end offsets of the ``sorry`` token on a line: at the reported column
    when the slice is literally ``sorry`` (review B6: the column unit may differ
    for symbol-bearing lines), else the first ``sorry`` token at or after the
    column, else the first on the line."""
    tok = re.compile(r"(?<![A-Za-z0-9_'])sorry(?![A-Za-z0-9_'])")
    if col >= 1 and line_text[col - 1 : col - 1 + 5] == "sorry":
        return col - 1, col + 4
    for m in tok.finditer(line_text):
        if m.start() >= max(0, col - 1):
            return m.start(), m.end()
    first = tok.search(line_text)
    return (first.start(), first.end()) if first else None


def replacement_for(subgoals: int, methods: List[str]) -> Optional[str]:
    """The text that replaces a ``sorry`` once all its subgoals are proved, or
    None when the methods are not patchable (review B5).

    - one subgoal and a ``by``/``using … by`` form: the method text verbatim;
    - otherwise an ``apply`` chain, one per subgoal, then ``done``: ``by m`` →
      ``apply m``, ``using f by m`` → ``using f apply m``, ``apply m`` verbatim;
      any multi-method form → None.
    """
    if subgoals < 1 or len(methods) != subgoals:
        return None
    if subgoals == 1 and fill_stages.is_isar_proof(methods[0]):
        return methods[0].strip()  # sledgehammer's structured proof (isar stage), verbatim
    parts = [_split_method(m) for m in methods]
    if any(p is None for p in parts):
        return None
    if subgoals == 1 and parts[0] is not None and parts[0][1] == "by":
        return methods[0].strip()
    steps = []
    for using, _kw, method in parts:  # type: ignore[misc]
        steps.append(f"{using} apply {method}" if using else f"apply {method}")
    return "\n".join(steps + ["done"])


def build_patch(
    text: str, targets: List[Any], replacements: Dict[int, str]
) -> Tuple[str, List[int]]:
    """``(patched_text, unpatchable target indices)``: each target with a
    replacement has its ``sorry`` token replaced in place (continuation lines of
    a multi-line replacement get the sorry line's indentation)."""
    lines = text.split("\n")
    unpatchable: List[int] = []
    # patch bottom-up / right-to-left so earlier offsets stay valid
    for t in sorted(targets, key=lambda x: (x.line, x.col), reverse=True):
        rep = replacements.get(t.index)
        if rep is None:
            continue
        if not 1 <= t.line <= len(lines):
            unpatchable.append(t.index)
            continue
        span = _locate_sorry(lines[t.line - 1], t.col)
        if span is None:
            unpatchable.append(t.index)
            continue
        s, e = span
        indent_m = re.match(r"[ \t]*", lines[t.line - 1])
        indent = indent_m.group(0) if indent_m else ""
        rep_lines = rep.split("\n")
        rep_text = "\n".join([rep_lines[0]] + [indent + l for l in rep_lines[1:]])
        lines[t.line - 1] = lines[t.line - 1][:s] + rep_text + lines[t.line - 1][e:]
    return "\n".join(lines), sorted(unpatchable)


def replacement_lines(targets: List[Any], replacements: Dict[int, str],
                      unpatchable: List[int]) -> Dict[int, Tuple[int, bool]]:
    """Where each patched target's replacement starts in ``build_patch``'s text: ``{index: (line,
    reliable)}``. Each replacement keeps its own line and moves every later one down by the lines it
    adds. ``reliable`` is False when an earlier replacement sits on the same submitted line, which
    moves the columns of what follows it there (rare: the column is then not the report's)."""
    out: Dict[int, Tuple[int, bool]] = {}
    shift, seen_lines = 0, set()
    for t in sorted(targets, key=lambda x: (x.line, x.col)):
        rep = replacements.get(t.index)
        if rep is None or t.index in unpatchable:
            continue
        out[t.index] = (t.line + shift, t.line not in seen_lines)
        seen_lines.add(t.line)
        shift += rep.count("\n")
    return out


def _start(cmd: Dict[str, Any]) -> Tuple[int, int]:
    col = int((((cmd.get("range") or {}).get("start") or {}).get("col")) or 0)
    return int(cmd.get("line", 0) or 0), col


def host_in(commands: List[Dict[str, Any]], line: int, col: int) -> Optional[int]:
    """The report index of the last command that starts before ``(line, col)`` (the replacement's
    first command starts there): the host a replacement continues, in a patched text's report."""
    host = None
    for cmd in commands or []:
        if _start(cmd) < (line, col):
            host = int(cmd.get("i", -1))
        else:
            break
    return host


def subgoal_at(commands: List[Dict[str, Any]], line: int) -> Optional[int]:
    """The report index of the ``subgoal`` command on ``line`` (a split leaf's host)."""
    for cmd in commands or []:
        if int(cmd.get("line", 0) or 0) == line and cmd.get("kind") == "subgoal":
            return int(cmd.get("i", -1))
    return None


# --------------------------------------------------------------- targets
# (moved from fill_sorries.py at its 600-line cap, third fix round)


@dataclass
class SorryTarget:
    """One `sorry` of the submitted text and the command whose state is its goal."""

    index: int  # the sorry command's report index
    host_index: int  # the command before it (its result state = the open goal)
    line: int  # 1-based line in the SUBMITTED text (chunk-relative)
    node_line: int
    col: int  # 1-based start column of the sorry (Line.Document units)
    end_col: int
    host_kind: str


def extract_targets(commands: List[Dict[str, Any]]) -> List[SorryTarget]:
    """Every ``sorry`` command of a chunk report with its host (the previous
    reported command). A ``sorry`` without a predecessor in the report (first
    command) has no goal to attack and is skipped with a log line."""
    out: List[SorryTarget] = []
    prev: Optional[Dict[str, Any]] = None
    for cmd in commands or []:
        if cmd.get("kind") == "sorry":
            if prev is None:
                logger.warning(
                    "sorry at report index %s has no host command; skipped",
                    cmd.get("i"),
                )
            else:
                rng = cmd.get("range") or {}
                start = rng.get("start") or {}
                end = rng.get("end") or {}
                out.append(
                    SorryTarget(
                        index=int(cmd.get("i", -1)),
                        host_index=int(prev.get("i", -1)),
                        line=int(cmd.get("line", 0) or 0),
                        node_line=int(cmd.get("node_line", 0) or 0),
                        col=int(start.get("col", 0) or 0),
                        end_col=int(end.get("col", 0) or 0),
                        host_kind=str(prev.get("kind", "")),
                    )
                )
        prev = cmd
    return out
