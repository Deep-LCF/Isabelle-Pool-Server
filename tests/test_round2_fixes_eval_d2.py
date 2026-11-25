"""D2 of the round-2 fixes (``BUILDER_BRIEF_ROUND2_FIXES.md`` Part D; decision 9): the arbiter's
stop, narrowed to answers that prove the run's setup wrong (re-audit EVAL2-1).

The run stops on: no ``retry``; a body that is not JSON (or not a JSON object); ``retry:
never`` (a path the server does not serve); a 422 on the arbiter's own input, told apart by the
error's ``loc`` (``body.timeout``, ``body.field``, ``body.theory_name``, ``body.dependencies``;
``body.theory`` is a refusal of the text, which scores unsolved); ``theory_name_refused``.
Every other failure is no verdict, and the run goes on. A timeout never stops a run.

The reviewer's scratch tests ``r2audit_EVAL/test_eval_r2.py::E1`` and
``eval_d9/test_eval_d9.py::D1``, inverted. The server is the real app through ``TestClient``
(the isolation round's fake session manager); no Isabelle."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
from fastapi.testclient import TestClient

from server.app.core.config import Server
from server.app.main import app
from tests.eval_runner_world import MCP_CMP, RUNNERS, answer, runner_world
from tests.test_isolation_round import world  # noqa: F401  pylint: disable=unused-import

OK = 'theory P imports Main begin\ntheorem t: "True" by simp\nend\n'
ML_TEXT = 'theory P imports Main begin\nML \\<open>val x = 1\\<close>\ntheorem t: "True" by simp\nend\n'


def _arbiter(monkeypatch: Any) -> Any:
    monkeypatch.syspath_prepend(str(MCP_CMP))
    from common import arbiter  # pylint: disable=import-outside-toplevel
    return arbiter


def _post(client: TestClient, path: str = "/api/v1/sessions/bigstep", **payload: Any) -> Any:
    body = {"theory_name": "P", "theory": OK, "field": "HOL", "timeout": 60, **payload}
    return client.post(path, json=body)


def _outcome(arbiter: Any, status: int, body: Any) -> str:
    try:
        v = arbiter.verdict_of(status, body)
    except BaseException as exc:  # pylint: disable=broad-exception-caught
        assert type(exc).__name__ == "ArbiterStop", repr(exc)
        assert not isinstance(exc, Exception)
        return f"stop: {exc}"
    return "solved" if v["solved"] else ("no verdict" if v["no_verdict"] else "unsolved")


OWN_INPUT = [  # (name, the request's change, the loc the server names)
    ("timeout above the cap", {"timeout": 3700}, "body.timeout"),
    ("a field the schema refuses", {"field": "HOL Foo"}, "body.field"),
    ("a theory name the schema refuses", {"theory_name": "a/b"}, "body.theory_name"),
    ("dependencies the schema refuses", {"dependencies": ["a b"]}, "body.dependencies"),
]


@pytest.mark.parametrize("name,change,loc", OWN_INPUT, ids=[c[0] for c in OWN_INPUT])
def test_d2_a_422_on_the_arbiter_s_own_input_stops_the_run(world: Any, monkeypatch: Any,
                                                           name: str, change: Dict[str, Any],
                                                           loc: str) -> None:
    """EVAL2-1 (scratch E1, D1 inverted): a correct proof whose request the server refuses
    before it reads the text. Before: "unsolved", for every attempt of every system."""
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = _post(client, **change)
    assert resp.status_code == 422 and resp.json()["retry"] == "change_input", resp.text
    got = _outcome(_arbiter(monkeypatch), 422, resp.json())
    assert got.startswith("stop: "), (name, got)
    assert loc in got and "the arbiter's own request" in got and "nothing more is scored" in got


def test_d2_a_strict_refusal_of_the_text_is_still_unsolved(world: Any, monkeypatch: Any) -> None:
    """A 422 whose every ``loc`` is ``body.theory`` is a verdict on the text (FILL-5)."""
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = _post(client, theory=ML_TEXT)
    assert resp.status_code == 422, resp.text
    assert [e["loc"] for e in resp.json()["detail"]] == [["body", "theory"]]
    assert _outcome(_arbiter(monkeypatch), 422, resp.json()) == "unsolved"


def test_d2_retry_never_stops_the_run(world: Any, monkeypatch: Any) -> None:
    """A wrong path on an IPS server (404 ``never``, scratch E6 inverted): ``arbiter.gym_url``
    is wrong. Before: no verdict, and the run went on with every attempt no verdict."""
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = _post(client, path="/api/v1/api/v1/sessions/bigstep")
    assert resp.status_code == 404 and resp.json()["retry"] == "never"
    got = _outcome(_arbiter(monkeypatch), 404, resp.json())
    assert got.startswith("stop: ") and "retry: never" in got and "gym_url" in got, got


def test_d2_theory_name_refused_stops_the_run(world: Any, monkeypatch: Any) -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = _post(client, theory_name="Main", theory=OK.replace("theory P", "theory Main"))
    assert resp.status_code == 422 and resp.json()["error"] == "theory_name_refused"
    got = _outcome(_arbiter(monkeypatch), 422, resp.json())
    assert got.startswith("stop: ") and "theory_name_refused" in got, got


GO_ON = [  # every other failure: no verdict (or unsolved), never a stop
    ("409 bigstep_busy", 409, {"error": "bigstep_busy", "state": "unchanged",
                               "retry": "after_seconds"}, "no verdict"),
    ("503 memory_pressure", 503, {"error": "memory_pressure", "retry": "unknown"}, "no verdict"),
    ("503 bigstep_time_cut", 503, {"error": "bigstep_time_cut", "retry": "unknown"}, "no verdict"),
    ("500 internal_error", 500, {"error": "internal_error", "retry": "check_state"}, "no verdict"),
    ("200 check_unavailable", 200, {"success": False, "theory_verified": False,
                                    "error_kind": "check_unavailable", "retry": "safe"},
     "no verdict"),
    ("200 larger_timeout", 200, {"success": False, "retry": "larger_timeout"}, "unsolved"),
    ("422 with a string detail and change_input", 422, {"error": "strict_refused",
                                                        "detail": "…", "retry": "change_input"},
     "unsolved"),
    # EVAL2-7: solved needs a 2xx (mutation M8 survived the earlier tests)
    ("409 with theory_verified true", 409, {"theory_verified": True, "retry": "after_seconds"},
     "no verdict"),
]


@pytest.mark.parametrize("name,status,body,want", GO_ON, ids=[c[0] for c in GO_ON])
def test_d2_every_other_failure_goes_on(monkeypatch: Any, name: str, status: int,
                                        body: Dict[str, Any], want: str) -> None:
    assert _outcome(_arbiter(monkeypatch), status, body) == want, name


STOPS = [  # the stops that were already there (E9), each with its own reason
    ("no retry", 200, {"success": False, "theory_verified": False}, "no `retry`"),
    ("retry null", 422, {"error": "invalid_request", "detail": "…", "retry": None}, "no `retry`"),
    ("not a JSON object", 500, "Internal Server Error", "not a JSON object"),
]


@pytest.mark.parametrize("name,status,body,why", STOPS, ids=[c[0] for c in STOPS])
def test_d2_the_earlier_stops_stay(monkeypatch: Any, name: str, status: int, body: Any,
                                   why: str) -> None:
    got = _outcome(_arbiter(monkeypatch), status, body)
    assert got.startswith("stop: ") and why in got, (name, got)


@pytest.mark.parametrize("exc", [httpx.ReadTimeout("read timed out"),
                                 httpx.ConnectError("connection refused")],
                         ids=["timeout", "connection error"])
def test_d2_a_timeout_never_stops_the_run(monkeypatch: Any, tmp_path: Path, capsys: Any,
                                          exc: Exception) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", exc, agent="done",
                         stale=False)
    asyncio.run(world.runner.main())
    capsys.readouterr()
    rows = world.rows()
    assert len(world.calls) == 4 and len(rows) == 4
    assert all(r.arbiter_no_verdict and not r.arbiter_solved for r in rows)


_TIMEOUT_422 = {"error": "invalid_request", "state": "unchanged", "retry": "change_input",
                "detail": [{"type": "less_than_equal", "loc": ["body", "timeout"],
                            "msg": "Input should be less than or equal to 3600", "input": 3700}]}


@pytest.mark.parametrize("module", list(RUNNERS))
def test_d2_every_runner_stops_at_a_422_on_its_own_timeout(monkeypatch: Any, tmp_path: Path,
                                                           capsys: Any, module: str) -> None:
    """EVAL2-1 through a runner: ARBITER_BUILD_TIMEOUT_S above the server's cap. The first
    answer stops the run (exit status 2 with the reason); no attempt is scored unsolved."""
    world = runner_world(monkeypatch, tmp_path, module, answer(422, _TIMEOUT_422), agent="done",
                         stale=False)
    arbiter = _arbiter(monkeypatch)
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    err = capsys.readouterr().err
    assert info.value.code == 2 and "body.timeout" in err, err
    assert len(world.calls) == 1, f"{module}: the arbiter was called {len(world.calls)} times"
    assert not any(not r.arbiter_solved and not r.arbiter_no_verdict for r in world.rows())
