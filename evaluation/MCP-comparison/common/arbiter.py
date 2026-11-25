"""Neutral solved check via Isabelle Pool Server bigstep endpoint."""
from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from typing import Any, Coroutine

# Repo root must be importable BEFORE the client import (this previously sat
# below it, so `python -m common.arbiter` always died with ModuleNotFoundError).
_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from client.async_client import PoolAsyncClient

from .problems import Problem

# A proof left open: `sorry`, `oops`, or `\<proof>`, Isabelle's dummy proof (Pure.thy: "dummy
# proof (quick-and-dirty mode only!)"). Searched outside comments (re-audit G2).
_SORRY_RE = re.compile(r"\b(sorry|oops)\b|\\<proof>")


def strip_comments(text: str) -> str:
    """Remove Isabelle's nested ``(* … *)`` comments, keeping their newlines: the rule of the
    server's canonical parse (``theory_parsing.strip_theory_comments``), copied because the
    evaluation may import the client only; a test pins the two together."""
    out: list[str] = []
    depth, i, n = 0, 0, len(text)
    while i < n:
        if text.startswith("(*", i):
            depth, i = depth + 1, i + 2
        elif depth and text.startswith("*)", i):
            depth, i = depth - 1, i + 2
        else:
            if not depth or text[i] == "\n":
                out.append(text[i])
            i += 1
    return "".join(out)


def _contains_sorry_parsed(text: str) -> bool:
    return bool(_SORRY_RE.search(strip_comments(text)))


def states_target(text: str, name: str) -> bool:
    """A ``theorem`` or ``lemma`` named exactly ``name``, outside comments (re-audit G2: a
    substring test passed a name that only began with the target's, or one in a comment). The
    statement itself is not compared with the problem's: that comes with the checker."""
    pattern = rf"(?<![\w'])(?:theorem|lemma)\s+{re.escape(name)}(?![\w'.])"
    return re.search(pattern, strip_comments(text)) is not None


#: The answers that are a verdict on the text, by the caller contract's ``retry`` (re-audit
#: FILL-5, FILL-6): the text must change, or the proof needs more time than it was given (a
#: build that had its whole budget). Every other ``retry`` says nothing about the text:
#: ``safe``, ``after_seconds``, ``unknown``, ``check_state``, ``new_session``; nor do a timeout
#: and a connection error. An answer that proves the run's setup wrong stops the run
#: (``setup_fault``).
VERDICT_RETRIES = frozenset({"change_input", "larger_timeout"})

#: The arbiter's scoring rule, recorded with each run and each row (re-audit EVAL2-5): the
#: answer's ``retry`` decides (B1), a setup fault stops the run (E9, narrowed by decision 9),
#: a crash before the agent's first round is setup failed (decision 9).
RULE = "2026-11-21 (retry decides; stop on setup faults; setup failed apart)"

#: The one part of a big-step request that is the attempt's text. Every other input
#: (``timeout``, ``field``, ``theory_name``, ``dependencies``) the arbiter writes itself
#: (re-audit EVAL2-1): a 422 on it is the run's setup, not the attempt.
TEXT_LOC = ("body", "theory")


class ArbiterStop(BaseException):
    """The arbiter's server gave an answer that proves the run's setup is wrong, so no later
    attempt can be scored either (owner, 2026-11-20, E9 (b); narrowed 2026-11-21, decision 9):
    a failed answer with no ``retry`` (a server older than the caller contract, such as ``main``
    at c723e06), a body that is not an IPS answer (a proxy's error page), ``retry: never`` (a
    path the server does not serve: a wrong ``arbiter.gym_url``), a 422 on the arbiter's own
    input (its ``loc`` is not the text: ``ARBITER_BUILD_TIMEOUT_S`` above the server's cap, a
    field or theory name the schema refuses), or ``theory_name_refused`` (a problem named after
    a global theory). The run stops and nothing more is scored. Every other failure is no
    verdict, and the run goes on. A ``BaseException``, as ``KeyboardInterrupt``: it passes
    ``check``'s ``except Exception``, and no runner's ``except Exception`` can record it as one
    attempt's failure."""


def _unscorable(status: int, data: Any) -> str:
    seen = (f"error={data.get('error')!r}, detail={str(data.get('detail'))[:200]!r}"
            if isinstance(data, dict) else f"a body that is not a JSON object: {str(data)[:200]!r}")
    return (f"the arbiter server's answer (HTTP {status}) has no `retry` (it predates the caller "
            f"contract, or is not an IPS answer): its failures cannot be scored; nothing more is "
            f"scored. The answer: {seen}")


def _own_input_errors(status: int, body: dict[str, Any]) -> list[str]:
    """The errors of a 422 ``invalid_request`` that refuse an input the arbiter wrote itself
    (each error's ``loc`` names the input; only ``body.theory`` is the attempt's text). Empty
    when every error is on the text, or the answer is not such a 422."""
    detail = body.get("detail")
    if status != 422 or body.get("error") != "invalid_request" or not isinstance(detail, list):
        return []
    own = []
    for err in detail:
        loc = tuple(str(x) for x in err.get("loc", ())) if isinstance(err, dict) else ()
        if loc[:2] != TEXT_LOC:
            msg = err.get("msg") if isinstance(err, dict) else err
            own.append(f"{'.'.join(loc) or '?'}: {str(msg)[:160]}")
    return own


def setup_fault(status: int, data: Any) -> str | None:
    """Why a failed answer proves the run's setup wrong (the ``ArbiterStop`` message), or None
    when it is a verdict on the text or no verdict (decision 9, the narrowed stop)."""
    if not isinstance(data, dict) or data.get("retry") is None:
        return _unscorable(status, data)
    if data["retry"] == "never":
        return (f"the arbiter server answered HTTP {status} with `retry: never` "
                f"(error={data.get('error')!r}, detail={str(data.get('detail'))[:200]!r}): a "
                f"path it does not serve, so `arbiter.gym_url` is wrong; nothing more is scored.")
    own = _own_input_errors(status, data)
    if own:
        return (f"the arbiter server refused the arbiter's own request (HTTP 422 on "
                f"{'; '.join(own)}): the run's setup is wrong (ARBITER_BUILD_TIMEOUT_S above the "
                f"server's ISABELLE_REQUEST_TIMEOUT_CAP, a field or theory name it refuses), not "
                f"the attempt's text; nothing more is scored.")
    if status == 422 and data.get("error") == "theory_name_refused":
        return (f"the arbiter server refused the problem's theory name (HTTP 422 "
                f"theory_name_refused: {str(data.get('detail'))[:200]}): rename the problem; "
                f"nothing more is scored.")
    return None


class PreflightRefused(Exception):
    """The check before the first attempt (``common.preflight``) found the run's setup wrong:
    the run does not start, and nothing is scored (decision 9, 9d). The message says what to
    fix."""


def run_until_stopped(main: Coroutine[Any, Any, Any]) -> None:
    """``asyncio.run(main)`` for an entry point: an ``ArbiterStop`` ends the run with its message
    and exit status 2, a ``PreflightRefused`` with its message and exit status 3, not a
    traceback."""
    try:
        asyncio.run(main)
    except ArbiterStop as stop:
        print(f"\nSTOPPED: {stop}", file=sys.stderr)
        raise SystemExit(2) from None
    except PreflightRefused as refused:
        print(f"\nREFUSED (nothing ran): {refused}", file=sys.stderr)
        raise SystemExit(3) from None


def build_budget_s() -> float:
    """The arbiter's build budget (``ARBITER_BUILD_TIMEOUT_S``, default 900 s)."""
    return float(os.environ.get("ARBITER_BUILD_TIMEOUT_S", "900"))


def build_target(imports: list[str], field: str = "HOL") -> tuple[str, list[str]]:
    """The parent session (``field``) and the other sessions a theory with these imports needs:
    the sessions of its dotted imports (``HOL-Computational_Algebra.Computational_Algebra``),
    the first of them as the parent. Complex_Main and other HOL-internal imports stay with
    ``field``. Only the parent is sent: a theory that imports from two sessions does not build
    (the server's ROOT has no ``sessions`` clause; EVAL-D9-1), which the preflight's header
    probe shows before any attempt."""
    deps: list[str] = []
    for imp in imports:
        if "." in imp:
            parent = imp.split(".")[0]
            if parent and parent not in deps and parent != "Main":
                deps.append(parent)
    return (deps[0] if deps else field), deps


async def submit(gym_url: str, theory_name: str, text: str, field: str) -> tuple[int, Any]:
    """One big-step request (never sent again): the answer's status and its body (the JSON, or
    the raw text when it is not JSON, which ``verdict_of`` stops on). A timeout or a connection
    error raises."""
    # Budget note: the FIRST arbiter call for a problem importing a heavy session
    # (e.g. HOL-Computational_Algebra) also builds that parent session; the preflight's header
    # probe pays it before any attempt (decision 9). Pre-building once
    # (`isabelle build -b HOL-Computational_Algebra` in the container) avoids it entirely.
    budget = build_budget_s()
    async with PoolAsyncClient(base_url=gym_url, timeout=budget + 60.0) as client:
        resp = await client.verify_bigstep_text(
            theory_name=theory_name, theory_text=text, field=field, timeout=budget)
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, resp.text  # not JSON (a proxy's page): no `retry`


def verdict_of(status: int, data: Any) -> dict[str, Any]:
    """The arbiter's verdict from the server's big-step answer, whatever its HTTP status: solved
    (2xx, ``theory_verified``), unsolved (its ``retry`` is in ``VERDICT_RETRIES``, so a strict
    server's 422 refusal of a cheat, whose ``loc`` is the text, is unsolved), or no verdict (any
    other ``retry``: a 200 ``check_unavailable``, a 409 ``bigstep_busy``, a 503
    ``memory_pressure``, ``pool_full`` or ``bigstep_time_cut``, a 500). A failed answer that
    proves the run's setup wrong (``setup_fault``) raises ``ArbiterStop``."""
    body = data if isinstance(data, dict) else {}
    solved = 200 <= status < 300 and bool(body.get("theory_verified"))
    if not solved:
        fault = setup_fault(status, data)
        if fault is not None:
            raise ArbiterStop(fault)
    retry = body.get("retry")
    word, why = body.get("error"), body.get("detail")
    error = None if solved else (
        (f"{word}: {why}" if word and why else word or why) or f"HTTP {status}: no readable answer")
    return {"solved": solved, "error": error, "build_log": str(body or data),
            "ml_mode": body.get("ml_mode"), "retry": retry,
            "no_verdict": not solved and retry not in VERDICT_RETRIES}


def record_verdict(result: Any, verdict: dict[str, Any]) -> None:
    """Put a verdict on an attempt's result: the score and, with it, the verifying server's mode
    (review §5, audit F7). A permissive server's score may rest on ML in the final file; no
    check of the file says whether it does (the gate was removed, owner 2026-11-19). An arbiter
    that gave no answer (``no_verdict``: the server refused, failed or did not answer in time)
    is no score at all: the attempt is left out of pass@1 (results round B2, verify M-N3; which
    answers are no verdict: ``verdict_of``, re-audit FILL-5, FILL-6)."""
    result.arbiter_solved = bool(verdict["solved"])
    result.arbiter_ml_mode = verdict.get("ml_mode")
    result.arbiter_no_verdict = bool(verdict.get("no_verdict"))
    result.arbiter_rule = RULE


async def check(
    problem: Problem,
    final_thy_path: Path,
    gym_url: str,
    field: str = "HOL",
) -> dict[str, object]:
    """Return {"solved": bool, "error": str|None, "build_log": str, "ml_mode": str|None,
    "no_verdict": bool}: ``no_verdict`` when the server gave no verdict on the text, which is
    not "unsolved". The answer decides by its ``retry``, 2xx or not (``verdict_of``); a
    timeout and a connection error (no answer at all) are no verdict, and the run goes on: a
    timeout never stops a run. An answer that proves the run's setup wrong (``setup_fault``; a
    body that is not JSON included) raises ``ArbiterStop``: the run stops (owner, 2026-11-20,
    E9; narrowed 2026-11-21, decision 9).

    Submits the theory to the Isabelle Pool Server's bigstep endpoint
    (POST /api/v1/sessions/bigstep), a fresh build: review §5's condition 2.
    The server must be running with a warm session pool. A permissive server is
    allowed (owner, 2026-11-19); the answer's `ml_mode` goes with the score
    (audit F7).
    """
    final_thy_path = Path(final_thy_path)
    if not final_thy_path.exists():
        return {"solved": False, "error": f"file not found: {final_thy_path}", "build_log": ""}

    final_text = final_thy_path.read_text(encoding="utf-8")

    # 1. No sorry/oops/\<proof> outside comments
    if _contains_sorry_parsed(final_text):
        return {"solved": False, "error": "file still contains sorry/oops", "build_log": ""}

    # 2. Target theorem present, by its exact name and outside comments
    if not states_target(final_text, problem.theorem_name):
        return {
            "solved": False,
            "error": f"target theorem {problem.theorem_name} not found",
            "build_log": "",
        }

    # 3. The parent session (field) from the imports (build_target), then one request.
    effective_field, _deps = build_target(problem.imports, field)
    try:
        status, data = await submit(gym_url, problem.name, final_text, effective_field)
        return verdict_of(status, data)  # ArbiterStop passes the handler below
    except Exception as e:
        # Include the exception TYPE: httpx.ReadTimeout etc. often have an empty
        # str(), which used to yield an undiagnosable "gym arbiter: " error.
        return {"solved": False, "error": f"gym arbiter: {type(e).__name__}: {e}", "build_log": "",
                "no_verdict": True}


if __name__ == "__main__":
    from .config import load
    from .problems import parse_thy

    if len(sys.argv) != 3:
        print("Usage: python -m common.arbiter <original.thy> <final.thy>")
        sys.exit(1)
    cfg = load()
    problem = parse_thy(Path(sys.argv[1]))

    async def _main():
        verdict = await check(
            problem,
            Path(sys.argv[2]),
            gym_url=cfg.arbiter_gym_url or "http://localhost:8000",
        )
        print(f"solved={verdict['solved']} ml_mode={verdict.get('ml_mode')} "
              f"no_verdict={bool(verdict.get('no_verdict'))}")
        if verdict["error"]:
            print(f"error={verdict['error']}")

    run_until_stopped(_main())