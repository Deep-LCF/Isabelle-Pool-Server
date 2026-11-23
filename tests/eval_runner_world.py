"""Fakes that drive the four MCP-comparison runners' ``main()`` with no MCP server, no model and
no arbiter server (round 4, decision 9: Part D of ``BUILDER_BRIEF_ROUND2_FIXES.md``). Not a test
module: the ``test_round2_fixes_eval_*`` modules and ``test_round2_decisions_eval`` import it.

Three agents:

- ``setup_crash``: the MCP server never comes up, so each attempt fails before the agent's
  first round (the runner's timer never starts).
- ``round_crash``: setup passes, the timer starts, and the model's first call raises.
- ``done``: setup passes and the model answers DONE at once; each runner writes its final file
  and the arbiter (a fake client) scores it.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.util
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
MCP_CMP = ROOT / "evaluation" / "MCP-comparison"

RUNNERS = {  # module -> its folder under runs/
    "run_isabelle_pool_server": "isabelle_pool_server",
    "run_isabelle_pool_server_lsp": "isabelle_pool_server_lsp",
    "run_isabelle_mcp": "isabelle_mcp",
    "run_autocorrode_iq": "autocorrode",
}
# the problem parser wants `theorem … sorry`; the arbiter strips comments, so this file is
# sorry-free for it and reaches the (fake) server even when a runner copies it as the final file
PROBLEM = 'theory {name} imports Main begin\ntheorem {thm}: "True" by simp (* sorry *)\nend\n'
CLEAN = 'theory {name} imports Main begin\ntheorem {thm}: "True" by simp\nend\n'
NAMES = ("P1", "P2")


def answer(status: int, body: Any = None, raw: Optional[bytes] = None) -> httpx.Response:
    req = httpx.Request("POST", "http://x/api/v1/sessions/bigstep")
    if raw is not None:
        return httpx.Response(status, content=raw, request=req)
    return httpx.Response(status, json=body, request=req)


SOLVED = answer(200, {"success": True, "theory_verified": True, "ml_mode": "strict"})
#: The arbiter server's GET / in these worlds (a server with the caller contract).
SERVER_ROOT = {"service": "Isabelle Pool Server", "version": "0.1.0", "status": "healthy",
               "ml_mode": "strict", "gateway_alive": True, "max_pool_size": 3}
UNSOLVED = answer(200, {"success": False, "theory_verified": False, "error": "Failed",
                        "retry": "change_input", "ml_mode": "strict"})
#: The arbiter server's GET /api/v1/memory (round 4+ facts; the preflight refuses a server
#: without ``admission``, owner 2026-11-23, Q6 (ii) (a)).
MEMORY_FACTS = {"state": "ok", "memory": {"used_mb": 1.0, "limit_mb": 14336.0},
                "admission": {"enforced": True,
                              "sessions": {"HOL": {"admit": True, "headroom_mb": 9000.0}},
                              "build": {"admit": True, "headroom_mb": 7000.0}},
                "suspension": {"active": False, "since": None, "cause": None,
                               "sessions_marked": 0},
                "sessions": [], "leased": [], "evictable": []}
#: The arbiter server's GET /api/v1/heaps/available: the build host's heap images (the
#: preflight asks it, not the runner's OS, which heaps exist and on which platform; EVAL3-5).
HEAPS_LISTING = {"heaps": [
    {"session": s, "platform": "polyml-5.9.2_x86_64_32-linux", "size_mb": 100.0,
     "modified": "2026-11-23T00:00:00Z", "origin": o, "path": f"/heaps/{s}"}
    for s, o in (("Pure", "distribution"), ("HOL", "distribution"), ("HOL-Library", "user"))]}


def client_answering(answers: Any, calls: List[Dict[str, Any]]) -> Any:
    """A ``PoolAsyncClient`` whose big-step calls answer from ``answers``: one answer (an
    ``httpx.Response``, or an exception to raise) for every call, a list taken in order, or a
    function of the request's keywords. Each call is appended to ``calls``."""

    class _Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def memory_status(self) -> Dict[str, Any]:
            return dict(MEMORY_FACTS)

        async def list_available_heaps(self) -> Dict[str, Any]:
            return HEAPS_LISTING

        async def verify_bigstep_text(self, **kw: Any) -> Any:
            calls.append(kw)
            if callable(answers) and not isinstance(answers, (httpx.Response, BaseException)):
                ans = answers(kw)  # an answer chosen by the request
            else:
                ans = answers[len(calls) - 1] if isinstance(answers, list) else answers
            if isinstance(ans, BaseException):
                raise ans
            return ans

    return _Client


class _Round:
    """A model round with no tool call (``common.model.RoundResult``'s fields)."""

    def __init__(self, text: str) -> None:
        self.assistant_text = text
        self.tool_calls: List[Any] = []
        self.usage = {"input_tokens": 1, "output_tokens": 1}
        self.latency_s = 0.0
        self.finish_reason = "stop"
        self.reasoning_text = None


class _Session:
    vendor_instructions = None


def _tool(name: str, args: Dict[str, Any]) -> str:  # pylint: disable=too-many-return-statements
    """What each MCP tool answers in the ``done`` and ``round_crash`` worlds."""
    if name in ("source", "isabelle_source"):  # the chunk runner's final file
        theory = _Session.theory  # type: ignore[attr-defined]
        return json.dumps({"source": CLEAN.format(name=theory, thm=theory.lower())})
    if name in ("proof_state", "isabelle_proof_state"):
        return json.dumps({"proof_finished": True})
    if name == "read_file":  # I/Q's buffer: numbered lines of the work file
        text = Path(args["path"]).read_text(encoding="utf-8")
        return json.dumps({"content": "".join(f"{i + 1}:{ln}\n"
                                              for i, ln in enumerate(text.splitlines()))})
    if name == "get_sorry_positions":
        return json.dumps({"count": 1})
    if name == "get_document_info":
        return json.dumps({"status": {"running": 0, "unprocessed": 0, "is_processed": True},
                           "error_count": 0})
    if name == "isabelle_evaluation_status":
        return "clean"
    return "ok"


@dataclasses.dataclass
class World:
    runner: Any
    calls: List[Dict[str, Any]]  # the arbiter's big-step calls
    runs: Path                   # runs/
    system_dir: Path             # runs/<system>/
    problems: Path

    def results_files(self) -> List[Path]:
        return sorted(self.system_dir.rglob("results.jsonl"))

    def rows(self) -> List[Any]:
        from common.metrics import load_results  # pylint: disable=import-outside-toplevel
        out: List[Any] = []
        for path in self.results_files():
            out.extend(load_results(path))
        return out

    def finals(self) -> List[Path]:
        """The final files in the folders that hold a results.jsonl (runs/<system>/ before
        decision 9's run folders, each run's folder after)."""
        return sorted(p for f in self.results_files() for p in f.parent.glob("*_rep*.thy"))

    def run_dirs(self) -> List[Path]:
        """The run folders (decision 9): those with a manifest."""
        return sorted(p.parent for p in self.system_dir.rglob("manifest.json"))


def runner_world(monkeypatch: Any, tmp_path: Path, module: str, answers: Any, *,
                 agent: str = "setup_crash", stale: bool = True, preflight: bool = False) -> World:
    """``module``'s ``main`` over two problems x two repeats, with the arbiter's client answering
    ``answers``. ``stale``: final files of an earlier run lie in ``runs/<system>/``.
    ``preflight``: the real preflight runs (its probes go to the same fake client); else it
    passes without a probe."""
    pytest.importorskip("openai", reason="the harness imports the OpenAI SDK")
    pytest.importorskip("mcp", reason="the harness imports the MCP SDK")
    monkeypatch.syspath_prepend(str(MCP_CMP))
    runner = importlib.import_module(module)
    from common import arbiter, mcp_client, model  # pylint: disable=import-outside-toplevel
    from common import config as cfgmod  # pylint: disable=import-outside-toplevel

    base = cfgmod.load()
    cfg = dataclasses.replace(
        base, paths=dataclasses.replace(base.paths, runs_dir=tmp_path / "runs"),
        isabelle_mcp_container=dataclasses.replace(base.isabelle_mcp_container, host_work_dir=None),
        arbiter_gym_url="http://arbiter.invalid")
    monkeypatch.setattr(runner, "load", lambda: cfg)

    @asynccontextmanager
    async def no_mcp(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no MCP server in this test")
        yield  # pragma: no cover  pylint: disable=unreachable

    @asynccontextmanager
    async def fake_mcp(*_a: Any, **_k: Any) -> Any:
        yield _Session()

    async def list_tools(_session: Any) -> List[Any]:
        return []

    async def call_tool(_session: Any, name: str, args: Dict[str, Any]) -> str:
        return _tool(name, args)

    class Model:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        async def chat(self, messages: List[Dict[str, Any]], **_k: Any) -> Any:
            if agent == "round_crash":
                raise RuntimeError("the model API is down")
            first = str(messages[0].get("content", ""))
            for name in NAMES:  # which problem this attempt is on (the chunk runner's source)
                if f"'{name}'" in first or f"{name}.thy" in first or f"Theory: {name}" in first:
                    _Session.theory = name  # type: ignore[attr-defined]
            return _Round("DONE")

    session_cm = no_mcp if agent == "setup_crash" else fake_mcp
    for mod in (runner, mcp_client):
        for name in ("mcp_session", "mcp_session_startup_retry"):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, session_cm)
        for name, fn in (("call_tool", call_tool), ("list_tools", list_tools)):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, fn)
    for mod in (runner, model):
        if hasattr(mod, "ModelClient"):
            monkeypatch.setattr(mod, "ModelClient", Model)
    monkeypatch.delenv("IQ_MCP_ALLOWED_ROOTS", raising=False)
    monkeypatch.delenv("ARBITER_LIGHT_HOST", raising=False)  # the build host decides
    monkeypatch.setenv("IQ_AUTH_TOKEN", "test-token")
    for name in ("SORRY_CHECK_POLL_S", "DONE_SETTLE_POLL_S", "SETUP_EVAL_POLL_S"):
        if hasattr(runner, name):
            monkeypatch.setattr(runner, name, 0.0)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(arbiter, "PoolAsyncClient", client_answering(answers, calls))
    if importlib.util.find_spec("common.rundir") is not None:  # decision 9's run folders
        from common import rundir  # pylint: disable=import-outside-toplevel

        async def server_facts(url: str, *_a: Any, **_k: Any) -> Dict[str, Any]:
            root = dict(SERVER_ROOT)
            return {"url": url, "read_at": "t", "ok": True, "root": root, "error": None,
                    "stable": {k: root.get(k) for k in rundir.STABLE_FACTS}}

        monkeypatch.setattr(rundir, "read_server_facts", server_facts)
    if importlib.util.find_spec("common.preflight") is not None and not preflight:
        from common import preflight as pre  # pylint: disable=import-outside-toplevel

        async def passed(url: str, problems: List[Any], **_k: Any) -> Dict[str, Any]:
            return {"server": await rundir.read_server_facts(url), "probes": [], "skipped": [],
                    "light_host": False}

        monkeypatch.setattr(pre, "run_preflight", passed)
    problems = tmp_path / "problems"
    problems.mkdir()
    out = tmp_path / "runs" / RUNNERS[module]
    out.mkdir(parents=True)
    for name in NAMES:
        text = PROBLEM.format(name=name, thm=name.lower())
        (problems / f"{name}.thy").write_text(text, encoding="utf-8")
        if stale:
            for rep in range(2):
                (out / f"{name}_rep{rep}.thy").write_text(text, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [module, "--thy-dir", str(problems), "--repeats", "2"])
    return World(runner, calls, tmp_path / "runs", out, problems)
