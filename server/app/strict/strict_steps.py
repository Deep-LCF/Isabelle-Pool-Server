"""Small-step strict mode and the oracle walk (U16, SRV-33; owner 2026-11-16, O9, O10, O13).

Every route that puts submitted text into a session goes through here: ``POST …/commands``
and ``verify_chunk`` (``guarded``), ``PUT …/document`` and the ``fill_sorries`` input
(``check_document``). ``/diagnostic`` keeps its allowlist.

- **Before a step**, one overlay query on the document's last command (REPL.ML
  ``strict_before``, built on ``IPS_Strict.ML``, which every session loads with its wrapper
  theory): in the strict mode the door findings of the request text, i.e. U14's cheat words
  and unnamed top-level goals found by Isabelle's lexer and statement grammar with the
  theory's keywords (owner, 2026-11-16: "Isabelle lexer"), refused with 422 before anything
  runs. In both modes the prover keeps the theory's own fact names under the step's token
  (round 3 review IR-37: the list no longer crosses Py4J or the overlay arguments).
- **The step.** In the strict mode a step that fails is rolled back by the backend in the same
  call (owner O15 (a)), as a failing chunk already is; so only a successful step stays.
- **After it**, one on the step's last command (``strict_after``). Its door reads the kept
  step's own commands as PIDE parsed them (round 3 review IR-19: text after a malformed
  span lexes differently from the request alone): the door findings (strict; a finding
  rolls the step back and answers 422), whether the step states an unnamed goal or has a
  ``sorry``; and the facts the step added that rest on an oracle, quickcheck's generator
  equations excluded (as in U14).
- **The verdict.** A fact resting on ``skip_proof`` alone (a visible ``sorry`` or
  ``\\<proof>``, in this step or an earlier one) sets ``used_sorry`` (O9: a flagged
  placeholder), in both modes (O10). In the strict mode a fact resting on any other oracle
  fails the step, which is rolled back (``error_kind: "oracle"``). The permissive mode
  refuses nothing; a step whose goal is unnamed adds no fact to walk, so its ``used_sorry``
  says whether the theory already holds a fact resting on ``sorry`` (O13).
- **A failed proof** is a ``failed`` row, not a failed walk (round 3 review IR-21, IR-22).
  When the step itself failed, its failed facts are that failure: Isabelle's error stands and
  no flag is set. When the step succeeded, a failed row is a new fact resting on an earlier
  proof that failed (kept by a permissive step or a document): it is not genuinely proved, so
  ``used_sorry`` (permissive), or the step fails and is rolled back (strict).
- A document is checked after its load (its imports' keywords exist only then), its door
  over the whole node. In the strict mode (owner Q1, 2026-11-16, "Reset on all three") a
  document keeps Isabelle's own errors, and anything the guard refuses or cannot vouch for
  resets it: a door finding (422), a fact resting on another oracle (the load fails), a check
  that could not run, and a load that timed out (it is never kept running unchecked, so
  B-23's kept run is the permissive mode's only). The fill input is refused (422) instead.
- A rollback that fails leaves the state unknown: the session is poisoned and discarded
  (404 ``session_poisoned``, as decision D1), never reported as rolled back (IR-38).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, NoReturn, Optional, Tuple

from server.app.core.config import Server
from server.app.core.logging import get_logger
from server.app.errors import (BackendError, BackendRunningTimeout, BackendTimeout, ResetStartFailed,
                               SessionPoisoned, State, StrictRefused)
from server.app.smallstep import clean_start
from server.app.gateway.backend_waits import (
    POISONED_TEXT,
    probe_budget_ms,
    probe_wait_s,
    reraise_poisoned,
    reset_wait_s,
)
from server.app.errors import ERROR_KIND_PROBE_FAILED

logger = get_logger(__name__)

ERROR_KIND_ORACLE = "oracle"
SORRY_ORACLE = "skip_proof"


def strict() -> bool:
    """The strict mode (``ISABELLE_ALLOW_ML_COMMANDS=false``), read per call."""
    return not Server.ALLOW_ML_COMMANDS


@dataclass
class Before:
    """What ``strict_before`` saw on the command before the step; ``token`` names the fact
    names the prover kept for the query after it ("": none, every fact counts as new)."""
    findings: List[str] = field(default_factory=list)
    token: str = ""
    failed: bool = False  # the query failed: old facts would count as new (IR-49)


@dataclass
class Verdict:
    """The walk's report on one step, chunk or document."""
    used_sorry: bool = False
    oracles: Optional[List[Dict[str, Any]]] = field(default_factory=list)  # None: no walk
    failing: List[Dict[str, Any]] = field(default_factory=list)
    failed: List[Dict[str, str]] = field(default_factory=list)  # facts whose proof failed
    error: Optional[str] = None  # set when the step fails here
    error_kind: Optional[str] = None
    rolled_back: bool = False  # the step's text was discarded here: its reads are void (IR-50)
    note: Optional[str] = None  # the walk could not run: the flags are assumed (caller-reporting G6)


def unverified(why: str) -> "Verdict":
    """No walk: nothing vouches for the text, so ``used_sorry`` is assumed and ``oracles`` is
    unknown; ``note`` says so, so a flag is never read as a finding (G6)."""
    return Verdict(used_sorry=True, oracles=None,
                   note=f"the oracle walk could not run ({why}): used_sorry is assumed, not found, "
                        "and oracles are unknown")


def _first_line(exc: BaseException) -> str:
    """An exception's first line: a Py4J error carries the Java stack trace (IR-51)."""
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0]


def _call(sess: Any, fn: Callable[[], Any]) -> str:
    return str(sess._call_backend(fn, timeout=probe_wait_s()) or "")  # pylint: disable=protected-access


def _rows(raw: str) -> List[Tuple[str, str]]:
    return [(tag, rest) for tag, _, rest in (line.partition("\t") for line in raw.split("\n")) if tag]


def before(sess: Any, text: str) -> Before:
    """The pre-step query. One that fails, or finds no host (the step begins the theory),
    leaves the door to the query after the step, and every fact counts as new."""
    token = secrets.token_hex(8)
    try:
        raw = _call(sess, lambda: sess.backend.raw.strict_before(
            text, strict(), token, probe_budget_ms()))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        logger.warning("strict_before failed (%s); checking after the step", exc)
        return Before(failed=True)
    b = Before(token=token)
    for tag, rest in _rows(raw):
        if tag == "finding":
            b.findings.append(rest)
    return b


def _short(name: str) -> str:
    return name.split(".", 1)[1] if "." in name else name  # the theory's qualifier dropped


@dataclass
class After:
    """What ``strict_after`` saw on the step's last command."""
    findings: List[str] = field(default_factory=list)
    unnamed: bool = False
    sorry: bool = False
    rows: List[Dict[str, Any]] = field(default_factory=list)
    failed: List[Dict[str, str]] = field(default_factory=list)
    theory_sorry: Optional[bool] = None


def after(sess: Any, b: Before, door: str) -> After:
    """The post-step query; ``door``: "step" (the kept step's own commands), "document" (the
    whole node) or "" (nothing kept to read). Raises when the query itself fails (budget, an
    ML error outside the walk); the caller decides what that means."""
    raw = _call(sess, lambda: sess.backend.raw.strict_after(
        strict(), door, b.token, probe_budget_ms()))
    a = After()
    for tag, rest in _rows(raw):
        if tag == "finding":
            a.findings.append(rest)
        elif tag == "unnamed":
            a.unnamed = rest == "1"
        elif tag == "sorry":
            a.sorry = rest == "1"
        elif tag == "oracle":
            name, _, oracles = rest.partition("\t")
            a.rows.append({"fact": _short(name),
                           "oracles": sorted({o.strip().rsplit(".", 1)[-1]
                                              for o in oracles.split(",") if o.strip()})})
        elif tag == "failed":
            name, _, why = rest.partition("\t")
            a.failed.append({"fact": _short(name), "error": why.replace("\u2302", "")})  # IR-44: no ⌂
        elif tag == "theory_sorry":
            a.theory_sorry = rest == "1"
    return a


def failed_proofs(v: Verdict) -> Optional[List[Dict[str, str]]]:
    """The response's ``failed_proofs`` (IR-44): null when no walk ran, as ``oracles``."""
    return None if v.oracles is None else v.failed


def judge(a: After, own_sorry: bool = False, step_ok: bool = True) -> Verdict:
    """The verdict from the walk (pure; the module docstring states the rules). ``step_ok``:
    Isabelle reported no failure of the step's own commands."""
    rows = a.rows
    v = Verdict(oracles=rows, failed=a.failed)
    on_failed = step_ok and bool(a.failed)  # new facts resting on an earlier failed proof
    v.used_sorry = (own_sorry or a.sorry or any(SORRY_ORACLE in r["oracles"] for r in rows)
                    or (a.unnamed and not strict() and bool(a.theory_sorry))
                    or (on_failed and not strict()))
    if strict():
        v.failing = [r for r in rows if any(o != SORRY_ORACLE for o in r["oracles"])]
        reasons = [f"fact `{r['fact']}` rests on {', '.join(r['oracles'])}" for r in v.failing]
        if on_failed:
            reasons += [f"fact `{r['fact']}` rests on a proof that failed ({r['error']})"
                        for r in a.failed]
        if v.failing:
            v.error_kind = ERROR_KIND_ORACLE
        if reasons:
            v.error = ("IPS strict check: " + "; ".join(reasons)
                       + " (the strict mode accepts no oracle but sorry's, and no failed proof)")
    return v


def _rolled_back(sess: Any, why: str) -> None:
    """Roll the kept text back; if that fails, the state is unknown (IR-38, D1): the session
    is poisoned, and the app's handler discards it (404 ``session_poisoned``)."""
    try:
        sess.rollback()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        logger.error("rollback after %s failed: %s; the session is discarded", why, exc)
        sess.poisoned = True
        raise SessionPoisoned(f"{POISONED_TEXT} (the rollback after {why} failed: {exc})") from None


def ran_unchecked(sess: Any, exc: BaseException) -> NoReturn:
    """A wait that expired while the backend ran (O8) leaves a text that may finish later,
    unchecked: the strict mode discards the session (round 3 review IR-48). A reset would wait
    behind that very job on the session's one worker. Re-raises otherwise."""
    if strict() and isinstance(exc, BackendRunningTimeout):
        logger.error("strict: a wait expired while the backend ran; the session is discarded")
        sess.poisoned = True
        raise SessionPoisoned(f"{POISONED_TEXT} (strict mode: the wait expired while the text "
                              "ran, so it could not be checked)") from None
    raise exc


def guarded(sess: Any, text: str, run: Callable[[], Any], *,
            kept: Callable[[Any], bool], own_sorry: Callable[[Any], bool] = lambda _o: False,
            ran: Callable[[Any], bool] = lambda _o: True,
            ok: Callable[[Any], bool] = lambda _o: True,
            in_node: Callable[[Any], bool] = lambda _o: False) -> Tuple[Any, Verdict]:
    """``run`` (a step or a chunk) between the two queries; inside the session's operation.
    ``kept(out)``: the text stayed in the document: a step or chunk that succeeded (a failed
    chunk, a timed-out step and, in the strict mode, a failed step are rolled back by the
    backend; IR-38). ``ran(out)``: the session is still fit to query (no dead prover).
    ``ok(out)``: Isabelle reported no failure of the step's own commands. ``in_node(out)``: the
    backend's word that a failed text is still in the node (a step: Scala's ``in_node``), so its
    flags are read from it (IR-45); never guessed from the mode, since a step the backend rolled
    back or never inserted would read the previous step's commands (IR-60)."""
    b = before(sess, text)
    if strict() and b.findings:
        raise StrictRefused(b.findings)  # nothing ran
    try:
        out = run()
    except BackendRunningTimeout as exc:
        ran_unchecked(sess, exc)
    if not ran(out):
        return out, Verdict(oracles=None)
    is_kept = kept(out)
    try:
        a = after(sess, b, "step" if is_kept or in_node(out) else "")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        v = unverified(_first_line(exc))  # cannot vouch for it
        if strict() and is_kept:
            _rolled_back(sess, "a check that could not run")
            v.error = (f"the strict check could not run ({_first_line(exc)}); the step was rolled back: "
                       "retry it (G41)")
            v.rolled_back = True
            v.error_kind = ERROR_KIND_PROBE_FAILED
        return out, v
    if a.findings:  # the door on PIDE's own commands of the step
        if is_kept:
            _rolled_back(sess, "a door finding")
        raise StrictRefused(a.findings, State.ROLLED_BACK)  # the backend or the walk removed it
    if b.failed:  # IR-49: no names from before the step, so the walk cannot tell old from new
        v = unverified("the query before the step failed")  # cannot vouch for it
        if strict() and is_kept:
            _rolled_back(sess, "a check that could not run")
            v.error = ("the strict check could not run (the query before the step failed); "
                       "the step was rolled back: retry it")
            v.error_kind, v.rolled_back = ERROR_KIND_PROBE_FAILED, True
        return out, v
    v = judge(a, own_sorry(out), ok(out))
    if v.error and is_kept:
        _rolled_back(sess, "a strict finding")
        v.error = (v.error or "") + "; the text was rolled back"
        v.rolled_back = True
    return out, v


def _reset_document(sess: Any, what: str = "the strict reset", unrun_safe: bool = False) -> None:
    """Reset the document; if that fails, the state is unknown (IR-46): poisoned, as
    ``_rolled_back``, and the app's handler discards the session. Also the document load's
    reset (caller-reporting G21: a reset whose new prover failed left an unusable session).
    ``unrun_safe`` (the load's reset, review CR-6): a reset whose wait expired before it ran
    left the document as it was, so its 504 (nothing changed, retry safe) passes through. A
    strict reset never: the refused text would stay in the node."""
    try:
        sess._call_backend(lambda: sess.backend.raw.reset(), timeout=reset_wait_s())  # pylint: disable=protected-access
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        if unrun_safe and isinstance(exc, BackendTimeout) and not isinstance(exc, BackendRunningTimeout):
            raise
        logger.error("strict reset failed: %s; the session is discarded", exc)
        sess.poisoned = True
        if isinstance(exc, BackendError):  # the JVM answered: its new prover did not start
            raise ResetStartFailed(f"{POISONED_TEXT} ({what} failed: {_first_line(exc)})",
                                   _first_line(exc)) from None
        raise SessionPoisoned(f"{POISONED_TEXT} ({what} failed: {_first_line(exc)})") from None
    sess._reset_bookkeeping()  # pylint: disable=protected-access
    clean_start.settled(sess)  # a new lease's owed reset (A3)
    if getattr(sess, "background_since", None) is not None:
        sess.background_since = None  # the reset stopped the kept run (SRV-23)


reset_document = _reset_document  # the document load's reset (session.load_document, G21)


def check_document(sess: Any, *, refuse_oracles: bool = False, own_sorry: bool = False,
                   ok: bool = True, timed_out: bool = False) -> Verdict:
    """After a document load: the door over the whole node as PIDE parsed it (strict), and the
    walk over every fact the theory stores; the module docstring states what resets it.
    ``refuse_oracles`` (the fill input): every strict refusal raises StrictRefused, except a
    timed-out load, which starts no job anyway. ``timed_out``: the load did not settle, so
    nothing can be checked yet."""
    if timed_out:
        v = unverified("the load did not finish")  # nothing vouches for an unfinished load
        if strict():
            _reset_document(sess)
            v.error = ("strict mode: the load did not finish within its timeout, so it could "
                       "not be checked and the document was reset; retry with a larger timeout")
        return v
    try:
        a = after(sess, Before(), "document")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        reraise_poisoned(exc)
        v = unverified(_first_line(exc))
        if strict():
            _reset_document(sess)
            v.error = f"the strict check could not run ({_first_line(exc)}); the document was reset"
            v.error_kind = ERROR_KIND_PROBE_FAILED
            if refuse_oracles:
                raise StrictRefused([v.error], State.RESET)
        return v
    v = judge(a, own_sorry, ok)
    if a.findings or v.error:  # both only in the strict mode
        _reset_document(sess)
        if a.findings or refuse_oracles:
            raise StrictRefused(a.findings + ([v.error] if v.error else []), State.RESET)
        v.error = f"{v.error}; the document was reset"
    return v
