"""The fill job's step model: one sledgehammer run's result and the outcome words a row takes
beyond sledgehammer's own (``SH_*``), shared by the job, its stages and its results."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from server.app.automation.sledgehammer_results import SH_ERROR, classify_sledgehammer
from server.app.smallstep.unicode_normaliser import ascii_output

OUTCOME_SKIPPED = "skipped"
OUTCOME_PENDING = "pending"  # a status snapshot only: not reached yet while the job runs
OUTCOME_PARTIAL = "partial"


@dataclass
class StepResult:
    """One sledgehammer run on one subgoal."""

    subgoal: int
    outcome: str
    method: Optional[str] = None
    ms: int = 0
    lines: List[str] = field(default_factory=list)
    subgoals: int = -1  # the host goal's subgoal count as the backend reported it
    reason: Optional[str] = None  # for a skipped step: why (e.g. max_total_s while parked)
    checked: Optional[str] = None  # the whole replacement its check accepted
    cut_by: Any = None  # a skipped step: the end that cut it (a fill_ends word)


def _classify_step(reply: Dict[str, Any]) -> StepResult:
    """One ``sledgehammer_at_command`` reply → outcome/method (``classify_sledgehammer``)."""
    lines = [str(l) for l in (reply.get("results") or [])]
    error = str(reply.get("error")) if reply.get("error") else None
    outcome, method = classify_sledgehammer(lines, error=error)
    return StepResult(
        0,
        outcome,
        ascii_output(method),
        lines=lines or ([error] if error else []),
        reason=error if outcome == SH_ERROR else None,
    )  # the row says why
