"""A found proof is used only when Isabelle's record of it holds no ``sorry`` (FILL2-10; owner,
2026-11-21: "a lemma should never be proven by some lemma that contains sorry"; design A of the
replacement round, owner 2026-11-24: "Adapte A", reading Q1).

Every proof a fill job finds (try0, sledgehammer, the isar retry, a split leaf) is checked before
its row says ``proved``: the exact text ``patched_text`` would hold is replayed at the target's
host, in the same session operation as the step that found it, and the oracles of the found
proof's own closed theorem are read (``IPS_Sorry_Check.fill_check``; Scala
``fill_check_at_command_json``; the answer's fields: CONTRACT §1, parsed here once, in
``step_verdict``).

- No oracle: the proof is used.
- ``skip_proof``: the proof used a theorem that rests on ``sorry`` (a sorry lemma by name or
  through the simpset, a ``have … sorry`` fact, ``instance … sorry``): the row is
  ``rests_on_sorry``, ``rests_on`` names the sorried theorems the walk names, and
  ``patched_text`` never holds the proof. A proof that uses another target of this job reads so
  too: that target still has ``sorry`` in the job's document. No row waits on another row.
- Another oracle than ``skip_proof`` (``eval``, ``normalization``; the permissive mode): Isabelle
  accepts the proof, so the row is proved and ``oracles`` names it (owner D3, seventh round).
- A found proof that failed at its host, or a reading that raised (a used fact whose own proof
  failed: "could not be read"): the row is not proved (``error``), and its reason keeps
  Isabelle's line.

An assumption a proof uses (an ``obtain … sorry`` fact, a case premise of a rule resting on
``sorry``) is a hypothesis of its theorem, not an oracle: the row is proved as Isabelle accepts
the step, and the lemma's own record says ``rests_on_sorry`` once the lemma is closed (the
lemma verdicts of the final load). The known limits: ``client.fill_limits.FILL_CHECK_LIMITS``.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, NamedTuple, Optional, Protocol, TypeVar

from server.app.gateway.backend_waits import java_error_line, reraise_poisoned
from server.app.core.budgets import fill_check_s
from server.app.strict.strict_steps import SORRY_ORACLE  # Isabelle's oracle of `sorry`
from server.app.automation.sledgehammer_results import SH_PROVED, SH_RESTS_ON_SORRY

OUTCOME_RESTS_ON_SORRY = SH_RESTS_ON_SORRY  # the interactive answers' outcome too
OUTCOME_ERROR = "error"
UNNAMED_SORRY = "a sorry that Isabelle's record cannot name (for example `f.simps` after `termination sorry`)"
S = TypeVar("S")  # fill_model.StepResult (the fill job is a layer above the sorry check)


class _CheckQuery(Protocol):  # pylint: disable=too-few-public-methods
    """The session's check of a found proof (``fill.fill_queries.FillQueries``, a layer above)."""

    def fill_check_at_command(self, index: int, text: str, check_s: int = 10,
                              http_timeout: Optional[float] = None) -> Dict[str, Any]: ...


# --------------------------------------------------------- in the operation's thread


def run_check(session: Any, host_index: int, text: str, timeout_s: float) -> Dict[str, Any]:
    """The backend's check of ``text`` at ``host_index``. Runs in the operation's thread, right
    after the step that found the proof. A poisoned session still ends the job (SRV-28); any
    other failure is a check that could not run."""
    try:
        queries: _CheckQuery = session.fill_queries
        return dict(queries.fill_check_at_command(int(host_index), str(text), fill_check_s(timeout_s)))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        return {"checked": False, "error": java_error_line(exc)}


def with_try0_check(session: Any, host_index: int, reply: Any, timeout_s: float,
                    text_of: Callable[[str], str]) -> Any:
    """A probe's reply with the check of its try0 command (``check``, ``check_text``)."""
    if isinstance(reply, dict) and reply.get("ok") and reply.get("try0"):
        text = text_of(str(reply["try0"]))
        reply["check"], reply["check_text"] = run_check(session, host_index, text, timeout_s), text
    return reply


def with_step_check(session: Any, job: Any, target: Any, subgoal: int, reply: Any,
                    compose: Callable[[int, List[str]], Optional[str]],
                    classify: Callable[[Dict[str, Any]], Any]) -> Any:
    """A hammer step's reply with the check of the target's whole replacement, when this step
    proved its last subgoal: ``compose`` builds the text from the earlier subgoals' methods
    (``replacement_for``), as ``run_target`` will."""
    if not isinstance(reply, dict):
        return reply
    step = classify(reply)
    if step.outcome != SH_PROVED:
        return reply
    row = row_of(job, target)
    n = max(int(getattr(row, "subgoals", -1) or -1), int(reply.get("subgoals", -1) or -1), 1)
    if subgoal < n:
        return reply  # the replacement is checked once every subgoal has a method
    earlier = [str(s.method or "") for s in (row.per_subgoal if row is not None else [])][: n - 1]
    text = compose(n, earlier + [str(step.method or "")])
    if text is not None:
        reply["check"], reply["check_text"] = run_check(session, target.host_index, text, job.timeout_s), text
    return reply


# ------------------------------------------------------------------ the verdict


class StepVerdict(NamedTuple):
    """What the check of one found proof says (CONTRACT §1): ``outcome`` is ``proved``,
    ``rests_on_sorry`` or ``error``; ``rests_on`` the sorried theorems the walk names; ``why`` the
    words for the row's reason ("" when proved)."""

    proved: bool
    outcome: str
    rests_on: List[str]
    why: str
    oracles: List[str] = []  # another oracle than skip_proof that a proved proof rests on (owner D3)


def step_verdict(check: Any) -> StepVerdict:
    """The one parse of the check's answer (CONTRACT §1). An answer that does not carry the
    reading's fields (``checked``, ``skip_proof``, ``oracles``) is no verdict: not proved."""
    if not isinstance(check, dict):
        return StepVerdict(False, OUTCOME_ERROR, [], "could not be checked for sorry (no check ran)")
    if check.get("error"):
        err = str(check["error"])  # fill_check's "could not be read: …" says it already (ROW8-4)
        return StepVerdict(False, OUTCOME_ERROR, [], err if err.startswith("could not be read")
                           else f"could not be checked for sorry ({err})")
    skip, oracles = check.get("skip_proof"), check.get("oracles")
    if check.get("checked") is not True or not isinstance(skip, bool) or not isinstance(oracles, list):
        return StepVerdict(False, OUTCOME_ERROR, [],
                           "could not be checked for sorry (the check's answer holds no reading)")
    names = sorted({str(n) for n in check.get("rests_on") or [] if n})
    other = sorted({str(o) for o in oracles if str(o).rsplit(".", 1)[-1] != SORRY_ORACLE})
    also = f"; it also rests on the oracle {', '.join(other)}" if other else ""
    if skip:
        what = f"{', '.join(names)}, which still contains sorry" if names else UNNAMED_SORRY
        return StepVerdict(False, OUTCOME_RESTS_ON_SORRY, names, f"rests on {what}{also}")
    # another oracle (`eval`, `normalization`; the permissive mode): Isabelle accepts the proof and
    # records the oracle, so the row is proved and names it (owner D3, seventh round; ROW8-2)
    return StepVerdict(True, SH_PROVED, [], "", other)


# ------------------------------------------------------------------ on the loop


def rows(job: Any) -> List[Any]:
    """Every row of the job: the targets, then the split pass's leaves."""
    if job is None:
        return []
    return list(job.results) + list(getattr(job, "leaf_results", []) or [])


def row_of(job: Any, target: Any) -> Any:
    return next((r for r in rows(job) if r.target is target), None)


def proved(row: Any) -> bool:
    """The row's proof is in ``patched_text``."""
    return row is not None and row.outcome == SH_PROVED and row.replacement is not None


def brief(text: str, limit: int = 120) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= limit else one[: limit - 3] + "..."


def judge(row: Any, check: Optional[Dict[str, Any]], text: str, who: str) -> Optional[str]:
    """May ``text``, the proof ``who`` found for ``row``, be used? None: yes. Else the reason it is
    not used; a proof resting on sorry adds the theorems it names to the row's ``rests_on``.
    ``check`` must be the check of exactly ``text``."""
    v = step_verdict(check)
    if v.proved:
        row.oracles = list(v.oracles)  # the used proof's other oracles, named (owner D3)
        return None
    row.rests_on = sorted(set(row.rests_on) | set(v.rests_on))
    return f"{who} found a proof ({brief(text)}) that {v.why}; it is not used"


def judge_step(job: Any, target: Any, step: S, reply: Any, isar: bool = False) -> S:
    """On the loop, once a hammer step answered: a proof whose reply carries the check of the
    target's whole replacement is judged; refused, the step is no proof (``rests_on_sorry``, or
    ``error``)."""
    st: Any = step
    if st.outcome != SH_PROVED or not isinstance(reply, dict) or "check_text" not in reply:
        return step
    row, check = row_of(job, target), reply.get("check")
    if row is None:
        return step
    why = judge(row, check, reply["check_text"], "the isar retry" if isar else "sledgehammer")
    if why is None:
        st.checked = reply["check_text"]
    else:
        st.outcome, st.reason = step_verdict(check).outcome, why
    return step


def accept(row: Any, text: str, checked: Optional[str], who: str) -> bool:
    """``run_target``'s last word on a composed replacement: used only when it is the text the
    step's check accepted; else the row says it could not be checked."""
    if checked is not None and checked == text:
        mark_proved(row)
        return True
    row.outcome, row.reason = OUTCOME_ERROR, (f"{who} found a proof ({brief(text)}) that could not be "
                                              "checked for sorry; it is not used")
    return False


def keep_rests_note(row: Any) -> None:
    """A row left unproved after a refused proof: its reason still names the theorems, whatever a
    later stage wrote."""
    missing = [n for n in row.rests_on if n not in str(row.reason or "")]
    if missing:
        row.reason = ((f"{row.reason}; " if row.reason else "") + "a proof found earlier rests on "
                      f"{', '.join(missing)}, which still contains sorry")


def mark_proved(row: Any) -> None:
    """A row whose checked proof is used: what earlier proofs rested on is no longer its."""
    row.rests_on, row.reason = [], None


def row_fields(row: Any) -> Dict[str, Any]:
    """The row's check fields for the status body (CONTRACT §3): ``rests_on``, the sorried
    theorems its refused proofs used; ``confirmed``, the final load's word on its proof;
    ``oracles``, another oracle than skip_proof its used proof rests on (owner D3)."""
    return {"rests_on": list(row.rests_on), "confirmed": getattr(row, "confirmed", None),
            "oracles": list(getattr(row, "oracles", []) or [])}
