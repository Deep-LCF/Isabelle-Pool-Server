"""The caller contract (owner, 2026-11-17: "all the tool call should clearly report to the caller
why it is not successful or why nothing is done"): every failure answer carries ``error`` (a
word), ``detail`` (why), ``state`` (what the call left) and ``retry`` (whether a retry helps).

Enforced by structure, not by a list: every error class states the four parts in its own body;
no source builds a failure answer by hand (``HTTPException`` or a ``JSONResponse`` with a 4xx/5xx
status outside ``api/v1/answers.py``); and every handler's answer has the four fields.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterator, List, Type

import pytest
from fastapi.testclient import TestClient

from server.app import errors
from server.app.api.v1.answers import exception_answer
from server.app.errors import Refused, Retry, SessionError, State
from server.app.heaps.heap_errors import HeapPoolError

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server" / "app"
ANSWERS = SERVER / "api" / "v1" / "answers.py"
PARTS = ("error_word", "state", "retry")


def _subclasses(base: Type[Any]) -> Iterator[Type[Any]]:
    for sub in base.__subclasses__():
        yield sub
        yield from _subclasses(sub)


ERROR_CLASSES = sorted(
    {
        c
        for b in (SessionError, HeapPoolError)
        for c in [b, *_subclasses(b)]
        if c.__module__.startswith("server.")
    },
    key=lambda c: c.__name__,
)


@pytest.mark.parametrize("cls", ERROR_CLASSES, ids=lambda c: c.__name__)
def test_every_error_class_states_its_four_parts(cls: Type[Any]) -> None:
    own = vars(cls)
    missing = [p for p in PARTS if p not in own]
    if "status" not in own and "status_code" not in own:
        missing.append("status")
    assert not missing, f"{cls.__name__} inherits {missing}: state them in its own body"
    assert isinstance(cls.state, State) and isinstance(cls.retry, Retry)
    if cls.retry is Retry.AFTER_SECONDS and "MemoryPressure" not in cls.__name__:
        assert getattr(cls, "retry_after_s", None), f"{cls.__name__}: after_seconds needs a time"


def _instance(cls: Type[Any]) -> Any:
    if cls is Refused:
        return Refused(400, "refused", "why", State.UNCHANGED, Retry.NEVER)
    if cls is errors.StrictRefused:
        return cls(["line 1: `eval`"], State.RESET)
    if cls is errors.ImportsNotCovered:
        return cls(["HOL-Library.X"], ["Main"])
    return cls("why")


@pytest.mark.parametrize("cls", ERROR_CLASSES, ids=lambda c: c.__name__)
def test_every_error_answers_with_the_four_fields(cls: Type[Any]) -> None:
    exc = _instance(cls)
    r = exception_answer(exc, "fallback")
    body = __import__("json").loads(r.body)
    assert {"error", "detail", "state", "retry"} <= set(body), body
    assert body["error"] == exc.error_word and body["detail"]
    State(body["state"]), Retry(body["retry"])  # valid words
    if body["retry"] == Retry.AFTER_SECONDS.value:
        assert body["retry_after_s"] and r.headers["Retry-After"] == str(body["retry_after_s"])


def test_a_strict_refusal_says_the_state_it_left() -> None:
    for state, words in (
        (State.UNCHANGED, "nothing ran"),
        (State.ROLLED_BACK, "rolled back"),
        (State.RESET, "was reset"),
    ):
        exc = errors.StrictRefused(["line 1: `eval`"], state)
        assert exc.state is state and words in str(exc) and "S3f" not in str(exc)


def _calls(path: Path) -> Iterator[ast.Call]:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            yield node


def _name(call: ast.Call) -> str:
    f = call.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def test_no_failure_answer_is_built_by_hand() -> None:
    bad: List[str] = []
    for path in sorted(SERVER.rglob("*.py")):
        if path == ANSWERS:
            continue
        for call in _calls(path):
            name, where = _name(call), f"{path.relative_to(ROOT)}:{call.lineno}"
            if name == "HTTPException":
                bad.append(f"{where}: HTTPException (raise a typed error or Refused instead)")
            if name == "JSONResponse":
                status = next((k.value for k in call.keywords if k.arg == "status_code"), None)
                if status is not None and not (
                    isinstance(status, ast.Constant)
                    and isinstance(status.value, int)
                    and status.value < 400
                ):
                    bad.append(
                        f"{where}: JSONResponse with a failure status (use failure_response)"
                    )
    assert not bad, "\n".join(bad)


@pytest.fixture
def client() -> Iterator[TestClient]:
    from server.app.main import app  # pylint: disable=import-outside-toplevel

    yield TestClient(
        app, raise_server_exceptions=False
    )  # no `with`: the lifespan (gateway) stays off


def test_starlette_and_validation_answers_have_the_four_fields(client: TestClient) -> None:
    for r in (
        client.get("/api/v1/no_such_route"),
        client.post("/api/v1/parse_theory_header", json={"no": "text"}),
    ):
        body = r.json()
        assert r.status_code in (404, 422) and {"error", "detail", "state", "retry"} <= set(body), (
            body
        )
        assert body["state"] == "unchanged"
