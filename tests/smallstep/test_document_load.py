"""A whole-document load (``Session.load_document``, ``PUT …/document``): what its report and answer
say about the load it ran."""

from __future__ import annotations

import concurrent.futures
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.execution_models import CommandStatus, DocumentLoadRequest
from server.app.api.v1.schemas.positional_models import (
    CommandAtLineResponse,
    CommandRange,
    DefinitionResponse,
    DefinitionTarget,
    GoalsResponse,
    HoverResponse,
    LocatedCommand,
    Position,
)
from server.app.api.v1.serializers import parse_command_range as _parse_command_range
from server.app.errors import (
    GatewayUnavailable,
    PoolExhausted,
    Retry,
    SessionBusyError,
    SessionError,
    SessionGone,
    SessionNotFound,
    SessionPoisoned,
    SessionStartError,
    State,
)
from server.app.main import app
from server.app.smallstep.import_coverage import HEADER_FAILED_PREFIX, as_header_failed
from server.app.smallstep.session import _Isabelle_Session

from tests.fakes.header import gateway_json
from tests.memory.test_memory_api import (  # noqa: E402,F401  pylint: disable=unused-import,wrong-import-position
    LEASE,
    SID,
    _Manager,
    _session,
    api,
)


# SRV-31 (round 3, U12 (a)-(c); IR-13a-c). No Isabelle: fakes only.
#
# (a) A phase read that times out is abandoned and counted; while every worker holds one (a
#     hung JVM) the death check answers "unknown" at once instead of queueing behind them.
# (b) The document route and the fill POST read their report inside the operation, not after
#     the lock is released (another request could have replaced it meanwhile).
# (c) Every read getter waits on the backend with a bound: its JVM budget plus the grace.


def test_the_document_route_reports_what_its_own_load_produced(api, monkeypatch) -> None:  # noqa: F811
    sess = _session()
    mine = {"report": {"success": True, "timed_out": False, "commands": [{"i": 0, "kind": "mine"}]}}

    def load_document(*a: Any, **k: Any) -> Any:
        sess.last_chunk_report = mine
        return sess.canned_step

    release = sess._release_request  # pylint: disable=protected-access

    def release_and_overwrite() -> None:  # another operation writes right after the lock frees
        release()
        sess.last_chunk_report = {"report": {"commands": [{"i": 0, "kind": "theirs"}]}}

    sess.load_document = load_document  # type: ignore[method-assign]
    sess._release_request = release_and_overwrite  # type: ignore[method-assign]  # pylint: disable=protected-access
    monkeypatch.setattr(app.state, "session_manager", _Manager(sess), raising=False)
    r = api(_Manager(sess)).put(
        f"/api/v1/sessions/{SID}/document",
        json={"text": "theory T imports Main begin\n", "report": True},
        headers=LEASE,
    )
    assert r.status_code == 200, r.text
    assert r.json()["report"]["commands"][0]["kind"] == "mine"


# Tests for the read-only-mode server preparation
# (LSP read-only mode research, internal working notes; plan: server prep for dual MCP support).
#
# Covers the pieces testable without a running Isabelle backend:
# - DocumentLoadRequest schema validation (empty text, imports without thy_name)
# - Session.load_document: backend reset, theory-name derivation, bookkeeping reset
# - Session.verify_chunk retains last_chunk_report; load_document clears it
# - Per-command `range` in chunk reports: backend-JSON pass-through and the
#   router's defensive CommandStatus mapping (present / absent / malformed)
# - goals_at_line / command_at_line read-only line queries: Session-level parsing
#   and pass-through of the backend JSON, response-model defaults

_CLEAN = SimpleNamespace(
    messages_json=lambda: "[]", statuses_json=lambda: '["ok"]', total_output=lambda: ""
)


class _EmptySource:
    """The node right after a load's reset: no text."""

    def total_output(self):
        return ""


class _FakeRaw:
    """Minimal stand-in for the Py4J ReplBackend proxy."""

    def __init__(self):
        self.reset_calls = 0
        self.entered = []
        self.steps = []
        self.probe_states = []

    def reset(self):
        self.reset_calls += 1
        return None

    def get_source(self):  # read before enter_theory inserts its header (audit F14)
        return _EmptySource()

    def enter_thy(self, name):
        self.entered.append(name)
        return None

    def read_theory_header(self, text):  # the gateway's header read (tests/fakes/header.py)
        return gateway_json(text)

    def seal_document_load(self):  # a load's text is the base a rollback stops at (G5)
        self.sealed = getattr(self, "sealed", 0) + 1
        return None

    def step(self, text, budget_ms=None, rollback_failed=False):
        self.steps.append(text)
        return _CLEAN  # a step with no message and every command ok (None is no success)

    def verify_chunk(self, chunk, budget_ms, probe_budget_ms):
        return (
            '{"timed_out": false, "success": true, "proof_open": false, '
            '"pending_qed": false, "used_sorry": false, "elapsed_ms": 1, '
            '"commands": [{"i": 0, "line": 1, "kind": "theorem", "status": "ok", '
            '"range": {"start": {"line": 1, "col": 1}, "end": {"line": 1, "col": 20}}, '
            '"messages": []}]}'
        )

    def step_chunk_report(self, text, budget_ms, probe_state, probe_budget_ms):
        self.probe_states.append(probe_state)
        return (
            '{"timed_out": false, "success": false, "proof_open": false, '
            '"pending_qed": false, "used_sorry": false, "elapsed_ms": 1, '
            '"commands": ['
            '{"i": 0, "line": 1, "kind": "theory", "status": "ok", "messages": []}, '
            '{"i": 1, "line": 2, "kind": "lemma", "status": "failed", "messages": '
            '[{"sev": "error", "text": "Failed to finish proof"}]}'
            "]}"
        )

    def goals_at_line(self, line):
        return (
            '{"found": true, "command": {"kind": "apply", "source": "apply simp", '
            '"range": {"start": {"line": 3, "col": 1}, "end": {"line": 3, "col": 11}}}, '
            '"goals_before": ["A \u2227 B"], "goals_after": ["B \u2227 A"]}'
        )

    def hover_at(self, line, col):
        return (
            '{"found": true, '
            '"range": {"start": {"line": 2, "col": 15}, "end": {"line": 2, "col": 17}}, '
            '"contents": ["constant \\"List.list.hd\\"", ":: nat list \u21d2 nat"]}'
        )

    def definition_at(self, line, col):
        return (
            '{"found": true, "targets": ['
            '{"kind": "file", "file": "/opt/isabelle/src/HOL/List.thy", "line": 13, '
            '"col": 1, "end_line": 13, "end_col": 3}, '
            '{"kind": "node", "node": "Draft.HoverU", "start_line": 2, "end_line": 2}]}'
        )

    def sledgehammer_at(self, line, subgoal, timeout_s):
        return (
            '{"found": true, "results": ["simp found a proof...", '
            '"simp: Try this: by simp (1 ms)"]}'
        )


class _FakeBackend:
    """Executes submitted jobs inline, like a healthy ThreadedBackend."""

    def __init__(self):
        self.raw = _FakeRaw()

    def submit(self, fn):
        fut: concurrent.futures.Future = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # pragma: no cover - defensive
            fut.set_exception(e)
        return fut


def _make_session() -> _Isabelle_Session:
    return _Isabelle_Session(
        session_id=uuid.uuid4(),
        session_theories=[],
        session_field="HOL",
        backend=_FakeBackend(),
    )


# ------------------------------------------------------- schema validation


def test_document_load_rejects_empty_text():
    with pytest.raises(ValidationError):
        DocumentLoadRequest(text="")


def test_document_load_requires_thy_name_with_imports():
    with pytest.raises(ValidationError):
        DocumentLoadRequest(text="lemma True by simp", imports=["Main"])
    # ... and accepts it when thy_name is given
    req = DocumentLoadRequest(text="lemma True by simp", imports=["Main"], thy_name="Scratch")
    assert req.thy_name == "Scratch"


def test_document_load_full_file_mode_ok():
    req = DocumentLoadRequest(text="theory Foo imports Main begin\nend")
    assert req.thy_name is None and req.imports is None


# ------------------------------------------------------- load_document


def test_load_document_resets_backend_and_derives_theory_name():
    session = _make_session()
    result = session.load_document("theory Foo imports Main begin\nlemma True by simp\nend")
    assert session.backend.raw.reset_calls == 0  # a pristine backend is not reset
    assert session.backend.raw.entered == ["Foo"]
    assert session.entered_thy == "Foo"
    assert result.success
    assert session.command_history[-1]["type"] == "document_load"


def test_load_document_clears_bookkeeping():
    session = _make_session()
    session.command_history.append({"type": "small_step"})
    session.checkpoints[1] = 0.0
    session.verified_theories.append("Old")
    session.last_chunk_report = {"report": {}}
    session.load_document("theory Foo imports Main begin\nend", timeout=5.0)
    assert session.checkpoints == {}
    assert session.verified_theories == []
    assert session.last_chunk_report is None
    # history contains only the document_load marker
    assert [h["type"] for h in session.command_history] == ["document_load"]


def test_load_document_without_header_or_name_errors():
    session = _make_session()
    with pytest.raises(SessionError):
        session.load_document("lemma True by simp")


def test_load_document_with_imports_builds_header_server_side():
    session = _make_session()
    result = session.load_document("lemma True by simp", thy_name="Scratch", imports=["Main"])
    assert result.success
    assert session.entered_thy == "Scratch"
    # header stepped first, then the body
    assert session.backend.raw.steps[0].startswith("theory Scratch imports Main begin")
    assert session.backend.raw.steps[1] == "lemma True by simp"


# ------------------------------------------------------- last_chunk_report


def test_verify_chunk_retains_last_report():
    session = _make_session()
    session.entered_thy = "Foo"
    out = session.verify_chunk("lemma True by simp", timeout=5.0)
    assert session.last_chunk_report is not None
    assert session.last_chunk_report["report"]["success"] is True
    assert session.last_chunk_report["execution_time"] == out["execution_time"]
    assert session.last_chunk_report["timestamp"] > 0


def test_load_document_clears_last_report():
    session = _make_session()
    session.verify_chunk("lemma True by simp", timeout=5.0)
    assert session.last_chunk_report is not None
    session.load_document("theory Foo imports Main begin\nend")
    assert session.last_chunk_report is None


# ------------------------------------------------------- load_document report=True


def test_load_document_report_stores_last_chunk_report():
    session = _make_session()
    result = session.load_document(
        "theory Foo imports Main begin\nlemma False by auto", report=True
    )
    assert not result.success
    assert result.error == "line 2: Failed to finish proof"
    assert session.last_chunk_report is not None
    assert session.last_chunk_report["report"]["success"] is False
    cmds = session.last_chunk_report["report"]["commands"]
    assert [c["status"] for c in cmds] == ["ok", "failed"]


def test_load_document_report_skips_state_probe_after_theory_end():
    session = _make_session()
    session.load_document("theory Foo imports Main begin\nend", report=True)
    # probe_state=False: probing past a trailing `end` would hang the ML channel
    assert session.backend.raw.probe_states == [False]


def test_load_document_report_probes_state_without_theory_end():
    session = _make_session()
    session.load_document("theory Foo imports Main begin\nlemma True by simp", report=True)
    assert session.backend.raw.probe_states == [True]


def test_load_document_without_report_leaves_last_report_none():
    session = _make_session()
    session.load_document("theory Foo imports Main begin\nlemma True by simp")
    assert session.last_chunk_report is None
    assert session.backend.raw.probe_states == []


# ------------------------------------------------------- per-command range


def test_verify_chunk_report_preserves_command_range():
    # The backend JSON's per-command `range` passes through json.loads untouched.
    session = _make_session()
    session.verify_chunk("lemma True by simp", timeout=5.0)
    cmd = session.last_chunk_report["report"]["commands"][0]
    assert cmd["range"] == {
        "start": {"line": 1, "col": 1},
        "end": {"line": 1, "col": 20},
    }


def test_command_range_mapped_when_present():
    rng = _parse_command_range({"start": {"line": 3, "col": 1}, "end": {"line": 3, "col": 22}})
    assert rng == CommandRange(start=Position(line=3, col=1), end=Position(line=3, col=22))
    cmd = CommandStatus(index=1, line=3, kind="lemma", status="failed", range=rng)
    assert cmd.range.start.line == 3
    assert cmd.range.end.col == 22


def test_command_range_absent_or_malformed_tolerated():
    assert _parse_command_range(None) is None
    assert _parse_command_range("bogus") is None
    assert _parse_command_range({"start": {"line": 1, "col": 1}}) is None
    assert (
        _parse_command_range({"start": {"line": "x", "col": 1}, "end": {"line": 1, "col": 2}})
        is None
    )
    # CommandStatus itself defaults to range=None when the backend omits it.
    cmd = CommandStatus(index=0, line=1, kind="theory", status="ok")
    assert cmd.range is None


# The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
# failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
# (G27), a load's rejected header says the document was reset (G13), a timeout must be positive
# (G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
# has its state and retry (outcomes.py).


def test_g13_a_rejected_header_after_a_reset_says_the_document_is_empty() -> None:
    exc = SessionError(error=f"{HEADER_FAILED_PREFIX}: Failed to import theory: Mainn")
    out = as_header_failed(exc, reset=True)
    assert out.state is State.RESET and "empty now" in str(out)
    assert as_header_failed(exc).state is State.UNCHANGED


# The caller-reporting audit's round C3 (AUDIT.md): a fill job outlives its discarded session
# (G18); a lost session ends the job as an error, not as a cancellation, and says whose session
# it was (G19); every fill row has a reason (G30); a document load whose reset fails discards the
# session and says so (G21).


def test_g21_a_load_whose_reset_fails_discards_the_session() -> None:
    from tests.smallstep.test_document_sync import _DOC_V1, _make_session  # pylint: disable=import-outside-toplevel

    session = _make_session()
    session.backend_used = True  # a used backend: the load resets first

    def reset() -> None:
        raise RuntimeError("Session start failed for session='HOL'")

    session.backend.raw.reset = reset
    with pytest.raises(SessionPoisoned, match="the load's reset failed: Session start failed"):
        session.load_document(_DOC_V1, None, None, 30.0, False)
    assert getattr(session, "poisoned", False) is True


# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts: tests/live/test_full_operation_live.py.
# The evaluation side (F6, and G5's tests of F6 and F7) is in the evaluation repository.

# ----- F14: enter_theory with imports on a theory that already holds text -------------------------


def _entering(node: str) -> Any:
    import uuid  # pylint: disable=import-outside-toplevel
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.smallstep.session import _Isabelle_Session  # pylint: disable=import-outside-toplevel

    ok = SimpleNamespace(
        messages_json=lambda: "[]",
        statuses_json=lambda: '["ok"]',
        total_output=lambda: "",
        in_node=lambda: True,
        inserted=lambda: True,
        timed_out=lambda: False,
    )

    class _Raw:
        def __init__(self) -> None:
            self.node, self.steps = node, []

        def enter_thy(self, name: str) -> Any:
            return SimpleNamespace(
                messages_json=lambda: "[]", statuses_json=lambda: "[]", total_output=lambda: ""
            )

        def get_source(self) -> Any:
            return SimpleNamespace(total_output=lambda: self.node)

        def step(self, text: str, budget_ms: int, rollback_failed: bool) -> Any:
            self.steps.append((text, rollback_failed))
            self.node += text
            return ok

    class _Backend:
        def __init__(self) -> None:
            self.raw = _Raw()

        def submit(self, fn: Any) -> Any:
            import concurrent.futures  # pylint: disable=import-outside-toplevel

            fut: Any = concurrent.futures.Future()
            try:
                fut.set_result(fn())
            except Exception as e:  # pylint: disable=broad-exception-caught
                fut.set_exception(e)
            return fut

    return _Isabelle_Session(
        session_id=uuid.uuid4(),
        session_theories=["Main"],
        session_field="HOL",
        backend=_Backend(),
        dependency_key="k",
    )


def test_f14_a_fresh_theory_gets_its_header_rolled_back_on_failure_in_both_modes() -> None:
    s = _entering("")
    s.enter_thy("Foo", imports=["Main"])
    assert s.backend.raw.steps == [("theory Foo imports Main begin", True)]


def test_f14_the_same_header_again_is_a_no_op() -> None:
    s = _entering("theory Foo imports Main begin")
    s.enter_thy("Foo", imports=["Main"])
    assert s.backend.raw.steps == []


@pytest.mark.parametrize(
    "node",
    [
        "theory Foo imports Main begin\nlemma a: True by simp",
        'theory Foo imports "HOL-Library.Multiset" begin',
    ],
)
def test_f14_a_theory_that_holds_other_text_is_refused_before_anything_is_inserted(
    node: str,
) -> None:
    from server.app.errors import Refused  # pylint: disable=import-outside-toplevel

    s = _entering(node)
    with pytest.raises(Refused) as exc:
        s.enter_thy("Foo", imports=["Main"])
    err = exc.value
    assert err.status == 409 and err.error_word == "theory_already_begun", vars(err)
    assert err.state == State.UNCHANGED and err.retry == Retry.CHANGE_INPUT, vars(err)
    assert s.backend.raw.steps == [] and s.backend.raw.node == node


# The pre-merge round after the re-audit (REVIEW_FULL_OPERATION_ROUND2.md §2, G1–G6), host side:
# one section per item, each failing before its fix. Agent F's scenario tests and the missing
# tests of G5 are in tests/test_full_operation_fixes.py; the arbiter's tests (G1's other half, G2)
# are in the evaluation repository.


def test_g6_a_reset_load_s_output_does_not_say_the_document_is_unchanged(api, monkeypatch) -> None:  # noqa: F811
    """Re-audit z4 P1: a timed-out `report: false` load answered `state: reset`, but its `output`
    (the step's own text) still ended "rolled back, the document is unchanged"."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.core.config import Server  # pylint: disable=import-outside-toplevel
    from tests.memory.test_memory_api import LEASE, SID, _Manager, _session  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True)
    s = _session()
    step_output = (
        "proof (prove)\ngoal (1 subgoal):\n 1. True\ntheorem a: True\n*** Command timed out "
        "after 5000 ms (still running) — rolled back, the document is unchanged; retry with a "
        "larger timeout"
    )
    s.load_document = lambda *a, **k: SimpleNamespace(  # type: ignore[method-assign]
        success=False,
        output=step_output,
        error="Command timed out after 5000 ms",
        timed_out=True,
        inserted=True,
        in_node=False,
        execution_time=5.0,
    )
    s.last_chunk_report = None
    body = (
        api(_Manager(s))
        .put(
            f"/api/v1/sessions/{SID}/document",
            headers=LEASE,
            json={
                "text": 'theory T imports Main begin\nlemma a: "True" by (sleep 9)',
                "timeout": 5,
                "report": False,
            },
        )
        .json()
    )
    assert (body["state"], body["retry"]) == ("reset", "larger_timeout"), body
    assert "unchanged" not in body["output"] and "empty" in body["output"], body["output"]
    assert body["output"].startswith("proof (prove)"), body["output"]  # the rest is kept
