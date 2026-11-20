"""The owner's decisions of 2026-11-20 on the evaluation harnesses (round 3, helper builder).

E9 (owner's option (b)): the MCP-comparison arbiter scores a big-step answer by its ``retry``
(the caller contract). A failed answer with no ``retry`` (a server older than the contract, such
as ``main`` at c723e06, or a body that is not an IPS answer, such as a proxy's error page)
cannot be scored, so it STOPS THE RUN: nothing more is scored. Before, it was "no verdict", and a
run against an old server dropped every failure out of pass@1. The new ``retry`` word
``unknown`` is no verdict. A call that got no answer at all keeps today's handling.

E3 (owner): the harnesses no longer repeat a refused or failed call on their own (acquire and
create, cold build, close, T6's advance, the LSP runner's arbiter call, memscale's recovery
start). The call is recorded with the server's error, detail, state and retry, and the harness
goes on.

No Isabelle, no server, no model, no MCP server: fake clients only."""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import importlib
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
_MCP_CMP = ROOT / "evaluation" / "MCP-comparison"
OK_TEXT = 'theory P imports Main begin\ntheorem t: "True" by simp\nend\n'


def _arbiter(monkeypatch: Any) -> Any:
    monkeypatch.syspath_prepend(str(_MCP_CMP))
    from common import arbiter  # pylint: disable=import-outside-toplevel
    return arbiter


def _answer(status: int, body: Any = None, raw: Optional[bytes] = None) -> httpx.Response:
    req = httpx.Request("POST", "http://x/api/v1/sessions/bigstep")
    if raw is not None:
        return httpx.Response(status, content=raw, request=req)
    return httpx.Response(status, json=body, request=req)


def _client_answering(answer: Any, calls: List[Dict[str, Any]]) -> Any:
    """A ``PoolAsyncClient`` whose big-step call returns ``answer`` (an ``httpx.Response``) or
    raises it (an exception); each call is appended to ``calls``."""

    class _Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def verify_bigstep_text(self, **kw: Any) -> Any:
            calls.append(kw)
            if isinstance(answer, BaseException):
                raise answer
            return answer

    return _Client


def _check(monkeypatch: Any, tmp_path: Path, answer: Any) -> Dict[str, Any]:
    arbiter = _arbiter(monkeypatch)
    from common.problems import Problem  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(arbiter, "PoolAsyncClient", _client_answering(answer, []))
    final = tmp_path / "P.thy"
    final.write_text(OK_TEXT, encoding="utf-8")
    problem = Problem(name="P", theorem_name="t", imports=["Main"], statement='"True"',
                      full_text="", path=final)
    return asyncio.run(arbiter.check(problem, final, gym_url="http://x"))


# --- E9: a failed answer with no `retry` stops the run ------------------------------------------

STOP_CASES = [  # (name, answer): every one a failed answer the arbiter cannot score
    ("main's failed build: 200, no retry",
     _answer(200, {"success": False, "theory_verified": False, "error": "Failed to finish proof",
                   "execution_time": 3.1})),
    ("500 with no retry", _answer(500, {"error": "internal_error", "detail": "boom"})),
    ("an old memory 503 with no retry", _answer(503, {"error": "memory_pressure", "detail": "…"})),
    ("422 with retry null", _answer(422, {"error": "invalid_request", "detail": "…", "retry": None})),
    ("a proxy's 502 page", _answer(502, raw=b"<html><body>502 Bad Gateway</body></html>")),
    ("a 200 that is not JSON", _answer(200, raw=b"<html>proxy</html>")),
    ("a JSON body that is not an object", _answer(500, raw=b'"Internal Server Error"')),
]


@pytest.mark.parametrize("name,answer", STOP_CASES, ids=[c[0] for c in STOP_CASES])
def test_e9_a_failed_answer_with_no_retry_stops_the_run(monkeypatch: Any, tmp_path: Path,
                                                         name: str, answer: httpx.Response) -> None:
    with pytest.raises(BaseException) as info:  # pylint: disable=broad-exception-caught
        _check(monkeypatch, tmp_path, answer)
    stop = info.value
    assert type(stop).__name__ == "ArbiterStop", (name, repr(stop))
    # not an Exception: no `except Exception` of a runner can record it as one attempt's failure
    assert not isinstance(stop, Exception)
    msg = str(stop)
    assert f"HTTP {answer.status_code}" in msg and "no `retry`" in msg, msg
    assert "nothing more is scored" in msg and "caller contract" in msg, msg


def test_e9_a_solved_answer_with_no_retry_is_still_scored(monkeypatch: Any, tmp_path: Path) -> None:
    """An old server's success carries no `retry` either: it is a verdict (solved)."""
    verdict = _check(monkeypatch, tmp_path, _answer(200, {"success": True, "theory_verified": True}))
    assert verdict["solved"] is True and not verdict.get("no_verdict")


UNKNOWN_CASES = [  # the server's new `retry: unknown` (main builder, round 3): no retry_after_s
    ("503 memory_pressure", {"error": "memory_pressure", "detail": "…", "state": "unchanged",
                             "retry": "unknown", "memory_state": "critical"}),
    ("503 pool_full", {"error": "pool_full", "detail": "…", "state": "unchanged", "retry": "unknown"}),
    ("503 bigstep_time_cut", {"error": "bigstep_time_cut", "detail": "…", "state": "unchanged",
                              "retry": "unknown", "build_s": 1.0, "waited_s": 9.0, "timeout_s": 10.0}),
    ("big-step out of memory, now a 503", {"error": "memory_pressure", "detail": "the build ran out of "
                                           "memory", "state": "unchanged", "retry": "unknown"}),
]


@pytest.mark.parametrize("name,body", UNKNOWN_CASES, ids=[c[0] for c in UNKNOWN_CASES])
def test_e9_retry_unknown_is_no_verdict(monkeypatch: Any, tmp_path: Path, name: str,
                                        body: Dict[str, Any]) -> None:
    verdict = _check(monkeypatch, tmp_path, _answer(503, body))
    assert verdict["solved"] is False and verdict["no_verdict"] is True, (name, verdict)
    assert verdict["retry"] == "unknown" and body["error"] in verdict["error"]


@pytest.mark.parametrize("exc", [httpx.ReadTimeout("read timed out"),
                                 httpx.ConnectError("connection refused")],
                         ids=["timeout", "connection error"])
def test_e9_no_answer_at_all_keeps_today_s_handling(monkeypatch: Any, tmp_path: Path,
                                                    exc: Exception) -> None:
    """No answer is no verdict on the attempt (left out of pass@1); the run goes on."""
    verdict = _check(monkeypatch, tmp_path, exc)
    assert verdict["solved"] is False and verdict["no_verdict"] is True
    assert verdict["error"].startswith(f"gym arbiter: {type(exc).__name__}")


# --- E9 in every runner: the stop is not caught as one attempt's failure ------------------------

_RUNNERS = {  # module -> its results folder under runs/
    "run_isabelle_pool_server": "isabelle_pool_server",
    "run_isabelle_pool_server_lsp": "isabelle_pool_server_lsp",
    "run_isabelle_mcp": "isabelle_mcp",
    "run_autocorrode_iq": "autocorrode",
}
# the problem parser wants `theorem … sorry`; the arbiter strips comments, so this file is
# sorry-free for it and reaches the (fake) server even when a runner copies it as the final file
_PROBLEM = 'theory {name} imports Main begin\ntheorem {thm}: "True" by simp (* sorry *)\nend\n'


def _runner_world(monkeypatch: Any, tmp_path: Path, module: str, answer: Any) -> Any:
    """``module``'s ``main`` over two problems x two repeats, with no MCP server and no model
    (each attempt fails at its start, as a dead MCP server would), its final files present, and
    the arbiter's client answering ``answer``. Returns (runner, arbiter calls, results path)."""
    pytest.importorskip("openai", reason="the harness imports the OpenAI SDK")
    pytest.importorskip("mcp", reason="the harness imports the MCP SDK")
    monkeypatch.syspath_prepend(str(_MCP_CMP))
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

    class NoModel:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

    for mod in (runner, mcp_client):
        for name in ("mcp_session", "mcp_session_startup_retry"):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, no_mcp)
    for mod in (runner, model):
        if hasattr(mod, "ModelClient"):
            monkeypatch.setattr(mod, "ModelClient", NoModel)
    monkeypatch.delenv("IQ_MCP_ALLOWED_ROOTS", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(arbiter, "PoolAsyncClient", _client_answering(answer, calls))
    problems = tmp_path / "problems"
    problems.mkdir()
    out = tmp_path / "runs" / _RUNNERS[module]
    out.mkdir(parents=True)
    for name in ("P1", "P2"):
        text = _PROBLEM.format(name=name, thm=name.lower())
        (problems / f"{name}.thy").write_text(text, encoding="utf-8")
        for rep in range(2):
            (out / f"{name}_rep{rep}.thy").write_text(text, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [module, "--thy-dir", str(problems), "--repeats", "2"])
    return runner, calls, out / "results.jsonl"


def _rows(results: Path) -> List[Any]:
    from common.metrics import load_results  # pylint: disable=import-outside-toplevel
    return load_results(results) if results.exists() else []


@pytest.mark.parametrize("module", list(_RUNNERS))
def test_e9_every_runner_stops_at_an_answer_with_no_retry(monkeypatch: Any, tmp_path: Path,
                                                          capsys: Any, module: str) -> None:
    runner, calls, results = _runner_world(
        monkeypatch, tmp_path, module, _answer(500, {"error": "internal_error", "detail": "boom"}))
    with pytest.raises(BaseException) as info:  # pylint: disable=broad-exception-caught
        asyncio.run(runner.main())
    capsys.readouterr()
    assert type(info.value).__name__ == "ArbiterStop", repr(info.value)
    assert len(calls) == 1, f"{module}: the arbiter was called {len(calls)} times"
    assert _rows(results) == [], f"{module}: an unscorable attempt was recorded"


@pytest.mark.parametrize("module", list(_RUNNERS))
def test_e9_every_runner_goes_on_when_the_arbiter_got_no_answer(monkeypatch: Any, tmp_path: Path,
                                                                capsys: Any, module: str) -> None:
    runner, calls, results = _runner_world(
        monkeypatch, tmp_path, module, httpx.ConnectError("connection refused"))
    asyncio.run(runner.main())
    capsys.readouterr()
    rows = _rows(results)
    assert len(calls) == 4 and len(rows) == 4, (module, len(calls), len(rows))
    assert all(r.arbiter_no_verdict and not r.arbiter_solved for r in rows)


def test_e9_the_entry_points_end_a_stopped_run_with_its_message(monkeypatch: Any,
                                                               capsys: Any) -> None:
    """Each runner's ``__main__`` (and the arbiter's own) goes through ``run_until_stopped``:
    a stop ends the run with exit status 2 and the stop's message, not a traceback."""
    arbiter = _arbiter(monkeypatch)

    async def stopped() -> None:
        arbiter.verdict_of(500, {"error": "internal_error"})

    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(stopped())
    err = capsys.readouterr().err
    assert info.value.code == 2 and "HTTP 500" in err and "nothing more is scored" in err, err
    for path in [*(_MCP_CMP / f"{m}.py" for m in _RUNNERS), _MCP_CMP / "common" / "arbiter.py"]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        guard = next(n for n in tree.body if isinstance(n, ast.If)
                     and ast.unparse(n.test) == "__name__ == '__main__'")
        calls = [ast.unparse(c.func) for c in ast.walk(guard) if isinstance(c, ast.Call)]
        assert "run_until_stopped" in calls and "asyncio.run" not in calls, (path.name, calls)


# --- E3: the harnesses do not repeat a refused or failed call on their own ---------------------
# Owner (2026-11-20): "it is up to the caller whether to retry, so no automatic retry should be
# allowed". A refused or failed call is recorded with the server's error, detail, state and
# retry, and the harness goes on.

_TM = ROOT / "evaluation" / "training_metrics"
_MEMSCALE = ROOT / "evaluation" / "memory_scaling"
_THY = 'theory {name}\n  imports Main\nbegin\n\nlemma {name}_1: "True" by simp\n\nend\n'
_BODY = {"error": "memory_pressure", "detail": "used 91% of 14336 MB", "state": "unchanged",
         "retry": "unknown"}


def _fields(status: int, body: Dict[str, Any]) -> Dict[str, Any]:
    """The refusal as the harness records it."""
    return {"status": status, **{k: body.get(k) for k in ("error", "detail", "state", "retry")}}


def _refused(status: int, body: Dict[str, Any]) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://x/api/v1/sessions")
    return httpx.HTTPStatusError(f"{status} {body['error']}", request=req,
                                 response=httpx.Response(status, json=body, request=req))


class _Retried(BaseException):
    """Raised by a fake on a second call: a BaseException, so no harness handler hides it."""


def _tm(monkeypatch: Any) -> Any:
    monkeypatch.syspath_prepend(str(_TM))
    import trainmetrics  # pylint: disable=import-outside-toplevel
    return trainmetrics


def _cf(tmp_path: Path, name: str = "Ta") -> Any:
    from trainmetrics import corpus  # pylint: disable=import-outside-toplevel
    p = tmp_path / f"{name}.thy"
    p.write_text(_THY.format(name=name), encoding="utf-8")
    return corpus.load_file(p)


def _no_sleep(monkeypatch: Any, module: Any) -> List[float]:
    """``asyncio.sleep`` recorded, not slept (``module.asyncio`` is the shared asyncio)."""
    waits: List[float] = []

    async def no_sleep(s: float, *_a: Any) -> None:
        waits.append(s)

    monkeypatch.setattr(module.asyncio, "sleep", no_sleep)
    return waits


class _Refusing:
    """A server that refuses every acquire and create with ``status`` and ``body``."""

    def __init__(self, status: int = 503, body: Optional[Dict[str, Any]] = None) -> None:
        self.status, self.body = status, dict(body or _BODY)
        self.calls = 0

    async def acquire_session(self, **_kw: Any) -> Any:
        self.calls += 1
        raise _refused(self.status, self.body)

    async def create_session(self, **_kw: Any) -> Any:
        self.calls += 1
        raise _refused(self.status, self.body)


@pytest.mark.parametrize("word", ["memory_pressure", "pool_full"])
def test_e3_a_refused_acquire_is_recorded_not_retried(monkeypatch: Any, tmp_path: Path,
                                                      word: str) -> None:
    """The census and T1 path (``replay_file_fresh``): one acquire, the refusal recorded."""
    _tm(monkeypatch)
    from trainmetrics import replay  # pylint: disable=import-outside-toplevel
    waits = _no_sleep(monkeypatch, replay)
    srv = _Refusing(body=dict(_BODY, error=word))
    rr = asyncio.run(replay.replay_file_fresh(srv, _cf(tmp_path), heap="HOL"))
    assert srv.calls == 1 and waits == [], (srv.calls, waits)
    assert word in rr.acquire_error and rr.blocks == []
    assert getattr(rr, "acquire_refusal", None) == _fields(503, dict(_BODY, error=word))
    assert rr.acquire_retries == 0 and rr.acquire_wait_s == 0.0  # kept in the schema, always 0


def test_e3_the_t5_and_t6_acquires_record_the_refusal(monkeypatch: Any, tmp_path: Path) -> None:
    _tm(monkeypatch)
    from trainmetrics import replay, t5_core, t6_core  # pylint: disable=import-outside-toplevel
    waits = _no_sleep(monkeypatch, replay)
    srv = _Refusing()
    rec5 = asyncio.run(t5_core.run_file(srv, _cf(tmp_path), [], None, {"blocks": []}, heap="HOL",
                                        registry={}, on_change=lambda _r: None))
    assert srv.calls == 1 and "memory_pressure" in rec5.acquire_error
    assert getattr(rec5, "acquire_refusal", None) == _fields(503, _BODY)
    srv = _Refusing(body=dict(_BODY, error="pool_full"))
    cell = type("Cell", (), {"client": srv, "heap": "HOL", "events": []})()
    rec6 = t6_core.FileRecord(worker=0, stem="Ta")
    assert asyncio.run(t6_core._acquire(cell, _cf(tmp_path), rec6)) is None  # noqa: SLF001
    assert srv.calls == 1 and waits == []
    want = _fields(503, dict(_BODY, error="pool_full"))
    assert getattr(rec6, "acquire_refusal", None) == want
    event = cell.events[0]
    assert event["kind"] == "acquire" and event.get("refusal") == want and event["retries"] == 0


def test_e3_a_refused_create_is_recorded_not_retried(monkeypatch: Any, tmp_path: Path) -> None:
    """T3 creates a session per state: one create, the refusal recorded."""
    _tm(monkeypatch)
    from tests.test_trainmetrics_t3 import _setup  # pylint: disable=import-outside-toplevel
    from trainmetrics import replay, run_t3  # pylint: disable=import-outside-toplevel
    waits = _no_sleep(monkeypatch, replay)
    files, census = _setup(tmp_path, names=("Ta",))
    srv = _Refusing(body=dict(_BODY, error="pool_full"))
    rec = asyncio.run(run_t3.run_state(srv, files[0], 1, census["files"][0], heap="HOL",
                                       registry={}, on_change=lambda _r: None))
    assert srv.calls == 1 and waits == [] and rec.error.startswith("create: ")
    assert getattr(rec, "create_refusal", None) == _fields(503, dict(_BODY, error="pool_full"))
    assert rec.create_retries == 0 and rec.create_wait_s == 0.0


def test_e3_t4_records_a_refused_acquire_and_a_refused_build(monkeypatch: Any,
                                                            tmp_path: Path) -> None:
    _tm(monkeypatch)
    from trainmetrics import replay, run_t4  # pylint: disable=import-outside-toplevel
    waits = _no_sleep(monkeypatch, replay)
    cf = _cf(tmp_path)
    srv = _Refusing()
    rows = asyncio.run(run_t4.in_session_file(srv, cf, {0}, {"blocks": [{"proved": True}]},
                                              heap="HOL", registry={}, on_change=lambda _r: None))
    assert srv.calls == 1 and rows and all(r.stopped.startswith("acquire: ") for r in rows)
    assert all(getattr(r, "refusal", None) == _fields(503, _BODY) for r in rows)

    class Builds:
        calls = 0

        async def verify_bigstep_text(self, stem: str, text: str, **_kw: Any) -> Any:
            Builds.calls += 1
            if Builds.calls > 1:
                raise _Retried("the refused build was sent again")
            return _answer(503, dict(_BODY, error="pool_full"))

    async def one() -> Any:
        return await run_t4.cold_build(Builds(), "Ta", _THY.format(name="Ta"), heap="HOL", timeout_s=60,
                                       sem=asyncio.Semaphore(1))

    cold = asyncio.run(one())
    assert Builds.calls == 1 and waits == [] and cold["accepted"] is None and cold["http"] == 503
    assert cold.get("refusal") == _fields(503, dict(_BODY, error="pool_full"))
    assert cold["retries"] == 0  # kept in the schema, always 0


def test_e3_close_all_closes_each_session_once(monkeypatch: Any) -> None:
    """A close the server refuses (409 session_busy) is reported with the lease and the server's
    fields, so it can be closed by hand; it is not sent again."""
    _tm(monkeypatch)
    from trainmetrics import replay  # pylint: disable=import-outside-toplevel
    busy = {"error": "session_busy", "detail": "another operation holds the session",
            "state": "unchanged", "retry": "after_seconds"}

    class Closer:
        def __init__(self) -> None:
            self.tries: Dict[str, int] = {}

        async def close_session(self, sid: str, lease_id: Optional[str] = None) -> Any:
            self.tries[sid] = self.tries.get(sid, 0) + 1
            if self.tries[sid] > 1:
                raise _Retried(f"the close of {sid} was sent again")
            if sid == "busy":
                raise _refused(409, busy)
            if sid == "gone":
                raise _refused(404, {"error": "session_gone", "detail": "…", "state": "discarded",
                                     "retry": "new_session"})
            return {}

    cl = Closer()
    sessions = [replay.SessionRef("busy", "l1"), replay.SessionRef("gone", "l2"),
                replay.SessionRef("ok", "l3")]
    left = asyncio.run(replay.close_all(cl, sessions))
    assert cl.tries == {"busy": 1, "gone": 1, "ok": 1}
    assert [(x["session_id"], x["lease_id"]) for x in left] == [("busy", "l1")]
    assert "session_busy" in left[0]["error"] and left[0].get("refusal") == _fields(409, busy)


def test_e3_a_failed_advance_stops_the_file_without_a_retry(tmp_path: Path) -> None:
    """T6: a corpus block the census proved that does not prove stops the file at once
    (``advance_failed``); it is not sent again at the maximum budget."""
    from tests.test_trainmetrics_t6 import Fake, _cell, _events, _setup  # noqa: PLC0415
    files, census, originals = _setup(tmp_path, names=("Ta",))
    cf = files[0]
    srv = Fake(originals, flaky={cf.blocks[0]: 2})  # the corpus candidate and the advance fail
    body = _cell(tmp_path, srv, files, census, workers=1)
    adv = [e for e in _events(tmp_path) if e["kind"] == "advance" and e.get("index", 0) == 0]
    assert len(adv) == 1 and not adv[0].get("retried"), adv
    assert all(t != 600.0 for chunk, t in srv.budgets if chunk == cf.blocks[0])
    assert body["summary"]["stopped"] == [("Ta", 0, "advance_failed")]
    assert body["summary"]["advances"]["retried"] == 0


def test_e3_the_lsp_runner_scores_each_attempt_once(monkeypatch: Any, tmp_path: Path,
                                                   capsys: Any) -> None:
    """A 503 from the arbiter's server is no verdict on that attempt; it is not sent again."""
    module = "run_isabelle_pool_server_lsp"
    runner, _calls, results = _runner_world(monkeypatch, tmp_path, module, None)
    # the removed retry waited 15 s; on a tree that still has it, the test must not wait
    monkeypatch.setattr(runner, "ARBITER_RETRY_S", 0.0, raising=False)
    calls: List[str] = []

    async def fake_check(problem: Any, path: Path, gym_url: str, **_kw: Any) -> Dict[str, Any]:
        calls.append(problem.name)
        return {"solved": False, "error": "HTTP 503 memory_pressure: used 91%", "build_log": "",
                "retry": "unknown", "no_verdict": True}

    monkeypatch.setattr(runner, "check", fake_check)
    asyncio.run(runner.main())
    capsys.readouterr()
    rows = _rows(results)
    assert calls == ["P1", "P1", "P2", "P2"], calls
    assert len(rows) == 4 and all(r.arbiter_no_verdict for r in rows)


def test_e3_memscale_recovery_is_one_try(monkeypatch: Any, tmp_path: Path) -> None:
    """E3 pressure: after the stop and the release, one more session is asked for once; a
    refusal is recorded with the server's fields."""
    monkeypatch.syspath_prepend(str(_MEMSCALE))
    from memscale import experiments  # pylint: disable=import-outside-toplevel
    from tests.test_memscale_experiments import FakeIPS, _workload  # noqa: PLC0415
    monkeypatch.setattr(experiments, "_dmesg_oom", lambda: [])
    _no_sleep(monkeypatch, experiments)

    class StillRefusing(FakeIPS):
        after: List[int] = []

        async def start_session(self, i: int) -> None:
            if self.released:
                StillRefusing.after.append(i)
                if len(StillRefusing.after) > 1:
                    raise _Retried("the refused start was sent again")
            if i >= 3:
                raise _refused(503, _BODY)
            self.started.append(i)

    drv = StillRefusing()
    body = asyncio.run(experiments.pressure(drv, _workload(tmp_path), tmp_path / "p",
                                            max_sessions=10))
    assert len(StillRefusing.after) == 1 and drv.released == 1  # one start after the release
    assert body["outcome"] == "ok" and body["recovery_s"] is None
    assert body.get("recovery_refusal") == _fields(503, _BODY)
