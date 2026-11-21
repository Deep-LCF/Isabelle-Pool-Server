"""Result schema, JSONL recording, timing and token aggregation.

Schema follows horizontal-comparison-framework/Framework.md exactly.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any


@dataclass
class AttemptResult:
    # Dimensions
    system: str
    problem: str
    repeat: int
    model_id: str = ""
    model_provider: str = ""
    model_temperature: float = 0.0
    variant: str = (
        "baseline"  # prompt/tool variant (--prompt-variant); "baseline" = the fixed prompt
    )

    # Outcome
    arbiter_solved: bool = False         # ground truth — used in headline numbers
    # With every score (review REVIEW_FULL_OPERATION §5, audit F7): the verifying server's mode
    # (on a permissive server a final file with ML can forge its own verdict). None: the
    # arbiter never reached the server.
    arbiter_ml_mode: str | None = None
    # The arbiter gave no verdict (a refused or failed server call, a timeout): not "unsolved",
    # and left out of pass@1 (results round B2, verify M-N3).
    arbiter_no_verdict: bool = False
    # The attempt crashed before the agent's first round (the timer never started): no
    # verdict on the system, counted apart and left out of pass@1 (owner, 2026-11-21,
    # decision 9; re-audit EVAL2-2). The arbiter is not asked.
    setup_failed: bool = False
    agent_claimed_solved: bool = False   # MCP's own signal (for agreement analysis)

    # Effort
    rounds: int = 0
    n_tool_calls: int = 0
    n_truncated_rounds: int = 0          # rounds cut at max_tokens (finish_reason=length)
    n_nudge_rounds: int = 0              # no-tool-call rounds answered with a harness nudge
    # (productive rounds = rounds - n_nudge_rounds)

    # Latency
    wall_s: float = 0.0                  # PRIMARY: full attempt wall-clock
    setup_s: float | None = None         # attempt start → timer start (excluded from wall_s;
    # makes the warm/cold setup asymmetry visible)
    first_tool_s: float | None = None    # duration of the first MCP tool call (warmup proxy)
    prover_s: float | None = None        # SECONDARY: summed MCP tool/eval time
    round_latencies: list[float] = field(default_factory=list)
    model_s: float | None = None         # DERIVED/optional: ≈ wall_s - prover_s

    # Token usage
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0               # cached prompt tokens (subset of input_tokens)

    # Bookkeeping
    final_thy_path: str | None = None
    error: str | None = None
    # Which run, when, and under which arbiter rule (re-audit EVAL2-5; decision 9's run
    # folders): None on rows written before 2026-11-21 (legacy rows).
    run_id: str | None = None
    recorded_at: str | None = None
    arbiter_rule: str | None = None

    def finalize(self) -> None:
        """Recompute derived fields after all primary fields are populated."""
        self.total_tokens = self.input_tokens + self.output_tokens
        if self.prover_s is not None and self.wall_s > 0:
            self.model_s = round(self.wall_s - self.prover_s, 2)

    def to_json(self) -> str:
        self.finalize()
        return json.dumps(asdict(self), default=str)


class Timer:
    """Simple wall-clock timer for a full attempt."""

    def __init__(self):
        self.t0: float | None = None
        self.t1: float | None = None

    def start(self) -> None:
        self.t0 = time.time()

    def stop(self) -> float:
        self.t1 = time.time()
        return self.elapsed()

    def elapsed(self) -> float:
        if self.t0 is None:
            return 0.0
        return (self.t1 or time.time()) - self.t0


class TokenAggregator:
    def __init__(self):
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_tokens = 0

    def add(self, usage: dict[str, int]) -> None:
        self.input_tokens += usage.get("input_tokens", 0)
        self.output_tokens += usage.get("output_tokens", 0)
        self.cached_tokens += usage.get("cached_tokens", 0)


#: A run folder's manifest (decision 9, ``common.rundir``), beside its ``results.jsonl``.
MANIFEST = "manifest.json"


def read_manifest(folder: Path) -> dict[str, Any] | None:
    """The manifest of a run folder; None for a folder with none (legacy rows)."""
    path = Path(folder) / MANIFEST
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "unreadable"}
    return data if isinstance(data, dict) else {"status": "unreadable"}


def append_result(path: Path, result: AttemptResult) -> None:
    """Append the row, stamped with the time it was written and, in a run folder (a
    ``manifest.json`` beside ``path``), with the run's id."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if result.recorded_at is None:
        result.recorded_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if result.run_id is None:
        manifest = read_manifest(path.parent)
        if manifest is not None:
            result.run_id = manifest.get("run_id")
    with open(path, "a", encoding="utf-8") as f:
        f.write(result.to_json() + "\n")


#: A run folder's attempts that a stop left unscored (decision 9, resume): each row is the
#: attempt's result with no verdict, its final file kept beside it. ``--resume`` scores them.
PENDING = "pending.jsonl"


def append_pending(results_path: Path, result: AttemptResult) -> None:
    """Keep a stopped attempt as unscored, beside the run's ``results.jsonl``."""
    path = Path(results_path).parent / PENDING
    with open(path, "a", encoding="utf-8") as f:
        f.write(result.to_json() + "\n")


def write_pending(results_path: Path, rows: list[AttemptResult]) -> None:
    """Replace the run's unscored attempts with ``rows`` (none: the file goes)."""
    path = Path(results_path).parent / PENDING
    if not rows:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(r.to_json() + "\n" for r in rows), encoding="utf-8")
    tmp.replace(path)


_FIELDS = {f.name for f in fields(AttemptResult)}


def load_results(path: Path) -> list[AttemptResult]:
    rows: list[AttemptResult] = []
    if not path.exists():
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            # fields this version no longer has (the gate's, removed 2026-11-20) are dropped
            rows.append(AttemptResult(**{k: v for k, v in row.items() if k in _FIELDS}))
    return rows
