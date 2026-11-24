"""No fill may rest on ``sorry`` (FILL2-10, round 2 fixes E4; owner, 2026-11-21: "a lemma should
never be proven by some lemma that contains sorry"; details i = (a)).

Every proof a fill job finds (try0, sledgehammer, the isar retry, a split leaf) is checked before
its row says ``proved``: the exact text ``patched_text`` would hold is replayed at the target's
host, in the same session operation as the step that found it, and Isabelle's record of the
theorem's dependencies is walked (REPL.ML ``fill_check``; Scala ``fill_check_at_command_json``).
The check answers the lemmas the proof rests on that still contain ``sorry`` and the names the
target's own statement stores (``proves``).

- A proof that rests on no sorry is used.
- One that rests only on targets THIS job proved is used too (i = (a)): the row's
  ``depends_on`` lists their indices, and it counts only while each of them is proved in
  ``patched_text``; ``drop_unsupported`` drops it otherwise, repeatedly until stable.
- Any other proof is not used: the row is not proved, ``rests_on`` and the reason name the
  lemmas, and ``patched_text`` never holds it. A check that could not run counts as a proof
  that could not be checked (integrity first).
- A proof whose only link to an assumption resting on sorry is a theorem Isabelle proved in
  parallel (Goal.future_result lists every assumption of its block) is used as Isabelle accepts
  it: the row names the assumption in ``may_rest_on`` and its reason says it is unknown (fifth
  fix round A2; owner, 2026-11-24, Q8-3 (i) and the first priority). The check's known limits
  are listed once, in REPL.ML.

A lemma is matched to a target by what Isabelle names, never by the text: a theory fact by its
qualified name, a local fact by where its name was bound (Scala turns the command id into the
report index, so a parallel job's helpers agree). A ``sorry`` reached through no named fact
(a local fact used through the simpset) matches no target.

The checks of proofs that arrive after a cancel (``fill_results.late_step``, ``late_probe``) ran
in the same operation as their step, so they are judged as any other.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple, TypeVar

from server.app.services.backend_waits import java_error_line, reraise_poisoned
from server.app.services.sledgehammer_budget import fill_check_s
from server.app.services.success_checker import (SH_PROVED, SH_RESTS_ON_SORRY, UNNAMED_ASSUMPTION,
                                                 may_reason)

OUTCOME_RESTS_ON_SORRY = SH_RESTS_ON_SORRY  # the interactive answers' outcome too


class Candidate(NamedTuple):
    """A proof whose sorries may all be ones this job proves (an unnamed ``have … sorry`` used
    through ``then``, a ``calculation``, a lemma whose sorries sit inside ``proof … qed``,
    SORRY3-3): not used until the job's final check finds no sorry under it in patched_text (A4)."""

    text: str
    who: str
    depends_on: List[int]
    keys: List[str]  # the sorries' keys that name a target of this job
    labels: List[str]
S = TypeVar("S")  # fill_sorries.StepResult (that module imports this one)
UNNAMED = "a fact proved by sorry that has no name"
PENDING = "it is used only if the job's final check finds no sorry under it in patched_text"


# --------------------------------------------------------- in the operation's thread


def run_check(session: Any, host_index: int, text: str, timeout_s: float) -> Dict[str, Any]:
    """The backend's check of ``text`` at ``host_index``. Runs in the operation's thread, right
    after the step that found the proof. A poisoned session still ends the job (SRV-28); any
    other failure is a check that could not run."""
    try:
        return dict(session.fill_check_at_command(int(host_index), str(text), fill_check_s(timeout_s)))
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
    prior = [str(s.method or "") for s in (row.per_subgoal if row is not None else [])][: n - 1]
    text = compose(n, prior + [str(step.method or "")])
    if text is not None:
        reply["check"], reply["check_text"] = run_check(session, target.host_index, text, job.timeout_s), text
    return reply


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


def doc_tag(job: Any, row: Any) -> str:
    """Which document a row's checks ran in: the split pass reloads another text, so a local
    key (a command index and offsets) of the first pass names nothing in the second."""
    return "p2" if any(row is lr for lr in getattr(job, "leaf_results", None) or []) else "p1"


def proves_of(check: Dict[str, Any], tag: str = "p1") -> List[Tuple[str, str]]:
    """``(matching key, base name)`` for each name the target's statement stores. A theory
    fact's qualified name is the same in both passes; a local fact's key is not."""
    out = [(f"fact:{p['name']}", str(p["name"]).rsplit(".", 1)[-1])
           for p in check.get("proves") or [] if p.get("name")]
    return out + [(f"local:{tag}:{p['key']}", str(p.get("name")))
                  for p in check.get("proves_local") or [] if p.get("key")]


def culprits(check: Dict[str, Any], tag: str = "p1") -> List[Tuple[Optional[str], str]]:
    """``(key or None, label)`` for each lemma the proof rests on that contains sorry."""
    return [(key, label) for key, label, _imported in culprits3(check, tag)]


def imported(c: Dict[str, Any]) -> bool:
    """A named fact of another theory: REPL.ML's short name strips only the current theory's."""
    return c.get("short") is not None and str(c.get("short")) == str(c.get("name"))


def culprits3(check: Dict[str, Any], tag: str = "p1") -> List[Tuple[Optional[str], str, bool]]:
    """``(key or None, label, imported)``: ``imported`` when no target of this text can prove it
    (a lemma of another theory, or an assumption whose block rests on one)."""
    out: List[Tuple[Optional[str], str, bool]] = [
        (f"fact:{c.get('name')}", str(c.get("short") or c.get("name")), imported(c))
        for c in check.get("sorry") or []]
    out += [(f"local:{tag}:{c['key']}" if c.get("key") else None, str(c.get("name")), False)
            for c in check.get("sorry_local") or []]
    for c in check.get("sorry_hyp") or []:
        rests = [str(x) for x in c.get("rests") or []]
        pairs = list(zip(rests[0::2], rests[1::2]))
        out.append((f"local:{tag}:{c['key']}" if c.get("key") else None, hyp_label(c),
                    any(full != "?" and full == short for full, short in pairs)))
    return out + ([(None, UNNAMED, False)] if check.get("sorry_unnamed") else [])


UNNAMED_HYP = "an assumption obtained by a proof that rests on sorry"


def hyp_label(c: Dict[str, Any]) -> str:
    """An assumption the proof uses whose block rests on sorry (``sorry_hyp``, A1: an ``obtain …
    sorry`` fact): the fact that states it, or a description when no fact names it."""
    return str(c.get("name") or UNNAMED_HYP)


def may_links_of(check: Optional[Dict[str, Any]]) -> List[Tuple[str, str]]:
    """``(assumption, via)`` for each assumption resting on sorry that reaches the proof only
    through ``via``, a theorem Isabelle proved in parallel (``may_rest_on`` of the check; fifth
    fix round A2, owner Q8-3 (i)): the proof is used, and the row names it as unknown."""
    if not isinstance(check, dict):
        return []
    return [(str(m.get("name") or UNNAMED_ASSUMPTION), str(m.get("via") or "a theorem"))
            for m in check.get("may_rest_on") or [] if isinstance(m, dict)]


def brief(text: str, limit: int = 120) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= limit else one[: limit - 3] + "..."


def judge(job: Any, row: Any, check: Optional[Dict[str, Any]], text: str, who: str) -> Optional[str]:
    """May ``text``, the proof ``who`` found for ``row``, be used? None: yes, and the row's
    ``depends_on`` names the job's targets it rests on. Else the reason it is not used; the row's
    ``rests_on`` names the lemmas. ``check`` must be the check of exactly ``text``."""
    tag = doc_tag(job, row)
    if isinstance(check, dict) and proves_of(check, tag):
        row.proves = proves_of(check, tag)
    if isinstance(check, dict) and check.get("checked"):
        row.lemma_rests_on = [str(p) for p in check.get("prior") or []]  # Q2 (ii): named, not hidden
    if not isinstance(check, dict) or not check.get("checked"):
        why = (check or {}).get("error") if isinstance(check, dict) else None
        return (f"{who} found a proof ({brief(text)}) that could not be checked for sorry "
                f"({why or 'no check ran'}); it is not used")
    deps: List[int] = []
    blocking: List[str] = []
    open_: List[Tuple[Optional[str], str]] = []
    for key, label, other_theory in culprits3(check, tag):
        owners = [r for r in rows(job)
                  if r is not row and key is not None and key in {k for k, _ in r.proves}]
        held = [r.target.index for r in owners if proved(r)]
        if held:
            deps += held
        elif other_theory or tag != "p1":
            blocking.append(label)
        else:
            open_.append((key, label))
    if blocking or open_:
        labels = sorted(set(blocking) | {label for _, label in open_})
        row.rests_on = sorted(set(row.rests_on) | set(labels))
        found = f"{who} found a proof ({brief(text)}) that rests on {', '.join(labels)}, which still contains sorry"
        if not blocking:  # every sorry under it may be one this job proves: the final check decides (A4)
            row.may_links = may_links_of(check)
            row.candidate = Candidate(text, who, sorted(set(deps)), [k for k, _ in open_ if k], labels)
            return f"{found}; {PENDING}"
        row.may_links = []  # a refused proof's notes are not the row's
        return f"{found}; it is not used"
    row.depends_on = sorted(set(deps) | set(pass2_waits(job, row)))
    row.may_links = may_links_of(check)  # used; what it may rest on is named (A2)
    return None


def pass2_waits(job: Any, row: Any) -> List[int]:
    """A leaf found in the split pass's text waits for the final check with every proof that text
    held while those waited (owner, 2026-11-23, Q1 = (a); FILL5-1): their indices. Its check ran
    where they stood in for proofs the final check may still drop."""
    return list(getattr(job, "pass2_waits", None) or []) if doc_tag(job, row) == "p2" else []


def judge_step(job: Any, target: Any, step: S, reply: Any, isar: bool = False) -> S:
    """On the loop, once a hammer step answered: a proof whose reply carries the check of the
    target's whole replacement is judged; refused, the step is no proof (``rests_on_sorry``, or
    ``error`` when the check could not run)."""
    st: Any = step
    if st.outcome != SH_PROVED or not isinstance(reply, dict) or "check_text" not in reply:
        return step
    row, check = row_of(job, target), reply.get("check")
    if row is None:
        return step
    why = judge(job, row, check, reply["check_text"], "the isar retry" if isar else "sledgehammer")
    if why is None:
        st.checked = reply["check_text"]
    else:
        ran = isinstance(check, dict) and bool(check.get("checked"))
        st.outcome, st.reason = (OUTCOME_RESTS_ON_SORRY if ran else "error"), why
    return step


def accept(job: Any, row: Any, text: str, checked: Optional[str], who: str) -> bool:
    """``run_target``'s last word on a composed replacement: used only when it is the text the
    step's check accepted; else the row says it could not be checked."""
    if checked is not None and checked == text:
        mark_proved(job, row)
        return True
    row.outcome, row.reason = "error", (f"{who} found a proof ({brief(text)}) that could not be "
                                        "checked for sorry; it is not used")
    return False


def keep_rests_note(row: Any) -> None:
    """A row left unproved after a refused proof: its reason still names the lemmas, whatever a
    later stage wrote."""
    missing = [n for n in row.rests_on if n not in str(row.reason or "")]
    if missing:
        row.reason = ((f"{row.reason}; " if row.reason else "") + "a proof found earlier rests on "
                      f"{', '.join(missing)}, which still contains sorry")


def mark_proved(job: Any, row: Any) -> None:
    """A row whose checked proof is used: the reason says what it rests on, if anything."""
    row.rests_on, row.reason, row.candidate = [], depends_reason(job, row), None


def depends_reason(job: Any, row: Any) -> Optional[str]:
    """The reason a proved row carries: the job's own proofs it rests on, and what its lemma
    already rested on before it (owner Q2 (ii): the proof itself uses no sorry, the lemma does)."""
    parts = []
    if row.depends_on:  # targets of the text (a leaf's index is another document's)
        lines = [str(r.target.line) for r in getattr(job, "results", None) or []
                 if r.target.index in row.depends_on]
        parts.append("rests on this job's own proof of the sorry at line " + ", ".join(lines) +
                     "; it is dropped if that proof is dropped")
    if getattr(row, "lemma_rests_on", None):
        parts.append("its proof uses no sorry, but its lemma still rests on "
                     + ", ".join(row.lemma_rests_on))
    if getattr(row, "may_links", None):  # named, never refused (A2, owner Q8-3 (i))
        parts.append(may_reason(row.may_links))
    return "; ".join(parts) or None


def drop_unsupported(job: Any) -> List[Any]:
    """Drop every proved row whose ``depends_on`` names a target whose proof is not in
    ``patched_text``, until nothing changes (i = (a)). Returns the dropped rows."""
    dropped: List[Any] = []
    changed = True
    while changed:
        changed = False
        by_index = {r.target.index: r for r in job.results}
        for r in rows(job):
            lost = [i for i in r.depends_on if not proved(by_index.get(i))] if proved(r) else []
            if lost:
                where = ", ".join(str(by_index[i].target.line) for i in lost if i in by_index)
                r.outcome, r.replacement = OUTCOME_RESTS_ON_SORRY, None
                r.reason = (f"its proof rested on this job's proof of the sorry at line {where}, "
                            "which was dropped, so it is dropped too")
                r.rests_on = sorted(set(r.rests_on) | {f"line {by_index[i].target.line}"
                                                       for i in lost if i in by_index})
                dropped.append(r)
                changed = True
    return dropped


def keep_names(job: Any) -> List[str]:
    """The lemma names of the targets the job proved: sledgehammer keeps them among its facts
    (part 2 of E4: the other facts that rest on sorry are ``del:``)."""
    return sorted({name for r in rows(job) if proved(r) for _, name in r.proves})


def keep_kw(job: Any) -> Dict[str, List[str]]:
    """``sledgehammer_at_command``'s ``keep`` when the job has proved a named target (read on the
    loop, before the step's operation starts); empty, the default."""
    keep = keep_names(job)
    return {"keep": keep} if keep else {}


def row_fields(row: Any) -> Dict[str, Any]:
    """The row's FILL2-10 fields for the status body. ``may_rest_on``: the assumptions resting on
    sorry that the row's used proof may rest on, through a theorem Isabelle proved in parallel
    ([] when none, and when the row holds no proof: a dropped proof's notes are not the row's;
    the reason says why it is unknown; fifth fix round A2)."""
    holds = getattr(row, "replacement", None) is not None or getattr(row, "candidate", None) is not None
    return {"depends_on": list(row.depends_on), "rests_on": list(row.rests_on),
            "lemma_rests_on": list(getattr(row, "lemma_rests_on", []) or []),
            "may_rest_on": [name for name, _ in getattr(row, "may_links", []) or []] if holds else [],
            "confirmed": getattr(row, "confirmed", None)}
