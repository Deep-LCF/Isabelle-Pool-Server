"""Request and response models of the execution endpoints (``routes/execution.py``: a command, a
chunk, a document load, ``enter_theory``, big-step, the theory-header parse), with the
descriptions their answers share: the walk's fields (``used_sorry``, ``oracles``,
``failed_proofs``), the mode, and the fields of a prover found ended."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from server.app.core.config import Timeouts
from server.app.core.validate import validate_session_name, validate_short_theory_name
from server.app.strict.input_guards import ml_mode, reject_code_execution

from .answer_fields import (
    ALWAYS_TRUE,
    ANSWER_NOTE,
    ANSWER_RETRY,
    ANSWER_STATE,
    BIGSTEP_TIMEOUT,
    NO_WALK,
    TIMEOUT_HEAP_MB,
    TIMEOUT_MEMORY_STATE,
    TIMEOUT_PROBE_AGE,
)
from .field_validators import opt_imports, opt_theory_name
from .positional_models import CommandRange


class CommandRequest(BaseModel):
    command: str
    timeout: Optional[float] = Field(
        default=Timeouts.COMMAND_DEFAULT, gt=0, le=Timeouts.REQUEST_CAP_S
    )

    @field_validator("command")
    @classmethod
    def _no_code_execution(cls, v: str) -> str:
        # ML / setup / file-IO commands are rejected (422) in the strict mode
        # (ISABELLE_ALLOW_ML_COMMANDS=false) — see strict.input_guards. A blank command is a
        # 422 too, as for verify_chunk.
        if not v.strip():
            raise ValueError("command must not be blank")
        return reject_code_execution(v, what="command")


class EnterTheoryRequest(BaseModel):
    imports: Optional[List[str]] = Field(
        default=None,
        description="If given, the server begins the theory with a correctly-quoted "
        "'theory <name> imports ... begin' header. If omitted, the caller must "
        "supply the header itself (e.g. a corpus .thy file).",
    )
    timeout: Optional[float] = Field(
        default=None,
        gt=0,
        le=Timeouts.REQUEST_CAP_S,
        description=(
            "Wall budget (s) for loading the header's imports; default: the command default."
        ),
    )

    check_imports = field_validator("imports")(classmethod(opt_imports))


class DocumentLoadRequest(BaseModel):
    text: str = Field(
        min_length=1,
        description="Document body after 'begin' when imports are given, else a "
        "full .thy source including its own 'theory ... imports ... begin' header.",
    )
    thy_name: Optional[str] = Field(
        default=None,
        description="Theory node name. Required when imports are given; otherwise "
        "defaults to the name in text's theory header.",
    )
    imports: Optional[List[str]] = Field(
        default=None,
        description="If given, the server builds the theory header (same convention "
        "as enter_theory) and text is the body after 'begin'. If omitted, "
        "text must contain the header itself (the file-sync case).",
    )
    timeout: Optional[float] = Field(
        default=Timeouts.COMMAND_DEFAULT, gt=0, le=Timeouts.REQUEST_CAP_S
    )
    report: bool = Field(
        default=False,
        description="If True, produce a per-command status report (same shape as "
        "verify_chunk's) stored as the session's last_chunk_report, "
        "WITHOUT rolling back ordinary failures (LSP-style: broken "
        "state stays for inspection). On budget timeout a fresh load "
        "discards its edit; an incremental re-load (sync) keeps the "
        "running command, shown as background_since, until a settled "
        "load or ISABELLE_KEEP_MAX_S, when a sweep resets the document.",
    )

    check_imports = field_validator("imports")(classmethod(opt_imports))
    check_thy_name = field_validator("thy_name")(classmethod(opt_theory_name))

    @field_validator("text")
    @classmethod
    def _no_code_execution(cls, v: str) -> str:
        return reject_code_execution(v, what="document text")

    @model_validator(mode="after")
    def _name_required_with_imports(self):
        if self.imports and not self.thy_name:
            raise ValueError("thy_name is required when imports are given")
        return self


class OracleRow(BaseModel):
    """A fact the text added that rests on an oracle: `skip_proof` is `sorry`'s."""

    fact: str
    oracles: List[str]


class FailedProofRow(BaseModel):
    """A fact the text added that rests on a proof that failed, with Isabelle's error."""

    fact: str
    error: str


_USED_SORRY = (
    "True if a `sorry`/`oops` command is in the text, or a fact it added rests on "
    "`sorry` (also one made earlier: the walk follows dependencies; both modes), "
    "or, in the permissive mode, on a proof that failed (listed in failed_proofs). "
    "Such a theorem is NOT proved: genuinely proved means success, no open proof and "
    f"used_sorry false. {NO_WALK}"
)
_FAILED_PROOFS = (
    "The facts the text added that rest on a proof that failed (an earlier one "
    "a permissive step or a document kept, or the text's own), each with "
    f"Isabelle's error. {NO_WALK}"
)
_ORACLES = (
    "The facts the text added that rest on an oracle, with the oracles' names "
    "(`skip_proof` is sorry's); quickcheck's generator equations excluded. In the strict "
    f"mode any oracle but sorry's fails the text (error_kind 'oracle'). {NO_WALK} A walk "
    "that failed is null too (used_sorry is then true)."
)


#: The fields of a prover found ended (``memory.prover_judge``); null otherwise.
PROVER_KILLED_BY = (
    "'signal_9' when the session's own prover was killed by signal 9 (its "
    "recorded return code 137, whatever the verdict); else null (a gateway's kill "
    "is gateway_killed_by)."
)
PROVER_GATEWAY_KILLED_BY = (
    "'signal_9' when the gateway JVM, which holds every session, was "
    "killed by signal 9 and the session's prover ended with it; else null."
)
PROVER_MEMORY_CAUSE = (
    "Why the prover's end counts as memory: 'poly_ml_out_of_store' (Poly/ML's "
    "own out-of-store record), 'kernel_oom_kill' (a kill by signal 9 with the "
    "cgroup's OOM-kill count risen since the prover was last seen alive), "
    "'gateway_out_of_memory'; 'unknown' when the server cannot tell whether "
    "memory caused the end (a kill by signal 9 whose sender it cannot tell, or "
    "a reset's new prover that did not start; no memory error); null "
    "otherwise."
)
PROVER_MEMORY_RECORD = (
    "'unreadable' when the server could not read the prover's memory record "
    "(Poly/ML's out-of-store lines), so it cannot tell whether the end was "
    "memory; else null."
)
PROVER_CALL_RAN = (
    "false when the prover had already ended before this call ran (nothing of "
    "the call ran); true when it ended during the call; null otherwise."
)


class DocumentLoadResponse(BaseModel):
    success: bool
    theory: str
    output: str | None = None
    error: str | None = None
    error_kind: str | None = Field(
        default=None,
        description="'prover_died' | 'probe_failed' (the report's proof_open / pending_qed are "
        "null: a post-report probe failed) | 'session_poisoned' | None (see CommandResponse).",
    )
    execution_time: float
    used_sorry: Optional[bool] = Field(default=False, description=_USED_SORRY)
    oracles: Optional[List[OracleRow]] = Field(default_factory=list, description=_ORACLES)
    failed_proofs: Optional[List[FailedProofRow]] = Field(
        default_factory=list, description=_FAILED_PROOFS
    )
    report: Optional[Dict[str, Any]] = None
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
    note: Optional[str] = Field(default=None, description=ANSWER_NOTE)
    memory_state: Optional[str] = Field(default=None, description=TIMEOUT_MEMORY_STATE)
    heap_mb: Optional[float] = Field(default=None, description=TIMEOUT_HEAP_MB)
    probe_age_s: Optional[float] = Field(default=None, description=TIMEOUT_PROBE_AGE)
    killed_by: Optional[str] = Field(default=None, description=PROVER_KILLED_BY)
    memory_cause: Optional[str] = Field(default=None, description=PROVER_MEMORY_CAUSE)
    memory_record: Optional[str] = Field(default=None, description=PROVER_MEMORY_RECORD)
    call_ran: Optional[bool] = Field(default=None, description=PROVER_CALL_RAN)
    gateway_killed_by: Optional[str] = Field(default=None, description=PROVER_GATEWAY_KILLED_BY)


_ML_MODE = (
    "The server's mode (MD2): 'strict' (ISABELLE_ALLOW_ML_COMMANDS=false; training "
    "and evaluation: ML and cheats are refused) or 'permissive' (the default: ML "
    "allowed, so a theory can forge its verdict)."
)


class CommandResponse(BaseModel):
    success: bool
    output: str | None = None
    error: str | None = None
    error_kind: str | None = Field(
        default=None,
        description="Why the command failed when it was not a proof error: 'prover_died' (the "
        "session's ML process is gone, and its records show no memory death: a bare kill by "
        "signal 9 says killed_by and memory_cause 'unknown'; the session was discarded — open a "
        "new one), 'probe_failed', 'session_poisoned'. None otherwise. A memory error (Poly/ML's "
        "out-of-store line, or a prover killed by signal 9 while the cgroup's OOM-kill count rose) "
        "is no 200: it answers 503 memory_pressure. A big-step build says 'memory' only for a "
        "kernel kill, which the route answers as 503 too.",
    )
    subgoal_error: str | None = None
    subgoals: List[str]
    execution_time: float
    mode: str | None = None
    theory_verified: bool = False
    ml_mode: str = Field(default_factory=ml_mode, description=_ML_MODE)
    used_sorry: Optional[bool] = Field(default=False, description=_USED_SORRY)
    oracles: Optional[List[OracleRow]] = Field(default_factory=list, description=_ORACLES)
    failed_proofs: Optional[List[FailedProofRow]] = Field(
        default_factory=list, description=_FAILED_PROOFS
    )
    messages: List["CommandMessage"] = Field(
        default_factory=list,
        description="The step's own errors and warnings, each with its severity.",
    )
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
    note: Optional[str] = Field(default=None, description=ANSWER_NOTE)
    memory_state: Optional[str] = Field(default=None, description=TIMEOUT_MEMORY_STATE)
    heap_mb: Optional[float] = Field(default=None, description=TIMEOUT_HEAP_MB)
    probe_age_s: Optional[float] = Field(default=None, description=TIMEOUT_PROBE_AGE)
    killed_by: Optional[str] = Field(default=None, description=PROVER_KILLED_BY)
    memory_cause: Optional[str] = Field(default=None, description=PROVER_MEMORY_CAUSE)
    memory_record: Optional[str] = Field(default=None, description=PROVER_MEMORY_RECORD)
    call_ran: Optional[bool] = Field(default=None, description=PROVER_CALL_RAN)
    gateway_killed_by: Optional[str] = Field(default=None, description=PROVER_GATEWAY_KILLED_BY)


class BigStepTheoryRequest(BaseModel):
    theory_name: str
    dependencies: List[str] = Field(default_factory=list)
    field: str | None = None
    theory: str
    timeout: float = Field(
        default=Timeouts.BIGSTEP_DEFAULT,
        gt=0,
        le=Timeouts.REQUEST_CAP_S,
        allow_inf_nan=False,
        description=BIGSTEP_TIMEOUT,
    )

    check_dependencies = field_validator("dependencies")(classmethod(opt_imports))
    # the theory name names the build's file, the field its logic image; each is one argument of
    # the build's command
    check_theory_name = field_validator("theory_name")(
        classmethod(lambda cls, v: validate_short_theory_name(v))
    )
    check_field = field_validator("field")(
        classmethod(lambda cls, v: None if v is None else validate_session_name(v))
    )

    @field_validator("theory")
    @classmethod
    def _no_code_execution(cls, v: str) -> str:
        # bigstep is lease-free and runs `isabelle build` on this text, so it
        # is the most exposed ML-execution path — same guard as the others.
        return reject_code_execution(v, what="theory text")


class CommandMessage(BaseModel):
    sev: str = Field(description="Message severity: 'error' or 'warning'.")
    text: str


CommandResponse.model_rebuild()  # its `messages` field names CommandMessage, defined here


class CommandStatus(BaseModel):
    index: int = Field(description="Command position in the node (source order).")
    line: int = Field(description="1-based start line of the command WITHIN the submitted chunk.")
    node_line: Optional[int] = Field(
        default=None, description="Absolute 1-based line in the accumulated theory node (debug)."
    )
    kind: str = Field(description="Command keyword, e.g. 'have', 'lemma', 'by'.")
    status: str = Field(description="One of: ok | failed | running | unprocessed.")
    range: Optional[CommandRange] = Field(
        default=None,
        description="1-based line/column extent of this command (node-absolute). "
        "Message-level offsets do not exist for DRAFT nodes, so diagnostics "
        "carry their owning command's range (jEdit granularity).",
    )
    messages: List[CommandMessage] = Field(default_factory=list)


class ChunkVerifyRequest(BaseModel):
    chunk: str = Field(description="A whole proof chunk (one or more Isar commands).")
    timeout: float = Field(
        default=Timeouts.COMMAND_DEFAULT,
        gt=0,
        le=Timeouts.REQUEST_CAP_S,
        description="Single overall wall budget (seconds) for checking the chunk. "
        "On expiry the report is partial; no per-command timeouts are raised.",
    )

    @field_validator("chunk")
    @classmethod
    def _non_empty_chunk(cls, v: str) -> str:
        # An empty/whitespace chunk would otherwise return success=False with
        # zero commands and no error — indistinguishable from a real failure.
        if not v or not v.strip():
            raise ValueError("chunk must contain at least one Isar command")
        return reject_code_execution(v, what="chunk")


class ChunkVerifyResponse(BaseModel):
    success: bool = Field(
        description="True iff every command is 'ok' and not timed out. "
        "NOTE: this means 'no command errors', NOT 'theorem proved' "
        "— check `proof_open` for that."
    )
    proof_open: bool = Field(
        default=False,
        description="True if the chunk left an UNCLOSED proof block (Isabelle `Toplevel.is_proof`) "
        "— either subgoals remain, or the goal is discharged but `qed` is still "
        "pending (see `pending_qed`; batch builds reject that state with "
        "'Goal present in this block'). The chunk is still kept (so you "
        "can sledgehammer the open goal), but the theorem is NOT proved; close it "
        "or rollback before starting a new theorem/lemma. A fully proved chunk has "
        "success=True and proof_open=False.",
    )
    pending_qed: bool = Field(
        default=False,
        description="True if the proof block is open but NO subgoals remain — the goal is "
        "discharged and only the closing `qed` is missing. Submit a bare `qed` "
        "chunk to finish; do NOT start new proof work.",
    )
    used_sorry: Optional[bool] = Field(
        default=False,
        description="True if the chunk contains a `sorry` or `oops` command (detected on the "
        "PARSED commands, so occurrences in comments/strings don't count), or a fact "
        "it added rests on `sorry`, also one made in an earlier chunk, or, in "
        "the permissive mode, on a proof that failed (failed_proofs). Such a "
        "theorem is NOT actually proved. A genuinely proved chunk has success=True, "
        "proof_open=False, and used_sorry=False. Null when no check ran (the chunk's "
        "prover ended: error_kind prover_died).",
    )
    timed_out: bool = Field(description="True if the overall wall budget elapsed.")
    stuck_line: int | None = Field(
        default=None,
        description="On timeout, the line still 'running' (the likely loop), if any.",
    )
    commands: List[CommandStatus]
    execution_time: float
    ml_mode: str = Field(default_factory=ml_mode, description=_ML_MODE)
    oracles: Optional[List[OracleRow]] = Field(default_factory=list, description=_ORACLES)
    failed_proofs: Optional[List[FailedProofRow]] = Field(
        default_factory=list, description=_FAILED_PROOFS
    )
    error: str | None = Field(
        default=None,
        description="Backend-level error when nothing could be checked (e.g. "
        "'theory not begun'). None when commands were processed.",
    )
    error_kind: str | None = Field(
        default=None,
        description="'prover_died' when the session's ML process is gone (session "
        "discarded; a memory error answers 503 memory_pressure instead), 'probe_failed' when a "
        "post-report probe failed and the chunk was "
        "rolled back (retry it), 'session_poisoned' when that rollback failed too (state "
        "unknown; session discarded), None for ordinary proof errors / success.",
    )
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
    note: Optional[str] = Field(default=None, description=ANSWER_NOTE)
    memory_state: Optional[str] = Field(default=None, description=TIMEOUT_MEMORY_STATE)
    heap_mb: Optional[float] = Field(default=None, description=TIMEOUT_HEAP_MB)
    probe_age_s: Optional[float] = Field(default=None, description=TIMEOUT_PROBE_AGE)
    killed_by: Optional[str] = Field(default=None, description=PROVER_KILLED_BY)
    memory_cause: Optional[str] = Field(default=None, description=PROVER_MEMORY_CAUSE)
    memory_record: Optional[str] = Field(default=None, description=PROVER_MEMORY_RECORD)
    call_ran: Optional[bool] = Field(default=None, description=PROVER_CALL_RAN)
    gateway_killed_by: Optional[str] = Field(default=None, description=PROVER_GATEWAY_KILLED_BY)


class ParseTheoryHeaderRequest(BaseModel):
    text: str


class HeaderKeyword(BaseModel):
    """One keyword a header declares (`keywords "foo" :: thy_decl`), as Isabelle reads it."""

    name: str
    kind: str = Field(
        description='Its keyword kind (`thy_decl`, `diag`, ...); "" for a minor '
        "keyword declared without one."
    )
    load_command: str = Field(description='The load command a `thy_load` keyword names, else "".')
    tags: List[str]


class HeaderAbbrev(BaseModel):
    """One abbreviation a header declares (`abbrevs "==>" = "\\<Longrightarrow>"`)."""

    abbrev: str
    text: str


class ParseTheoryHeaderResponse(BaseModel):
    """The theory header as Isabelle's `Thy_Header` reads it, in the gateway (no session)."""

    theory_name: Optional[str]
    imports: List[str]
    keywords: List[HeaderKeyword] = Field(
        default_factory=list, description="The keywords the header declares, in its order."
    )
    abbrevs: List[HeaderAbbrev] = Field(
        default_factory=list, description="The abbreviations the header declares, in its order."
    )
    suggested_field: Optional[str] = Field(
        description="The session image the imports name, by Isabelle's session graph: the "
        "named session that requires every other named one (its imports in the graph, "
        "imports_requirements), else the first "
        "named; a session-qualified import (HOL-Library.Multiset) names its session, a path "
        "import none; null when none is named. A session started on it builds the image if "
        "the server lacks it."
    )


class LastReportResponse(BaseModel):
    """The session's last verify_chunk or document-load report, as it was stored."""

    report: Dict[str, Any] = Field(
        description="The report (the shape of ChunkVerifyResponse's commands and flags, as the "
        "backend gave it: commands, success, timed_out, proof_open, pending_qed, used_sorry, "
        "error, ...)."
    )
    execution_time: Optional[float] = Field(default=None, description="Seconds the call took.")
    timestamp: Optional[float] = Field(default=None, description="When it started (epoch s).")


class EnterTheoryResponse(BaseModel):
    success: Literal[True] = Field(description=ALWAYS_TRUE)
    message: str
    imports: Optional[List[str]] = Field(
        description="The imports of the header the server began the theory with; null when "
        "the caller's text brings its own header."
    )
    note: Optional[str] = Field(
        default=None,
        description="Only when the sweep had reset the session's document before this entry.",
    )
