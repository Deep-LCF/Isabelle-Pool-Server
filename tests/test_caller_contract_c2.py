"""The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
(G27), a load's rejected header says the document was reset (G13), a timeout must be positive
(G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
has its state and retry (outcomes.py)."""

from __future__ import annotations

import threading
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from server.app.api.v1 import outcomes as oc
from server.app.api.v1.schemas.execution_models import ChunkVerifyRequest, CommandRequest
from server.app.errors import (GatewayUnavailable, PoolExhausted, Retry, SessionError, SessionGone,
                               SessionNotFound, SessionStartError, State)
from server.app.gateway.backend_waits import java_error_line
from server.app.smallstep.import_coverage import HEADER_FAILED_PREFIX, as_header_failed
from server.app.fill.fill_sorries import FillJobs
from server.app.sessions.session_manager_helpers import SessionManagerHelpersMixin


def _mgr() -> Any:
    m = SessionManagerHelpersMixin.__new__(SessionManagerHelpersMixin)
    m._lock, m._lru = threading.Lock(), {}  # pylint: disable=protected-access
    m.fill = FillJobs(m)  # the pool's fill job registry (no job)
    return m


def test_g22_an_ended_session_says_when_and_why() -> None:
    m, sid = _mgr(), uuid.uuid4()
    m._lru[sid] = object()  # pylint: disable=protected-access
    m.pop_ended_locked(sid, "it was idle for over 1800 s")
    gone = m.missing(sid)
    assert isinstance(gone, SessionGone) and gone.state is State.DISCARDED
    assert gone.retry is Retry.NEW_SESSION and "idle for over 1800 s" in str(gone)
    other = m.missing(uuid.uuid4())
    assert type(other) is SessionNotFound and other.retry is Retry.NEVER  # pylint: disable=unidiomatic-typecheck


def test_g22_the_record_is_bounded() -> None:
    m = _mgr()
    m.ENDED_KEEP = 3
    ids = [uuid.uuid4() for _ in range(5)]
    for sid in ids:
        m.note_ended(sid, "x")
    assert type(m.missing(ids[0])) is SessionNotFound and isinstance(m.missing(ids[-1]), SessionGone)  # pylint: disable=unidiomatic-typecheck


def test_g27_a_bad_session_id_is_a_404() -> None:
    m = _mgr()
    m._where = lambda name: name  # pylint: disable=protected-access
    with pytest.raises(SessionNotFound, match="is not a session id"):
        m._normalize_session_id("abc")  # pylint: disable=protected-access


def test_g23_g24_a_creation_failure_says_nothing_was_created() -> None:
    m = _mgr()
    for keep in (PoolExhausted("full"), GatewayUnavailable("down")):
        assert m.start_failed("w", keep) is keep  # 503 with Retry-After stays
    bad = m.start_failed("w", RuntimeError("initial theory Foo did not load: Bad theory import"))
    assert isinstance(bad, SessionStartError) and bad.retry is Retry.CHANGE_INPUT
    assert "nothing was created" in str(bad) and bad.state is State.UNCHANGED
    assert m.start_failed("w", RuntimeError("socket closed")).retry is Retry.SAFE


def test_g25_a_java_error_keeps_isabelle_s_line() -> None:
    text = ("An error occurred while calling o12.step.\n: \n*** Timeout waiting for query (budget 20 ms)\n"
            "\tat isabelle.Exn$ERROR$.apply(exn.scala:27)")
    assert java_error_line(text) == "Timeout waiting for query (budget 20 ms)"
    assert java_error_line(RuntimeError("one line")) == "one line"


def test_g13_a_rejected_header_after_a_reset_says_the_document_is_empty() -> None:
    exc = SessionError(error=f"{HEADER_FAILED_PREFIX}: Failed to import theory: Mainn")
    out = as_header_failed(exc, reset=True)
    assert out.state is State.RESET and "empty now" in str(out)
    assert as_header_failed(exc).state is State.UNCHANGED


def test_g36_a_timeout_must_be_positive() -> None:
    for model, key in ((CommandRequest, "command"), (ChunkVerifyRequest, "chunk")):
        with pytest.raises(ValidationError):
            model(**{key: 'lemma "True" by simp', "timeout": -1})


def _r(**kw: Any) -> Any:
    return SimpleNamespace(**{"in_node": False, "inserted": False, "timed_out": False, **kw})


V = SimpleNamespace(rolled_back=False, error=None, error_kind=None)


@pytest.mark.parametrize("result, override, want", [
    (_r(), "prover_died", ("discarded", "new_session")),
    (_r(in_node=True, inserted=True), None, ("kept", "change_input")),
    (_r(inserted=True, timed_out=True), None, ("rolled_back", "larger_timeout")),
    (_r(inserted=True), None, ("rolled_back", "change_input")),
    (_r(), None, ("unchanged", "change_input")),
])
def test_every_failed_step_has_a_state_and_a_retry(result: Any, override: Any, want: Any) -> None:
    assert oc.step_outcome(False, result, override, V) == want
    assert oc.step_outcome(True, result, None, V) == (None, None)


def test_a_chunk_and_a_document_outcome() -> None:
    assert oc.chunk_outcome(False, {"commands": [], "error": "not begun"}, None) == ("unchanged", "change_input")
    assert oc.chunk_outcome(False, {"commands": [{}], "timed_out": True}, None) == ("rolled_back", "larger_timeout")
    strict = SimpleNamespace(error="refused")
    assert oc.document_outcome(False, strict, None, {}, False) == ("reset", "change_input")
    assert oc.document_outcome(False, V, None, {"timed_out": True}, True) == ("kept", "larger_timeout")
    assert oc.document_outcome(False, V, None, {"timed_out": True}, False) == ("reset", "larger_timeout")
    text = oc.chunk_failure_text({"commands": [{"line": 3, "status": "failed"}]}, "Failed to apply")
    assert text.startswith("line 3: Failed to apply") and "rolled back" in text
