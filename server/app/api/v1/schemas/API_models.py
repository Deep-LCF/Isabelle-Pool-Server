from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator
from server.app.core.config import Timeouts
from server.app.strict.diagnostic_guard import validate_diagnostic_command
from server.app.strict.input_guards import ml_mode, reject_code_execution
from server.app.core.validate import (
    validate_import_name,
    validate_import_names,
    validate_project_path,
    validate_safe_name,
    validate_session_name,
    validate_short_theory_name,
)
# The heap-pool models live in heap_models.py (size gate); re-exported for older imports.
from server.app.api.v1.schemas.heap_models import (  # noqa: F401  pylint: disable=unused-import
    AvailableHeap, AvailableHeapsResponse, HeapBuildRequest, HeapEntryResponse, HeapGroupInfo,
    HeapGroupsResponse, HeapListResponse, HeapManifestResponse, HeapTheoryFile,
)
from .answer_fields import (ANSWER_ERROR, ANSWER_NOTE, ANSWER_RETRY, ANSWER_STATE, BIGSTEP_TIMEOUT,
                            NO_WALK, TIMEOUT_HEAP_MB, TIMEOUT_MEMORY_STATE, TIMEOUT_PROBE_AGE)
# The sledgehammer models live in automation_models.py (size gate); re-exported for older imports.
from .automation_models import (  # noqa: F401  pylint: disable=unused-import
    SledgehammerAtRequest, SledgehammerAtResponse, SledgehammerRequest, SledgehammerResponse)


def _opt_safe_name(what: str):
    """Field validator factory: optional path-segment-safe identifier."""
    def _v(cls, v):
        return None if v is None else validate_safe_name(v, what)
    return _v


def _opt_project(cls, v):
    return None if v is None else validate_project_path(v)


def _opt_imports(cls, v):
    return None if v is None else validate_import_names(v)


def _opt_theory_name(cls, v):
    """A single theory name that gets spliced into a generated header /
    ROOT — same character policy as import names (no quotes, whitespace)."""
    return None if v is None else validate_import_name(v)


class SessionCreateRequest(BaseModel):
    theories: List[str] | None = None
    field: str | None = None
    label: str | None = Field(
        default=None,
        description="Free-form observability label (e.g. the file path a "
                    "file-synced client is mirroring). Echoed in session info; "
                    "no pooling behavior change.",
    )
    task_group: str | None = Field(
        default=None,
        description="Task group for heap-pool tenancy (default: 'default'). Sessions "
                    "may only use heaps of their own group.",
    )
    heap_session: str | None = Field(
        default=None,
        description="Name of a ready heap-pool session to start on (resolves within "
                    "task_group). The wrapper then states the heap's theories.",
    )
    project: str | None = Field(
        default=None,
        description="Project dir of a heap-pool entry (alternative to heap_session).",
    )

    check_theories = field_validator("theories")(classmethod(_opt_imports))
    check_task_group = field_validator("task_group")(classmethod(_opt_safe_name("task_group")))
    check_heap_session = field_validator("heap_session")(classmethod(_opt_safe_name("heap_session")))
    check_project = field_validator("project")(classmethod(_opt_project))


class SessionAcquireRequest(BaseModel):
    theories: List[str] = Field(default_factory=list)
    field: str | None = None
    reuse_dirty: bool = Field(
        default=True,
        description="True: a used session may be handed out, False: never (a new one starts). "
                    "A used session starts clean either way (records cleared, document reset).",
    )
    task_group: str | None = Field(
        default=None,
        description="Task group for heap-pool tenancy (default: 'default').",
    )
    heap_session: str | None = Field(
        default=None,
        description="Name of a ready heap-pool session to start on (within task_group).",
    )
    project: str | None = Field(
        default=None,
        description="Project dir of a heap-pool entry (alternative to heap_session).",
    )
    label: str | None = Field(
        default=None,
        description="Human-readable label shown in the admin console; applied on "
                    "EVERY acquire (fresh or reused) so it follows the current "
                    "holder rather than the original creator.",
    )

    check_theories = field_validator("theories")(classmethod(_opt_imports))
    check_task_group = field_validator("task_group")(classmethod(_opt_safe_name("task_group")))
    check_heap_session = field_validator("heap_session")(classmethod(_opt_safe_name("heap_session")))
    check_project = field_validator("project")(classmethod(_opt_project))


class SessionResponse(BaseModel):
    session_id: str
    created_at: float
    theories: List[str]
    status: str
    lease_id: str = Field(description="Exclusive lease identifier required for session-specific endpoints.")
    label: str | None = None
    task_group: str | None = None


class CommandRequest(BaseModel):
    command: str
    timeout: Optional[float] = Field(default=Timeouts.COMMAND_DEFAULT, gt=0, le=Timeouts.REQUEST_CAP_S)

    @field_validator("command")
    @classmethod
    def _no_code_execution(cls, v: str) -> str:
        # ML / setup / file-IO commands are rejected (422) in the strict mode
        # (ISABELLE_ALLOW_ML_COMMANDS=false) — see core.input_guards. A blank command is a
        # 422 too, as for verify_chunk (D9-empty).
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
    timeout: Optional[float] = Field(default=None, gt=0, le=Timeouts.REQUEST_CAP_S, description=(
        "Wall budget (s) for loading the header's imports; default: the command default (G37)."))

    check_imports = field_validator("imports")(classmethod(_opt_imports))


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
    timeout: Optional[float] = Field(default=Timeouts.COMMAND_DEFAULT, gt=0, le=Timeouts.REQUEST_CAP_S)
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

    check_imports = field_validator("imports")(classmethod(_opt_imports))
    check_thy_name = field_validator("thy_name")(classmethod(_opt_theory_name))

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
    """A fact the text added that rests on an oracle (U16): `skip_proof` is `sorry`'s."""
    fact: str
    oracles: List[str]


class FailedProofRow(BaseModel):
    """A fact the text added that rests on a proof that failed, with Isabelle's error (IR-44)."""
    fact: str
    error: str


_USED_SORRY = ("True if a `sorry`/`oops` command is in the text, or a fact it added rests on "
               "`sorry` (also one made earlier: the walk follows dependencies; U16, both modes), "
               "or, in the permissive mode, on a proof that failed (listed in failed_proofs). "
               "Such a theorem is NOT proved: genuinely proved means success, no open proof and "
               f"used_sorry false. {NO_WALK}")
_FAILED_PROOFS = ("The facts the text added that rest on a proof that failed (an earlier one "
                  "a permissive step or a document kept, or the text's own), each with "
                  f"Isabelle's error (round 3 review IR-44). {NO_WALK}")
_ORACLES = ("The facts the text added that rest on an oracle, with the oracles' names "
            "(`skip_proof` is sorry's); quickcheck's generator equations excluded. In the strict "
            f"mode any oracle but sorry's fails the text (error_kind 'oracle'). {NO_WALK} A walk "
            "that failed is null too (used_sorry is then true).")


#: The fields of a prover found ended (``memory.prover_judge``); null otherwise.
PROVER_KILLED_BY = ("'signal_9' when the session's own prover was killed by signal 9 (its "
                    "recorded return code 137, whatever the verdict); else null (a gateway's kill "
                    "is gateway_killed_by).")
PROVER_GATEWAY_KILLED_BY = ("'signal_9' when the gateway JVM, which holds every session, was "
                            "killed by signal 9 and the session's prover ended with it; else null.")
PROVER_MEMORY_CAUSE = ("Why the prover's end counts as memory: 'poly_ml_out_of_store' (Poly/ML's "
                       "own out-of-store record), 'kernel_oom_kill' (a kill by signal 9 with the "
                       "cgroup's OOM-kill count risen since the prover was last seen alive), "
                       "'gateway_out_of_memory'; 'unknown' when the server cannot tell whether "
                       "memory caused the end (a kill by signal 9 whose sender it cannot tell, or "
                       "a reset's new prover that did not start; no memory error); null "
                       "otherwise.")
PROVER_MEMORY_RECORD = ("'unreadable' when the server could not read the prover's memory record "
                        "(Poly/ML's out-of-store lines), so it cannot tell whether the end was "
                        "memory; else null.")
PROVER_CALL_RAN = ("false when the prover had already ended before this call ran (nothing of "
                   "the call ran); true when it ended during the call; null otherwise.")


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
    failed_proofs: Optional[List[FailedProofRow]] = Field(default_factory=list,
                                                          description=_FAILED_PROOFS)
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


_ML_MODE = ("The server's mode (MD2): 'strict' (ISABELLE_ALLOW_ML_COMMANDS=false; training "
            "and evaluation: ML and cheats are refused) or 'permissive' (the default: ML "
            "allowed, so a theory can forge its verdict).")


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
    failed_proofs: Optional[List[FailedProofRow]] = Field(default_factory=list,
                                                          description=_FAILED_PROOFS)
    messages: List["CommandMessage"] = Field(
        default_factory=list, description="The step's own errors and warnings, each with its severity (D9).")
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


class ProofStateResponse(BaseModel):
    subgoals: List[str]
    proof_finished: bool
    pending_qed: bool = False
    current_theory: str


class FactsResponse(BaseModel):
    facts: List[str]
    count: int


class StateCheckpoint(BaseModel):
    checkpoint_id: int
    timestamp: float


class SessionAcquireResponse(BaseModel):
    session_id: str
    created_at: float
    theories: List[str]
    status: str
    reused: bool = Field(description="True if an existing session was returned, False if a new one was created.")
    lease_id: str = Field(description="Exclusive lease identifier. Pass to /release to return the session to the pool.")
    task_group: str | None = None


class BigStepTheoryRequest(BaseModel):
    theory_name: str
    dependencies: List[str] = Field(default_factory=list)
    field: str | None = None
    theory: str
    timeout: float = Field(default=Timeouts.BIGSTEP_DEFAULT, gt=0, le=Timeouts.REQUEST_CAP_S,
                           allow_inf_nan=False, description=BIGSTEP_TIMEOUT)  # B9 (P3, P4)

    check_dependencies = field_validator("dependencies")(classmethod(_opt_imports))
    # both are written into the generated ROOT and file name (SRV-27, EVAL_S3F R0)
    check_theory_name = field_validator("theory_name")(classmethod(
        lambda cls, v: validate_short_theory_name(v)))
    check_field = field_validator("field")(classmethod(
        lambda cls, v: None if v is None else validate_session_name(v)))

    @field_validator("theory")
    @classmethod
    def _no_code_execution(cls, v: str) -> str:
        # bigstep is lease-free and runs `isabelle build` on this text, so it
        # is the most exposed ML-execution path — same guard as the others.
        return reject_code_execution(v, what="theory text")


class DiagnosticRequest(BaseModel):
    command: str = Field(
        description="A single READ-ONLY Isabelle diagnostic command: thm, term, prop, typ, "
        "prf, find_theorems, find_consts, or any print_*/find_* inspector. The command runs "
        "transiently (it does NOT alter the proof script). Code-executing / IO commands (ML, "
        "setup, *_file, ...) are rejected with HTTP 422.",
    )
    timeout: Optional[float] = Field(default=Timeouts.COMMAND_DEFAULT, gt=0, le=Timeouts.REQUEST_CAP_S)

    @field_validator("command")
    @classmethod
    def _gatekeep_command(cls, v: str) -> str:
        # Raises ValueError -> FastAPI returns 422 with the reason. Keeps the
        # allowlist/denylist policy in one place (core.diagnostic_guard).
        return validate_diagnostic_command(v)


class DiagnosticResponse(BaseModel):
    success: bool = Field(description="False if the command produced an error message.")
    output: str | None = Field(default=None, description="The diagnostic's writeln/state output: "
                               "the theorem for `thm`, the matches for `find_theorems`, the term for `term`.")
    error: str | None = None
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)  # a failure: unchanged
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
    execution_time: float
    memory_state: Optional[str] = Field(default=None, description=TIMEOUT_MEMORY_STATE)
    heap_mb: Optional[float] = Field(default=None, description=TIMEOUT_HEAP_MB)
    probe_age_s: Optional[float] = Field(default=None, description=TIMEOUT_PROBE_AGE)


class CommandMessage(BaseModel):
    sev: str = Field(description="Message severity: 'error' or 'warning'.")
    text: str


CommandResponse.model_rebuild()  # its `messages` field names CommandMessage, defined here


class Position(BaseModel):
    line: int = Field(description="1-based line.")
    col: int = Field(description="1-based column (UTF-16 units, i.e. LSP columns).")


class CommandRange(BaseModel):
    start: Position
    end: Position


class CommandStatus(BaseModel):
    index: int = Field(description="Command position in the node (source order).")
    line: int = Field(description="1-based start line of the command WITHIN the submitted chunk.")
    node_line: Optional[int] = Field(
        default=None, description="Absolute 1-based line in the accumulated theory node (debug).")
    kind: str = Field(description="Command keyword, e.g. 'have', 'lemma', 'by'.")
    status: str = Field(description="One of: ok | failed | running | unprocessed.")
    range: Optional[CommandRange] = Field(
        default=None,
        description="1-based line/column extent of this command (node-absolute). "
                    "Message-level offsets do not exist for DRAFT nodes, so diagnostics "
                    "carry their owning command's range (jEdit granularity).")
    messages: List[CommandMessage] = Field(default_factory=list)


class LocatedCommand(BaseModel):
    """A command located by a line-based read-only query (jEdit cursor semantics:
    comment/blank lines resolve to the nearest preceding non-ignored command)."""
    kind: str = Field(description="Command keyword, e.g. 'have', 'lemma', 'by'.")
    source: str = Field(description="Source text of the command.")
    range: Optional[CommandRange] = Field(
        default=None, description="1-based line/column extent (node-absolute).")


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


class ChunkVerifyRequest(BaseModel):
    chunk: str = Field(description="A whole proof chunk (one or more Isar commands).")
    timeout: float = Field(
        default=Timeouts.COMMAND_DEFAULT,
        gt=0, le=Timeouts.REQUEST_CAP_S,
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
    success: bool = Field(description="True iff every command is 'ok' and not timed out. "
                                      "NOTE: this means 'no command errors', NOT 'theorem proved' "
                                      "— check `proof_open` for that.")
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
                    "it added rests on `sorry`, also one made in an earlier chunk (U16), or, in "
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
    failed_proofs: Optional[List[FailedProofRow]] = Field(default_factory=list,
                                                          description=_FAILED_PROOFS)
    error: str | None = Field(
        default=None,
        description="Backend-level error when nothing could be checked (e.g. "
                    "'theory not begun'). None when commands were processed.",
    )
    error_kind: str | None = Field(
        default=None,
        description="'prover_died' when the session's ML process is gone (session "
        "discarded; a memory error answers 503 memory_pressure instead), 'probe_failed' when a post-report probe failed and the chunk was "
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


class ParseTheoryHeaderResponse(BaseModel):
    """The canonical theory-header parse (comment-stripped, header-anchored)."""
    theory_name: Optional[str]
    imports: List[str]
    suggested_field: Optional[str] = Field(
        description="Session image the dotted imports imply: the largest "
        "distribution image named (HOL-Probability > HOL-Analysis > "
        "HOL-Number_Theory > HOL-Algebra > HOL-Computational_Algebra > "
        "HOL-Combinatorics > HOL-Library), else the first dotted import's "
        "session (HOL-Cardinals.Cardinals -> HOL-Cardinals); path imports never "
        "count. A session started on it builds the image if the server lacks it."
    )
