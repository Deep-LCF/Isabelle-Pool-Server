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
#: ``safe``, ``after_seconds``, ``unknown``, ``check_state``, ``new_session``, ``never``; nor do
#: a timeout and a connection error. A failed answer with no ``retry`` stops the run.
VERDICT_RETRIES = frozenset({"change_input", "larger_timeout"})


class ArbiterStop(BaseException):
    """The arbiter's server gave a failed answer with no ``retry``: a server older than the
    caller contract (``main`` at c723e06 is one) or a body that is not an IPS answer (a proxy's
    error page). Its failures cannot be scored, so the run stops and nothing more is scored
    (owner, 2026-11-20, E9 (b)): scored on, every failure would drop out of pass@1. A
    ``BaseException``, as ``KeyboardInterrupt``: it passes ``check``'s ``except Exception``, and
    no runner's ``except Exception`` can record it as one attempt's failure."""


def _unscorable(status: int, data: Any) -> str:
    seen = (f"error={data.get('error')!r}, detail={str(data.get('detail'))[:200]!r}"
            if isinstance(data, dict) else f"a body that is not a JSON object: {str(data)[:200]!r}")
    return (f"the arbiter server's answer (HTTP {status}) has no `retry` (it predates the caller "
            f"contract, or is not an IPS answer): its failures cannot be scored; nothing more is "
            f"scored. The answer: {seen}")


def run_until_stopped(main: Coroutine[Any, Any, Any]) -> None:
    """``asyncio.run(main)`` for an entry point: an ``ArbiterStop`` ends the run with its message
    and exit status 2, not a traceback."""
    try:
        asyncio.run(main)
    except ArbiterStop as stop:
        print(f"\nSTOPPED: {stop}", file=sys.stderr)
        raise SystemExit(2) from None


def verdict_of(status: int, data: Any) -> dict[str, Any]:
    """The arbiter's verdict from the server's big-step answer, whatever its HTTP status: solved
    (2xx, ``theory_verified``), unsolved (its ``retry`` is in ``VERDICT_RETRIES``, so a strict
    server's 422 refusal of a cheat is unsolved), or no verdict (any other ``retry``: a 200
    ``check_unavailable``, a 409 ``bigstep_busy``, a 503 ``memory_pressure``, ``pool_full`` or
    ``bigstep_time_cut``). A failed answer with no ``retry`` (none, or null; a body that is not
    a JSON object) raises ``ArbiterStop``."""
    body = data if isinstance(data, dict) else {}
    solved = 200 <= status < 300 and bool(body.get("theory_verified"))
    retry = body.get("retry")
    if not solved and retry is None:
        raise ArbiterStop(_unscorable(status, data))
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


async def check(
    problem: Problem,
    final_thy_path: Path,
    gym_url: str,
    field: str = "HOL",
) -> dict[str, object]:
    """Return {"solved": bool, "error": str|None, "build_log": str, "ml_mode": str|None,
    "no_verdict": bool}: ``no_verdict`` when the server gave no verdict on the text, which is
    not "unsolved". The answer decides by its ``retry``, 2xx or not (``verdict_of``); a
    timeout and a connection error (no answer at all) are no verdict, and the run goes on. A
    failed answer with no ``retry``, a body that is not JSON included, raises ``ArbiterStop``:
    the run stops (owner, 2026-11-20, E9).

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

    # 3. Derive parent session (field) and dependencies from imports
    # that live in non-HOL sessions (only imports with a dot like
    # "HOL-Computational_Algebra.Computational_Algebra").
    deps: list[str] = []
    effective_field = field
    for imp in problem.imports:
        if "." in imp:
            parent = imp.split(".")[0]
            if parent and parent not in deps and parent != "Main":
                deps.append(parent)
    # If there are external session imports, use the first as parent (field).
    # Complex_Main and other HOL-internal imports stay with field="HOL".
    if deps:
        effective_field = deps[0]

    # 4. Send to the Isabelle Pool Server via async client.
    # Budget note: the FIRST arbiter call for a problem importing a heavy session
    # (e.g. HOL-Computational_Algebra) also builds that parent session; 300 s was
    # not enough and produced false "unsolved" verdicts with an empty ReadTimeout.
    # Later calls reuse the cached heap and are fast. Pre-building once
    # (`isabelle build -b HOL-Computational_Algebra` in the container) avoids
    # paying this during scoring at all.
    build_budget = float(os.environ.get("ARBITER_BUILD_TIMEOUT_S", "900"))
    try:
        async with PoolAsyncClient(base_url=gym_url, timeout=build_budget + 60.0) as client:
            resp = await client.verify_bigstep_text(
                theory_name=problem.name,
                theory_text=final_text,
                field=effective_field,
                timeout=build_budget,
            )
            try:
                data = resp.json()
            except ValueError:
                data = resp.text  # not JSON (a proxy's page): no `retry`, the run stops
            return verdict_of(resp.status_code, data)  # ArbiterStop passes the handler below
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