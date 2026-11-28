"""enter_theory refuses imports the session's theories do not cover (owner
decision D7, training-metrics plan v1.5; review afd3de9 S1): IPS fixes a
session's context at acquisition, so such a request used to be accepted and the
theory checked without its imports. The coverage answer comes from the backend
(Isabelle's import graph, Repl_Session.uncovered_imports); here it is stubbed.
"""

from __future__ import annotations

import functools

import concurrent.futures

import pytest
from tests.prover_fakes import prover_of

pytest.importorskip("fastapi", reason="fastapi not installed (container-only test)")

from fastapi.testclient import TestClient  # noqa: E402

from server.app.api.v1.routes import execution  # noqa: E402
from server.app.api.v1.deps import get_session_manager  # noqa: E402
from server.app.errors import HeaderFailed, SessionError, SessionNotFound  # noqa: E402
from server.app.main import app  # noqa: E402
from server.app.memory.prover_records import ProverEndState  # noqa: E402
from server.app.smallstep.import_coverage import (  # noqa: E402
    as_header_failed,
    uncovered_imports,
)

SID = "11111111-1111-1111-1111-111111111111"
LEASE = {"X-Lease-Id": "lease-1"}


class _Raw:
    def __init__(self, answer: str):
        self.answer = answer
        self.calls = []

    def uncovered_imports(self, theories: str, requested: str) -> str:
        self.calls.append((theories, requested))
        return self.answer


class _Backend:
    def __init__(self, answer: str):
        self.raw = _Raw(answer)

    def submit(self, fn):
        fut: concurrent.futures.Future = concurrent.futures.Future()
        fut.set_result(fn())
        return fut


class _Session:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
    session_id = SID
    field = "HOL"

    def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
        pass

    def _release_request(self) -> None:
        pass

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass

    def __init__(self, theories, answer, fail=None):
        self.theories = theories
        self.backend = _Backend(answer)
        self.entered = []
        self.fail = fail
        self.prover_end_state = ProverEndState()  # the prover's end state, as a session keeps it

    def enter_thy(self, name, timeout=None, imports=None):
        if self.fail is not None:
            raise self.fail
        self.entered.append((name, imports))


class _Manager:
    def __init__(self, session):
        self.session = session

    def get_session(self, session_id, lease_id=None, require_lease=True):
        return self.session


def test_uncovered_imports_passes_lines_and_splits_the_answer():
    s = _Session(["Main", "HOL-Library.FSet"], "HOL.Real\nHOL-Analysis.Derivative\n")
    assert uncovered_imports(s, ["HOL.Real", "HOL-Analysis.Derivative", "Main"]) == [
        "HOL.Real",
        "HOL-Analysis.Derivative",
    ]
    assert s.backend.raw.calls == [
        ("Main\nHOL-Library.FSet", "HOL.Real\nHOL-Analysis.Derivative\nMain")
    ]
    assert uncovered_imports(_Session(["Main"], ""), ["Main"]) == []
    # no listed theories: the backend still judges (it walks the wrapper theory)
    assert uncovered_imports(_Session([], "X"), ["X"]) == ["X"]
    s = _Session(["Main"], "X")
    assert uncovered_imports(s, ["", "  "]) == [] and s.backend.raw.calls == []


def test_an_unjudged_answer_is_logged_and_lets_the_request_through(caplog):
    """Review 5a4ff3a S1: the fail-open case is visible in the server log."""
    s = _Session(["Main"], "?unjudged: ancestry stops at Draft.Foo")
    with caplog.at_level("WARNING"):
        assert uncovered_imports(s, ["HOL.Real"]) == []
    assert "not judged" in caplog.text and "ancestry stops at Draft.Foo" in caplog.text


HEADER = "theory header failed: Failed to import theory: Nope\nCannot load theory file"


def test_a_rejected_header_is_header_failed_and_nothing_else_is():
    """Review 83baa0a S1: the client's bad import is a 422, not a 500."""
    out = as_header_failed(SessionError(error=HEADER, execution_time=0.0))
    assert isinstance(out, HeaderFailed) and str(out).startswith(HEADER)
    assert "not begun" in str(out) and out.state.value == "unchanged"  # nothing was inserted (G10)
    for keep in (
        SessionError(error="TimeoutError: Backend call timed out after 30.0s"),
        SessionNotFound("theory header failed: session gone"),
    ):
        assert as_header_failed(keep) is keep
    flagged = SessionError(error="theory header failed: timed out (still running at line 1)")
    flagged.timed_out = True  # the header step's own flag decides, never its text
    timed = as_header_failed(flagged)
    assert timed.status == 504 and timed.state.value == "rolled_back"  # its own budget: rolled back
    assert timed.retry.value == "larger_timeout"
    worded = as_header_failed(SessionError(error="theory header failed: its ML timed out"))
    assert isinstance(worded, HeaderFailed), worded  # a text that only says "timed out": 422


@pytest.fixture()
def route(monkeypatch):
    def run_hooks(fn, session, manager, call=None):
        return fn(), None

    monkeypatch.setattr(execution, "run_with_memory_hooks", run_hooks)

    def make(session):
        app.dependency_overrides[get_session_manager] = lambda: _Manager(session)
        return TestClient(app, raise_server_exceptions=False)

    yield make
    app.dependency_overrides.pop(get_session_manager, None)


def test_enter_theory_refuses_uncovered_imports_with_409(route):
    s = _Session(["Main"], "HOL.Real")
    r = route(s).post(
        f"/api/v1/sessions/{SID}/enter_theory/T",
        json={"imports": ["HOL.Real"]},
        headers=LEASE,
    )
    assert r.status_code == 409
    body = r.json()
    assert body["error"] == "imports_not_covered" and body["uncovered"] == ["HOL.Real"]
    assert body["session_theories"] == ["Main"] and s.entered == []  # never entered


def test_enter_theory_with_covered_imports_proceeds(route):
    s = _Session(["Complex_Main"], "")
    r = route(s).post(
        f"/api/v1/sessions/{SID}/enter_theory/T",
        json={"imports": ["Main"]},
        headers=LEASE,
    )
    assert r.status_code == 200 and s.entered == [("T", ["Main"])]


def test_enter_theory_without_imports_is_not_checked(route):
    s = _Session(["Main"], "SHOULD-NOT-BE-ASKED")
    r = route(s).post(f"/api/v1/sessions/{SID}/enter_theory/T", headers=LEASE)
    assert r.status_code == 200 and s.backend.raw.calls == []


def test_enter_theory_answers_422_for_a_header_isabelle_rejects(route):
    s = _Session(["Main"], "", fail=SessionError(error=HEADER, execution_time=0.0))
    r = route(s).post(
        f"/api/v1/sessions/{SID}/enter_theory/T",
        json={"imports": ["Nope"]},
        headers=LEASE,
    )
    assert r.status_code == 422
    body = r.json()
    assert (
        body["error"] == "header_failed"
        and "Cannot load theory file" in body["message"]
    )
    flagged = SessionError(error="theory header failed: timed out")
    flagged.timed_out = True  # the header step's own budget expired
    timed = _Session(["Main"], "", fail=flagged)
    r = route(timed).post(
        f"/api/v1/sessions/{SID}/enter_theory/T",
        json={"imports": ["Main"]},
        headers=LEASE,
    )
    assert r.status_code == 504  # a timeout is not the client's input: rolled back, larger timeout
    assert r.json()["retry"] == "larger_timeout" and r.json()["state"] == "rolled_back"
