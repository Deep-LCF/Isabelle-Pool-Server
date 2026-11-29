"""Request and response models of the server-side ``fill_sorries`` job (``routes/fill.py``:
start, status, cancel)."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from server.app.core.config import Memory, Timeouts
from server.app.strict.input_guards import reject_code_execution

from .answer_fields import (
    ANSWER_RETRY,
    ANSWER_STATE,
    TIMEOUT_HEAP_MB,
    TIMEOUT_MEMORY_STATE,
    TIMEOUT_PROBE_AGE,
)


class FillSorriesRequest(BaseModel):  # pylint: disable=too-few-public-methods
    """Submit a proof with ``sorry``s for the server-side sledgehammer job."""

    text: str = Field(description="The proof text; every `sorry` command becomes a target.")
    mode: Literal["document"] = Field(
        default="document",
        description="document: load the text as the whole document (the only mode).",
    )
    timeout_s: int = Field(
        default=Memory.FILL_TIMEOUT_S,
        ge=1,
        le=Timeouts.SLEDGEHAMMER_MAX_S,
        description="Isabelle sledgehammer budget per subgoal (1–300 s).",
    )
    max_total_s: float = Field(
        default=Memory.FILL_MAX_TOTAL_S,
        ge=1.0,
        le=3600.0,
        description="Wall bound of the whole job, including time parked.",
    )
    load_timeout: float = Field(
        default=120.0,
        ge=1.0,
        le=Timeouts.REQUEST_CAP_S,
        description="Budget for loading/verifying the text (capped like every request budget).",
    )
    provers: Optional[str] = Field(
        default=None,
        pattern=r"^[a-z0-9_]+( [a-z0-9_]+)*$",
        description="Optional space-separated prover names (Isabelle default when omitted).",
    )
    # staged fill: cheap closers first, a verdict per failed sorry,
    # a structured retry, mechanical splitting, and parallel sessions
    try0_s: int = Field(
        default=5,
        ge=0,
        le=Timeouts.FILL_TRY0_MAX_S,
        description="try0 (simp/auto/blast/linarith/...) budget per method before sledgehammer; "
        "0 = off.",
    )
    nitpick_s: int = Field(
        default=10,
        ge=0,
        le=Timeouts.FILL_NITPICK_MAX_S,
        description="nitpick budget on a sorry try0 could not close; a genuine counterexample "
        "marks it `false`; 0 = off.",
    )
    isar: bool = Field(
        default=True,
        description="Retry once with isar_proofs=true when a prover found a proof the one-liner "
        "could not reconstruct.",
    )
    split: bool = Field(
        default=True,
        description="Split a failed sorry whose conclusion is a "
        "conjunction/universal/implication/iff/bounded-universal "
        "into `intro` leaves and attack them in a second pass.",
    )
    parallel: int = Field(
        default=1,
        ge=1,
        le=8,
        description="Sessions working the sorries concurrently (siblings with the same imports; "
        "bounded by the sledgehammer slots).",
    )

    @field_validator("text")
    @classmethod
    def _no_code_execution(cls, v: str) -> str:
        # routes/fill.py hands `text` to the session itself (load_document /
        # verify_chunk), so the validators of the other text models never see
        # it: without this check, this route would accept ML and
        # axiomatization with the guard on.
        return reject_code_execution(v, what="fill text")


class FillEta(BaseModel):
    """The job's estimated time still to run (s)."""

    worst: float = Field(description="Every remaining step at its full budget, and the check.")
    typical: float = Field(description="At a typical step's time.")


class FillJobBody(BaseModel):  # pylint: disable=too-many-instance-attributes
    """A fill job's status body (``fill/fill_results.status_body``) with the server's sledgehammer
    slots at the time. Every field is in every job's body; only what a route says is absent can
    be (a DELETE with no job answers ``cancelled`` and ``status: none``)."""

    status: Optional[str] = Field(
        default=None, description="queued | running | done | cancelled | error (none: no job)."
    )
    stopping: Optional[bool] = Field(
        default=None,
        description="The job is being stopped: no step starts, eta_s is 0; poll, do not resubmit.",
    )
    n: Optional[int] = Field(default=None, description="The sorries the job works on.")
    done: Optional[int] = Field(default=None, description="The rows settled so far.")
    filled: Optional[int] = Field(default=None, description="The rows proved with a method.")
    current: Optional[int] = Field(
        default=None, description="The index into the targets of the step in progress."
    )
    pass_: Optional[int] = Field(
        default=None,
        alias="pass",
        description="1, or 2 from the split pass's reload on (and from the final load).",
    )
    queue_position: Optional[int] = Field(
        default=None, description="The step's place in the sledgehammer slots' queue; -1: none."
    )
    parked: Optional[bool] = Field(
        default=None, description="A step waits for memory (no new solver at critical)."
    )
    parked_reason: Optional[str] = None
    parked_since: Optional[float] = Field(default=None, description="Since when (epoch s).")
    elapsed_s: Optional[float] = Field(
        default=None, description="Wall time since the job was submitted, parking included."
    )
    eta_s: Optional[FillEta] = Field(default=None, description="Null while parked.")
    results: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="One row per sorry, in the text's order (``fill_results.row_body``): index, "
        "node_line, line, host_kind, subgoals, outcome, method, reason, stage, goal, shape, "
        "split, nitpick, probe_ms, rests_on, confirmed, oracles, tried, cut_by and per_subgoal "
        "[{i, outcome, method, ms}]; a split row also has its leaves.",
    )
    patched_text: Optional[str] = Field(
        default=None, description="The submitted text with every proof the job kept."
    )
    error: Optional[str] = None
    stopped_by: Optional[str] = Field(
        default=None,
        description="Null when the job ended by itself; else memory_error, cancel, release, "
        "close, reap or session_lost (``fill/fill_ends.py``).",
    )
    memory_scope: Optional[str] = Field(
        default=None,
        description="Which memory ran out when a memory error stopped the job: prover_cap, "
        "container or gateway.",
    )
    split_end: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Null, or why the split pass ended early: cause, reason, and the facts of "
        "a timed-out reload (memory_state, heap_mb, probe_age_s, memory_record).",
    )
    sledgehammer_peak_mb: Optional[float] = Field(
        default=None, description="The peak memory of the job's solvers (MB)."
    )
    stages: Optional[Dict[str, int]] = Field(
        default=None,
        description="How many rows each stage settled, keyed by the stage's name; open: none.",
    )
    parallel: Optional[int] = Field(default=None, description="The sessions that worked the job.")
    final_check: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Null before the final load of patched_text; then {status, loads, reason, "
        "cause, document_holds_patched_text, note} (``fill/fill_final.py``).",
    )
    lemmas: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Null until the final load; then one verdict per goal statement of "
        "patched_text: {name, line, verdict, cause, rests_on, sorry_lines, oracles, error}.",
    )
    sledgehammer_slots: Optional[int] = Field(
        default=None, description="The server's sledgehammer slots."
    )
    sledgehammer_running: Optional[int] = None
    sledgehammer_waiting: Optional[int] = None
    sledgehammer_parked_reason: Optional[str] = None
    sampled_at: Optional[float] = Field(
        default=None, description="When the slots were read (epoch s)."
    )


class FillStatusResponse(FillJobBody):
    """``GET …/fill_sorries``: the session's job."""


class FillStartResponse(FillJobBody):
    """``POST …/fill_sorries`` (202): the job's first body, and how the text loaded."""

    load_success: Optional[bool] = Field(default=None, description="The text loaded cleanly.")
    load_error: Optional[str] = Field(
        default=None,
        description="Why it did not: the report's error or its first failing command (the job "
        "still runs on it).",
    )


class FillNoSorryResponse(BaseModel):
    """``POST …/fill_sorries`` (200): the text holds no sorry, so no job was started."""

    status: str = Field(description="done.")
    n: int
    done: int
    filled: int
    results: List[Dict[str, Any]]
    patched_text: str = Field(description="The submitted text.")
    eta_s: FillEta
    load_success: bool
    load_error: Optional[str] = None
    state: Optional[str] = Field(
        default=None, description=ANSWER_STATE + " Present only when the load timed out."
    )
    retry: Optional[str] = Field(
        default=None, description=ANSWER_RETRY + " Present only when the load timed out."
    )
    memory_state: Optional[str] = Field(default=None, description=TIMEOUT_MEMORY_STATE)
    heap_mb: Optional[float] = Field(default=None, description=TIMEOUT_HEAP_MB)
    probe_age_s: Optional[float] = Field(default=None, description=TIMEOUT_PROBE_AGE)


class _Cancelled(BaseModel):
    cancelled: bool = Field(description="A running job was cancelled by this call.")


class FillCancelResponse(FillJobBody, _Cancelled):
    """``DELETE …/fill_sorries``: the job's body after the cancel. pydantic takes the fields of
    the last base first, so ``cancelled`` comes first, as the route builds the answer."""

    state: Optional[str] = Field(
        default=None,
        description=ANSWER_STATE + " Present only when the job's last step still runs on the "
        "session (unknown).",
    )
    retry: Optional[str] = Field(
        default=None, description=ANSWER_RETRY + " Present only then (check_state)."
    )
    note: Optional[str] = Field(
        default=None, description="Present only then: what it means for the next call."
    )
