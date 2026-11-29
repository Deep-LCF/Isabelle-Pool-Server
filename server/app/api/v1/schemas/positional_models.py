"""Response models of the line-based read-only queries (``routes/positional.py``: the command at
a line, the goals, hover, definition), with the positions and ranges a chunk report's commands
carry too."""

from typing import List, Optional

from pydantic import BaseModel, Field


class Position(BaseModel):
    line: int = Field(description="1-based line.")
    col: int = Field(description="1-based column (UTF-16 units, i.e. LSP columns).")


class CommandRange(BaseModel):
    start: Position
    end: Position


class LocatedCommand(BaseModel):
    """A command located by a line-based read-only query (jEdit cursor semantics:
    comment/blank lines resolve to the nearest preceding non-ignored command)."""

    kind: str = Field(description="Command keyword, e.g. 'have', 'lemma', 'by'.")
    source: str = Field(description="Source text of the command.")
    range: Optional[CommandRange] = Field(
        default=None, description="1-based line/column extent (node-absolute)."
    )


class CommandAtLineResponse(BaseModel):
    """Read-only query: the command containing a 1-based line of the current node.
    Snapshot-based (no edits, no ML probes); consumed by the LSP-like file-sync mode."""

    found: bool
    kind: Optional[str] = None
    source: Optional[str] = None
    range: Optional[CommandRange] = None
    error: Optional[str] = None


class GoalsResponse(BaseModel):
    """Read-only query: rendered goal state before/after the command containing a
    1-based line. State messages only exist with show_states on
    (ISABELLE_SHOW_STATES, default true); with it off the goal lists are empty.
    `goals_after` is the command's last state message as one raw text element (no
    subgoal splitting); `goals_before` likewise for the previous non-ignored command."""

    found: bool
    command: Optional[LocatedCommand] = None
    goals_before: List[str] = Field(default_factory=list)
    goals_after: List[str] = Field(default_factory=list)
    error: Optional[str] = None


class HoverResponse(BaseModel):
    """Hover info at a 1-based line/col (UTF-16 columns). Snapshot + Rendering —
    no evaluation. `contents` are the tooltip entries (entity kind, type, docs)."""

    found: bool
    range: Optional[CommandRange] = None
    contents: List[str] = Field(default_factory=list)
    error: Optional[str] = None


class DefinitionTarget(BaseModel):
    """One go-to-definition target. kind=file → file/line/col(/end_*); kind=node →
    node + start_line/end_line (entity defined in the entry document itself);
    kind=path → file only (loaded-file references); kind=command_id → unresolved."""

    kind: str
    file: Optional[str] = None
    line: Optional[int] = None
    col: Optional[int] = None
    end_line: Optional[int] = None
    end_col: Optional[int] = None
    node: Optional[str] = None
    start_line: Optional[int] = None
    id: Optional[str] = None


class DefinitionResponse(BaseModel):
    found: bool
    targets: List[DefinitionTarget] = Field(default_factory=list)
    error: Optional[str] = None
