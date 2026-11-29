"""Request and response models of the server-side ``fill_sorries`` job (``routes/fill.py``:
start, status, cancel).

The job's words are typed: the code's enums where it has them (``StoppedBy``, ``CheckCause`` of
``fill/fill_ends.py``), else a ``Literal`` of the words the fill code writes into that field
(``tests/api/test_fill_words.py`` ties each list to the code). A model declares the fields in the
order the code builds them, so an answer is written as it was built."""

from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator

from server.app.core.config import Memory, Timeouts
from server.app.fill.fill_ends import CheckCause, StoppedBy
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


#: A fill job's status (``fill/fill_sorries.FillJob.status``).
FillJobStatus = Literal["queued", "running", "done", "cancelled", "error"]
#: A row's or a split leaf's outcome (both are a ``TargetResult``): Sledgehammer's words
#: (``automation/sledgehammer_results.SH_*``) and the fill job's own (``OUTCOME_*`` of
#: ``fill/fill_model.py``, ``fill/fill_splits.py`` and ``sorry_check/fill_checks.py``).
FillOutcome = Literal[
    "proved",
    "none",
    "timeout",
    "error",
    "not_run",
    "rests_on_sorry",
    "skipped",
    "pending",
    "partial",
    "false",
    "split",
]
#: One Sledgehammer step's outcome (a ``StepResult``): Sledgehammer's words, or ``skipped``.
FillStepOutcome = Literal[
    "proved", "none", "timeout", "error", "not_run", "rests_on_sorry", "skipped"
]
#: The stage that settled a row (``fill/fill_splits.STAGE_*``, and ``nitpick``).
FillStage = Literal["try0", "sledgehammer", "isar", "split", "nitpick"]
#: The end that cut some of a row's work (``fill/fill_ends.py``): every ``StoppedBy`` word, and
#: the ``CheckCause`` words that cut work (``max_total_s``, ``job_error``, ``load_failed``).
FillCutBy = Literal[
    "memory_error",
    "cancel",
    "release",
    "close",
    "reap",
    "session_lost",
    "max_total_s",
    "job_error",
    "load_failed",
]
#: The final check's status (``fill/fill_final.py``, ``fill/fill_rows.ended_record``).
FillCheckStatus = Literal[
    "running", "not_run", "not_needed", "not_confirmed", "confirmed", "dropped"
]
#: A lemma's verdict and why it cannot be read (``sorry_check/fill_lemmas.py``).
FillLemmaVerdict = Literal["proved", "rests_on_sorry", "cannot_be_read"]
FillLemmaCause = Literal["failed_proof", "unnamed", "read_failed"]

_OUTCOME = (
    "proved (its proof is in patched_text) | none (no proof found) | timeout | error (reason "
    "says why) | not_run (no open goal) | rests_on_sorry (the proof found rests on a sorry) | "
    "skipped (not tried; reason says why) | pending (not reached yet, while the job runs) | "
    "partial (not every subgoal proved, or no replacement could be patched) | false (nitpick "
    "found a genuine counterexample) | split (a split skeleton: kept with the leaves proved)."
)
_STAGE = "The stage that settled it: try0 | sledgehammer | isar | split | nitpick; null: none ran."
_LEAF_STAGE = (
    "The stage that settled it: try0 | sledgehammer | isar | nitpick (a leaf is not split "
    "again); null: none ran."
)
_CUT_BY = (
    "The end that cut some of its work (fill/fill_ends.py): a stopped_by word, or max_total_s, "
    "job_error, load_failed; null when nothing of it was cut. A caller reads this, never reason."
)
_CONFIRMED = "The final load's word on its proof: true, false (dropped), null (no load covered it)."


class FillStep(BaseModel):
    """One Sledgehammer step of a row, on one subgoal."""

    i: int = Field(description="The subgoal (1-based).")
    outcome: FillStepOutcome = Field(
        description="proved | none | timeout | error | not_run | rests_on_sorry | skipped (the "
        "step did not run). A row that is not proved after a proof was found shows its own "
        "outcome here instead of proved."
    )
    method: Optional[str] = Field(description="The method a proved step found.")
    ms: int = Field(description="The step's wall time (ms).")


class FillSplit(BaseModel):
    """A split row's leaves."""

    k: int = Field(description="The leaves the split made.")
    proved: int = Field(description="The leaves proved.")


class FillLeaf(BaseModel):
    """One leaf of a split row (``fill/fill_results._leaf_rows``)."""

    leaf: int = Field(description="The leaf's number in its split (1-based).")
    outcome: FillOutcome = Field(description=_OUTCOME + " A leaf is never split.")
    method: Optional[str] = Field(description="The leaf's proof.")
    reason: Optional[str] = Field(description="Why it is not proved, in words.")
    stage: Optional[FillStage] = Field(description=_LEAF_STAGE)
    goal: str = Field(description="The leaf's goal, one line.")
    nitpick: Optional[str] = Field(
        description="Nitpick's verdict: genuine | quasi_genuine | potential | none | unknown | "
        "error, or not_run (the probe did not run); null: nitpick did not run."
    )
    rests_on: List[str] = Field(description="The sorried theorems its refused proofs used.")
    oracles: List[str] = Field(description="Another oracle than skip_proof its proof rests on.")
    confirmed: Optional[bool] = Field(description=_CONFIRMED)
    tried: bool = Field(description="A stage settled it or a step answered on it.")
    cut_by: Optional[FillCutBy] = Field(description=_CUT_BY)


class FillRow(BaseModel):  # pylint: disable=too-many-instance-attributes
    """One row of a fill job: one ``sorry`` of the text, in the text's order
    (``fill/fill_results.row_body``)."""

    index: int = Field(description="The sorry command's report index.")
    node_line: int = Field(description="The sorry's line in the theory node.")
    line: int = Field(description="The sorry's line in the submitted text (1-based).")
    host_kind: str = Field(description="The kind of the command before the sorry (its host).")
    subgoals: int = Field(description="The host goal's subgoals; -1: not known yet.")
    outcome: FillOutcome = Field(description=_OUTCOME)
    method: Optional[str] = Field(description="The replacement patched_text holds for it.")
    reason: Optional[str] = Field(description="Why it is not proved, in words.")
    stage: Optional[FillStage] = Field(description=_STAGE)
    goal: str = Field(description="The goal, one line (empty when the probe did not run).")
    shape: str = Field(
        description="The conclusion's top connective (conj | all | imp | iff | ball | atom)."
    )
    split: Optional[FillSplit] = Field(description="A split row's leaves; null for any other row.")
    nitpick: Optional[str] = Field(
        description="Nitpick's verdict: genuine | quasi_genuine | potential | none | unknown | "
        "error, or not_run (the probe did not run); null: nitpick did not run."
    )
    probe_ms: int = Field(description="The try0 and nitpick probe's wall time (ms).")
    rests_on: List[str] = Field(description="The sorried theorems its refused proofs used.")
    confirmed: Optional[bool] = Field(description=_CONFIRMED)
    oracles: List[str] = Field(description="Another oracle than skip_proof its proof rests on.")
    tried: bool = Field(description="A stage settled it or a step answered on it.")
    cut_by: Optional[FillCutBy] = Field(description=_CUT_BY)
    per_subgoal: List[FillStep] = Field(description="Its Sledgehammer steps, one per subgoal.")
    leaves: Optional[List[FillLeaf]] = Field(
        default=None,
        description="Only on a split row whose split pass found its leaves: one per leaf.",
    )


class FillFinalCheck(BaseModel):
    """The final load of patched_text (``fill/fill_final.py``)."""

    memory_state: Optional[str] = Field(
        default=None,
        description="Only after a load that timed out: the memory tier (ok | warning | "
        "critical | unknown) when it ended.",
    )
    heap_mb: Optional[Union[float, int]] = Field(
        default=None,
        description="Only then: the prover's latest ML heap (MB), null when none was read.",
    )
    probe_age_s: Optional[Union[float, int]] = Field(
        default=None, description="Only then: the age (s) of that heap reading."
    )
    memory_record: Optional[str] = Field(
        default=None,
        description="Only when Poly/ML's record of the load could not be read: unreadable.",
    )
    status: FillCheckStatus = Field(
        description="running | not_run | not_needed (nothing kept to confirm) | not_confirmed | "
        "confirmed (every kept proof loaded) | dropped (a second load confirmed the text after "
        "the first dropped a proof)."
    )
    loads: int = Field(description="The loads that began.")
    reason: Optional[str] = Field(description="Why it did not run or confirm, in words.")
    cause: Optional[CheckCause] = Field(
        description="Why it did not run or confirm (fill/fill_ends.CheckCause); null when it "
        "confirmed or was not needed. A caller reads this, never reason."
    )
    document_holds_patched_text: Optional[bool] = Field(
        description="The session's document holds patched_text; null while the load runs."
    )
    note: str = Field(description="What the session's document holds, in words.")


class FillLemma(BaseModel):
    """One goal statement of patched_text, as Isabelle's record reads it after the final load
    (``sorry_check/fill_lemmas.py``)."""

    name: Optional[str] = Field(description="The names it binds; null for an unnamed one.")
    line: int = Field(description="Its line in patched_text.")
    verdict: FillLemmaVerdict = Field(
        description="proved | rests_on_sorry (its record holds skip_proof, or a sorry is left "
        "in its text) | cannot_be_read (cause says why)."
    )
    cause: Optional[FillLemmaCause] = Field(
        description="Only for cannot_be_read: failed_proof | unnamed | read_failed; else null."
    )
    rests_on: List[str] = Field(description="The sorried theorems the record names.")
    sorry_lines: List[int] = Field(description="The lines of the sorry commands left in it.")
    oracles: List[str] = Field(description="Another oracle than skip_proof its record holds.")
    error: Optional[str] = Field(description="Why it cannot be read, with Isabelle's error.")


class _JobStatus(BaseModel):
    status: Optional[FillJobStatus] = Field(
        default=None, description="queued | running | done | cancelled | error."
    )


class _JobFields(BaseModel):  # pylint: disable=too-many-instance-attributes
    """Every field of a fill job's body after its status."""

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
    results: Optional[List[FillRow]] = Field(
        default=None, description="One row per sorry, in the text's order."
    )
    patched_text: Optional[str] = Field(
        default=None, description="The submitted text with every proof the job kept."
    )
    error: Optional[str] = None
    stopped_by: Optional[StoppedBy] = Field(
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
    final_check: Optional[FillFinalCheck] = Field(
        default=None, description="Null before the final load of patched_text."
    )
    lemmas: Optional[List[FillLemma]] = Field(
        default=None,
        description="Null until the final load; then one verdict per goal statement of "
        "patched_text.",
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


class FillJobBody(_JobFields, _JobStatus):
    """A fill job's status body (``fill/fill_results.status_body``) with the server's sledgehammer
    slots at the time. Every field is in every job's body; only what a route says is absent can
    be. pydantic takes the fields of the last base first, so ``status`` comes first."""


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

    status: Literal["done"]
    n: int
    done: int
    filled: int
    results: List[FillRow] = Field(description="Empty: the text holds no sorry.")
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


class _Cancelled(BaseModel):  # its status follows cancelled, before the job's other fields
    cancelled: bool = Field(description="A running job was cancelled by this call.")
    status: Optional[Literal["queued", "running", "done", "cancelled", "error", "none"]] = Field(
        default=None,
        description="The job's status (queued | running | done | cancelled | error); none: no "
        "job on the session (the answer has no other field of the job).",
    )


class FillCancelResponse(_JobFields, _Cancelled):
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
