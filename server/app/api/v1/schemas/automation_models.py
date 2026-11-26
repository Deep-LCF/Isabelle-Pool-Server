"""Request and response models of the interactive sledgehammer endpoints (``POST …/sledgehammer``,
``POST …/sledgehammer_at``). Their own module: ``API_models.py`` sits at the source-size gate
(moved for round 2 fixes E4, which added ``rests_on_sorry``); ``API_models`` re-exports them."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from server.app.core.config import Timeouts

from .answer_fields import (ANSWER_ERROR, ANSWER_RETRY, ANSWER_STATE, TIMEOUT_HEAP_MB,
                            TIMEOUT_MEMORY_STATE, TIMEOUT_PROBE_AGE)

FOUND = ("True only when a proof was found (a 'Try this:' line) whose own closed theorem holds no "
         "sorry (design A: Isabelle's oracles of the theorem the proof closes at its subgoal; one "
         "whose theorem holds the `skip_proof` oracle is listed in `rests_on_sorry` instead).")
OUTCOMES = ("proved | rests_on_sorry (every proof found rests on a theorem that still contains "
            "sorry) | none | timeout | error")
METHOD = "The first 'Try this:' method text whose own theorem holds no sorry, timing cut."
RESTS = ("The proofs found that are not offered (design A, owner ii = (a)), each {method: str, "
         "lemmas: [str], reason: str | null}: a proof whose own closed theorem holds the "
         "`skip_proof` oracle (a sorry) has `reason` null and `lemmas` the sorried theorems the walk "
         "of that theorem names (possibly none: a sorry the walk cannot name); a proof that could "
         "not be checked (it did not close its subgoal, or a fact it uses has a proof that failed) "
         "has `lemmas` [] and a `reason`. An `apply` or `prefer i apply` suggestion (a goal with two "
         "or more subgoals) is checked on its subgoal as a `by` is. An assumption (an obtained or "
         "case fact) is no theorem: a proof that uses one is offered, and the lemma around it still "
         "rests on that assumption's sorry; a step reports that as `used_sorry`.")


class SledgehammerRequest(BaseModel):
    timeout_s: int = Field(
        default=30,
        ge=1,
        le=Timeouts.SLEDGEHAMMER_MAX_S,
        description="Isabelle sledgehammer timeout in seconds (1–300).",
    )


class SledgehammerResponse(BaseModel):
    success: bool = Field(description=FOUND)
    suggestions: List[str]
    raw_output: str
    execution_time: float
    outcome: Optional[str] = Field(
        default=None, description=OUTCOMES + " | not_run (no open goal: sledgehammer did not "
                                             "run; `error` says why)"
    )
    preplay: Optional[str] = None  # "timed_out": found, but its preplay timed out (REPL-29)
    method: Optional[str] = Field(default=None, description=METHOD)
    rests_on_sorry: List[Dict[str, Any]] = Field(default_factory=list, description=RESTS)
    error: Optional[str] = Field(default=None, description=ANSWER_ERROR)
    error_kind: Optional[str] = None
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
    memory_state: Optional[str] = Field(default=None, description=TIMEOUT_MEMORY_STATE)
    heap_mb: Optional[float] = Field(default=None, description=TIMEOUT_HEAP_MB)
    probe_age_s: Optional[float] = Field(default=None, description=TIMEOUT_PROBE_AGE)


class SledgehammerAtRequest(BaseModel):
    line: int = Field(ge=1, description="1-based line whose open goal to attack "
                                        "(jEdit cursor semantics: the command containing the line).")
    subgoal: int = Field(default=1, ge=1, description="1-based subgoal index.")
    timeout_s: int = Field(default=30, ge=1, le=Timeouts.SLEDGEHAMMER_MAX_S,
                           description="Isabelle sledgehammer timeout in seconds (1–300).")


class SledgehammerAtResponse(BaseModel):
    found: bool = Field(description=FOUND)
    results: List[str] = Field(default_factory=list)
    error: Optional[str] = None
    execution_time: float = 0.0
    outcome: Optional[str] = Field(default=None, description=OUTCOMES)
    preplay: Optional[str] = None  # "timed_out": found, but its preplay timed out (REPL-29)
    method: Optional[str] = Field(default=None, description=METHOD)
    rests_on_sorry: List[Dict[str, Any]] = Field(default_factory=list, description=RESTS)
    # when every proof found is in rests_on_sorry (third fix round A2): unchanged, and
    # change_input (each rests on sorry) or unknown (a check could not run)
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
