"""Request and response models of the interactive sledgehammer endpoints (``POST …/sledgehammer``,
``POST …/sledgehammer_at``). Their own module: ``API_models.py`` sits at the source-size gate
(moved for round 2 fixes E4, which added ``rests_on_sorry``); ``API_models`` re-exports them."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from server.app.core.config import Timeouts

from .answer_fields import ANSWER_ERROR, ANSWER_RETRY, ANSWER_STATE

FOUND = ("True only when a proof was found (a 'Try this:' line) that rests on no sorry (FILL2-10: "
         "Isabelle's record of its dependencies is walked; one that rests on a lemma still "
         "containing sorry is listed in `rests_on_sorry` instead).")
OUTCOMES = ("proved | rests_on_sorry (every proof found rests on a lemma that still contains "
            "sorry) | none | timeout | error")
METHOD = "The first 'Try this:' method text that rests on no sorry, timing cut."
RESTS = ("The proofs found that are no success (FILL2-10, owner ii = (a)), each {method: str, "
         "lemmas: [str], assumptions: [str], reason: str | null}: `lemmas` names the lemmas "
         "still containing sorry it rests on, `assumptions` the assumptions it uses whose proof "
         "block rests on sorry (an obtain or consider … sorry fact); a proof that could not be "
         "checked has neither and a `reason`. An `apply` or `prefer i apply` suggestion (a goal "
         "with two or more subgoals) is checked on its subgoal as a `by` is. A step may still "
         "use one; the step then reports `used_sorry`.")
MAY = ("Offered proofs that may rest on sorry (fifth fix round A2; owner, 2026-11-24: the step "
       "is accepted as Isabelle accepts it, and the sorry is named as unknown), each {method: "
       "str, names: [str], reason: str}: `names` are assumptions resting on sorry (an obtain or "
       "consider fact, a case premise of a rule resting on sorry) that reach the proof only "
       "through a theorem Isabelle proved in parallel, whose theorem lists every assumption of "
       "its block; `reason` says so ('unknown: Isabelle proved <fact> in parallel, so its theorem "
       "lists every assumption of its block, including <name>'). The method stays in the "
       "suggestions and counts as found.")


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
    may_rest_on: List[Dict[str, Any]] = Field(default_factory=list, description=MAY)
    error: Optional[str] = Field(default=None, description=ANSWER_ERROR)
    error_kind: Optional[str] = None
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)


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
    may_rest_on: List[Dict[str, Any]] = Field(default_factory=list, description=MAY)
    # when every proof found is in rests_on_sorry (third fix round A2): unchanged, and
    # change_input (each rests on sorry) or unknown (a check could not run)
    state: Optional[str] = Field(default=None, description=ANSWER_STATE)
    retry: Optional[str] = Field(default=None, description=ANSWER_RETRY)
