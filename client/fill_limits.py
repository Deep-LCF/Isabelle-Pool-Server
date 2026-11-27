"""The known limits of the server's sorry check: Isabelle's own blind spots under design (A) of
the replacement round (owner, 2026-11-24, "Adapte A"; CONTRACT §5).

The check reads Isabelle's own two records: per filled hole (a fill row, an interactive
Sledgehammer suggestion), the oracles of the found proof's own closed theorem; per lemma, after
the final load of ``patched_text``, the lemma's record plus any ``sorry`` left in its text. What
those records cannot show is listed here, once. The LSP MCP's ``isabelle_fill_sorries``
description is generated from this list at import; the server's IPS_Sorry_Check.ML, CLAUDE.md,
``client/execution.py`` and the docs point here. No other copy is kept.

Standard library only: the client package stays httpx-only and imports no server code."""

from __future__ import annotations

from typing import Tuple

FILL_CHECK_LIMITS: Tuple[str, ...] = (
    "A proof that failed cannot be read: a found proof that uses a fact whose own proof failed is "
    "not proved (its row reads `error`, \"could not be read: …\" with Isabelle's line; an "
    "interactive suggestion is listed in `rests_on_sorry` as unchecked), and a lemma that holds a "
    "failed proof reads `cannot_be_read`.",
    "A `sorry` that an `obtain`, `consider`, case-premise or `subgoal`-premise assumption carries "
    "shows only at the lemma: a found proof that uses that assumption is proved (an interactive "
    "suggestion is offered), as Isabelle accepts the step, and its lemma reads `rests_on_sorry`.",
    "A `sorry` that no stored result uses (an unused `have … sorry`) has no record: the lemma "
    "reads `rests_on_sorry` from its text (`sorry_lines`).",
    "An unnamed lemma stores no fact, so Isabelle keeps no record of it to read: it reads "
    "`cannot_be_read` with `cause: unnamed` (name it to have it read), or `rests_on_sorry` when a "
    "`sorry` is left in its text; the strict mode refuses an unnamed goal at the door.",
)


def limits_text() -> str:
    """The list as one numbered paragraph, the form a tool description carries."""
    return ("Known limits of the check (Isabelle's own blind spots; the one list is "
            "client/fill_limits.py): "
            + " ".join(f"({i}) {item}" for i, item in enumerate(FILL_CHECK_LIMITS, 1)))
