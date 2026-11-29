"""SRV-33 (round 3, U16; owner 2026-11-16, O9, O10, O13): the small-step door and oracle walk
(server/app/strict/strict_steps.py) against a fake backend. No Isabelle."""

from __future__ import annotations

from typing import Any, Callable, List, Optional

import pytest

from server.app.api.v1.schemas.execution_models import CommandResponse
from server.app.core.config import Server
from server.app.errors import BackendRunningTimeout, SessionPoisoned, StrictRefused
from server.app.strict import strict_steps as ss

from tests.smallstep.test_step_results import NOT_RUN


class _Raw:
    def __init__(self, before: str, after: str | Exception) -> None:
        self.before, self.after = before, after
        self.calls: List[tuple] = []

    def strict_before(self, text: str, strict: bool, token: str, budget_ms: int) -> str:
        self.calls.append(("before", text, strict, token))
        return self.before

    def strict_after(self, strict: bool, door: str, token: str, budget_ms: int) -> str:
        self.calls.append(("after", strict, door, token))
        if isinstance(self.after, Exception):
            raise self.after
        return self.after

    def reset(self) -> None:
        self.calls.append(("reset",))


class _Sess:
    def __init__(self, raw: _Raw) -> None:
        self.backend = type("B", (), {"raw": raw})()
        self.rolled_back = 0
        self.reset_bookkeeping = 0

    def _call_backend(self, fn: Callable[[], Any], timeout: Optional[float] = None) -> Any:
        return fn()

    def rollback(self) -> None:
        self.rolled_back += 1
        if getattr(self, "rollback_fails", False):
            raise RuntimeError("rollback failed")

    def _reset_bookkeeping(self) -> None:
        self.reset_bookkeeping += 1


HOST = "fact\tT.old"


@pytest.fixture(params=[False, True], ids=["permissive", "strict"])
def mode(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", not request.param)
    return bool(request.param)


def _run(raw: _Raw) -> Any:
    sess = _Sess(raw)
    ran: List[str] = []
    out, v = ss.guarded(sess, "TEXT", lambda: ran.append("ran") or "out", kept=lambda _o: True)
    return sess, ran, out, v


def test_a_door_finding_refuses_in_strict_mode_before_anything_runs(mode: bool) -> None:
    raw = _Raw("finding\tline 1: `eval`\n" + HOST if mode else HOST, "")  # before: the early door
    sess = _Sess(raw)
    ran: List[str] = []
    if mode:
        with pytest.raises(StrictRefused) as exc:
            ss.guarded(sess, "TEXT", lambda: ran.append("ran"), kept=lambda _o: True)
        assert exc.value.findings == ["line 1: `eval`"] and ran == []
    else:
        ss.guarded(sess, "TEXT", lambda: ran.append("ran"), kept=lambda _o: True)
        assert ran == ["ran"]
    assert raw.calls[0][:3] == ("before", "TEXT", mode)


def test_a_sorry_fact_is_flagged_in_both_modes_and_never_fails(mode: bool) -> None:
    sess, _ran, _out, v = _run(_Raw(HOST, "oracle\tT.g\tPure.skip_proof"))
    assert v.used_sorry is True and v.oracles == [{"fact": "g", "oracles": ["skip_proof"]}]
    assert v.error is None and sess.rolled_back == 0
    calls = sess.backend.raw.calls  # IR-37: the names stay in the prover, under one token
    assert calls[0][3] and calls[1][3] == calls[0][3]


def test_another_oracle_fails_and_rolls_back_in_strict_mode_only(mode: bool) -> None:
    sess, _ran, _out, v = _run(_Raw(HOST, "oracle\tT.s\tHOL.smt_oracle, Pure.skip_proof"))
    assert v.oracles == [{"fact": "s", "oracles": ["skip_proof", "smt_oracle"]}]
    if mode:
        assert v.error_kind == "oracle" and "smt_oracle" in (v.error or "")
        assert sess.rolled_back == 1
    else:
        assert v.error is None and sess.rolled_back == 0


def test_a_failed_walk_is_never_clean(mode: bool) -> None:
    sess, _ran, _out, v = _run(_Raw(HOST, RuntimeError("Timeout waiting")))
    assert v.used_sorry is True and v.oracles is None
    assert (v.error_kind == "probe_failed" and sess.rolled_back == 1) if mode else v.error is None


def test_the_door_after_reads_the_kept_steps_own_commands_and_rolls_back(mode: bool) -> None:
    raw = _Raw("", "finding\tline 3: an unnamed `lemma`" if mode else "")
    sess = _Sess(raw)
    if mode:
        with pytest.raises(StrictRefused):
            ss.guarded(sess, "TEXT", lambda: "out", kept=lambda _o: True)
        assert sess.rolled_back == 1
    else:
        ss.guarded(sess, "TEXT", lambda: "out", kept=lambda _o: True)
    assert raw.calls[1][2] == "step"  # PIDE's text of the step, read by the backend (IR-19)


def test_a_step_that_was_not_kept_has_no_door_after_and_no_rollback(mode: bool) -> None:
    raw = _Raw(HOST, "")
    sess = _Sess(raw)
    ss.guarded(sess, "TEXT", lambda: "out", kept=lambda _o: False, ok=lambda _o: False)
    assert raw.calls[1][2] == "" and sess.rolled_back == 0  # IR-38: never the previous step


def test_ir38_a_failed_rollback_poisons_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    from server.app.errors import SessionPoisoned

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    sess = _Sess(_Raw(HOST, "oracle\tT.s\tHOL.smt_oracle"))
    sess.rollback_fails = True  # type: ignore[attr-defined]
    with pytest.raises(SessionPoisoned, match="rollback after"):
        ss.guarded(sess, "TEXT", lambda: "out", kept=lambda _o: True)
    assert sess.poisoned is True  # type: ignore[attr-defined]


def test_o13_an_unnamed_result_reads_the_theorys_sorry_state_in_permissive_mode(mode: bool) -> None:
    raw = _Raw("fact\tT.h", "unnamed\t1\nsorry\t0\ntheory_sorry\t1")
    _sess, _ran, _out, v = _run(raw)
    assert v.used_sorry is (not mode)  # the strict query never asks; a strict judge ignores it


def test_a_sorry_command_in_the_text_is_flagged(mode: bool) -> None:
    _sess, _ran, _out, v = _run(_Raw("", "unnamed\t0\nsorry\t1"))
    assert v.used_sorry is True and v.oracles == []


def test_a_document_door_finding_resets_and_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    raw = _Raw("", "finding\tline 2: `quick_and_dirty`")
    sess = _Sess(raw)
    with pytest.raises(StrictRefused):
        ss.check_document(sess)
    assert ("reset",) in raw.calls and sess.reset_bookkeeping == 1
    assert raw.calls[0][2] == "document" and raw.calls[0][3] == ""  # whole node, every fact


def test_a_document_oracle_fails_the_load_and_the_fill_input_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    v = ss.check_document(_Sess(_Raw("", "oracle\tT.s\tHOL.smt_oracle")))
    assert v.error_kind == "oracle"
    with pytest.raises(StrictRefused):
        ss.check_document(_Sess(_Raw("", "oracle\tT.s\tHOL.smt_oracle")), refuse_oracles=True)


def test_the_step_response_carries_the_flag() -> None:
    body = CommandResponse(
        success=True,
        subgoals=[],
        execution_time=0.0,
        used_sorry=True,
        oracles=[{"fact": "g", "oracles": ["skip_proof"]}],
    ).model_dump()
    assert body["used_sorry"] is True and body["oracles"][0]["fact"] == "g"
    assert CommandResponse(success=True, subgoals=[], execution_time=0.0).used_sorry is False


# --- round 3 review, fix round V3 (IR-21, IR-22): a failed proof is a row, not a failed walk


def _run_ok(raw: _Raw, step_ok: bool) -> Any:
    sess = _Sess(raw)
    out, v = ss.guarded(sess, "TEXT", lambda: "out", kept=lambda _o: True, ok=lambda _o: step_ok)
    return sess, v


def test_ir22_an_honest_failing_step_sets_no_flag_and_no_error(mode: bool) -> None:
    sess, v = _run_ok(_Raw(HOST, "failed\tT.f1\tFailed to apply initial proof method"), False)
    assert v.used_sorry is False and v.error is None and v.error_kind is None
    assert v.oracles == [] and v.failed == [
        {"fact": "f1", "error": "Failed to apply initial proof method"}
    ]
    assert sess.rolled_back == 0  # the walk vouched; O15's rollback of a failed step is V4's


def test_ir22_a_new_fact_on_an_earlier_failed_proof_is_not_genuinely_proved(mode: bool) -> None:
    sess, v = _run_ok(_Raw(HOST, "failed\tT.g\tFailed to apply initial proof method"), True)
    if mode:
        assert v.error is not None and "rests on a proof that failed" in v.error
        assert v.error_kind is None and sess.rolled_back == 1
    else:
        assert v.used_sorry is True and v.error is None and sess.rolled_back == 0


def test_ir21_the_door_survives_a_failed_proof_in_a_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    raw = _Raw("", "finding\tline 2: `eval`\nfailed\tT.f1\tFailed to apply initial proof method")
    sess = _Sess(raw)
    with pytest.raises(StrictRefused) as exc:
        ss.check_document(sess, ok=False)
    assert exc.value.findings == ["line 2: `eval`"] and ("reset",) in raw.calls


def test_ir21_a_failing_document_keeps_isabelles_error(mode: bool) -> None:
    v = ss.check_document(_Sess(_Raw("", "failed\tT.f1\tFailed")), ok=False)
    assert v.error is None and v.used_sorry is False and v.failed[0]["fact"] == "f1"


# --- fix round V5 (IR-21; owner Q1 2026-11-16 "Reset on all three"): a strict document keeps
# Isabelle's errors, and is reset on anything the guard refuses or cannot vouch for


def _resets(raw: _Raw) -> int:
    return sum(1 for c in raw.calls if c == ("reset",))


def test_v5_a_strict_document_resting_on_an_oracle_is_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    raw = _Raw("", "oracle\tT.s\tHOL.smt_oracle")
    v = ss.check_document(_Sess(raw))
    assert (
        v.error_kind == "oracle" and "document was reset" in (v.error or "") and _resets(raw) == 1
    )


def test_v5_a_check_that_could_not_run_resets_a_strict_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    raw = _Raw("", RuntimeError("Timeout waiting"))
    v = ss.check_document(_Sess(raw))
    assert v.error_kind == "probe_failed" and "reset" in (v.error or "") and _resets(raw) == 1
    raw = _Raw("", RuntimeError("Timeout waiting"))
    with pytest.raises(StrictRefused, match="could not run"):  # the fill input honours it
        ss.check_document(_Sess(raw), refuse_oracles=True)
    assert _resets(raw) == 1


def test_v5_a_timed_out_load_is_not_kept_in_strict_mode(mode: bool) -> None:
    raw = _Raw("", "")
    sess = _Sess(raw)
    sess.background_since = 123.0  # type: ignore[attr-defined]  # a kept sync run (SRV-23)
    v = ss.check_document(sess, timed_out=True)
    assert v.used_sorry is True and v.oracles is None
    assert not [c for c in raw.calls if c[0] == "after"]  # nothing to check yet
    if mode:
        assert _resets(raw) == 1 and sess.background_since is None  # type: ignore[attr-defined]
        assert "timeout" in (v.error or "")
    else:
        assert _resets(raw) == 0 and v.error is None  # B-23's keep, permissive only


def test_v5_isabelles_errors_stay_in_a_strict_document(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    raw = _Raw("", "failed\tT.f1\tFailed to apply initial proof method")
    v = ss.check_document(_Sess(raw), ok=False)
    assert v.error is None and _resets(raw) == 0


# Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), against a fake backend:
#
# - IR-45: a failed permissive step stays in the document, so its flags come from PIDE's text
#   (the door "step"), not from nothing;
# - IR-46: a strict reset that raises poisons the session instead of leaving the refused text;
# - IR-48: a wait that expires while the backend runs leaves an unchecked text: the strict
#   mode discards the session; permissive keeps O8's 504;
# - IR-49: a failed pre-step query means the walk cannot tell old facts from new: a check that
#   could not run (strict: rolled back; permissive: `used_sorry`, `oracles: null`).

SORRY_STEP = "sorry\t1\nunnamed\t1"  # strict_after on the kept text: a sorry, an unnamed goal


def test_ir45_a_failed_permissive_step_reads_its_flags_from_pides_text(mode: bool) -> None:
    raw = _Raw(HOST, SORRY_STEP)
    out, v = ss.guarded(
        _Sess(raw),
        'lemma "P" sorry',
        lambda: "out",
        kept=lambda _o: False,
        ok=lambda _o: False,
        in_node=lambda _o: not mode,
    )  # the backend's word (IR-60)
    door = [c[2] for c in raw.calls if c[0] == "after"]
    assert door == (["" if mode else "step"])  # strict rolled the failed step back (O15 (a))
    if not mode:
        assert v.used_sorry is True


def test_ir45_a_chunk_never_reads_a_discarded_text(mode: bool) -> None:
    raw = _Raw(HOST, "")
    ss.guarded(_Sess(raw), "TEXT", lambda: "out", kept=lambda _o: False)
    assert [c[2] for c in raw.calls if c[0] == "after"] == [""]


def test_ir46_a_strict_reset_that_fails_poisons(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    raw = _Raw(HOST, RuntimeError("the walk failed"))
    sess = _Sess(raw)

    def reset() -> None:
        raise RuntimeError("reset failed\n\tat java.lang.Thread.run")

    raw.reset = reset  # type: ignore[method-assign]
    with pytest.raises(SessionPoisoned, match=r"the strict reset failed: reset failed\)$"):
        ss.check_document(sess)
    assert getattr(sess, "poisoned", False) is True


def test_ir48_a_running_timeout_discards_a_strict_session(mode: bool) -> None:
    sess = _Sess(_Raw(HOST, ""))

    def run() -> Any:
        raise BackendRunningTimeout("Backend call timed out after 1.0s while running")

    if mode:
        with pytest.raises(SessionPoisoned, match="could not be checked"):
            ss.guarded(sess, "TEXT", run, kept=lambda _o: True)
        assert getattr(sess, "poisoned", False) is True
    else:
        with pytest.raises(BackendRunningTimeout):  # O8: 504, the session stays
            ss.guarded(sess, "TEXT", run, kept=lambda _o: True)
        assert getattr(sess, "poisoned", False) is False


def test_ir49_a_failed_pre_step_query_is_a_check_that_could_not_run(mode: bool) -> None:
    raw = _Raw(HOST, "oracle\tT.old\tHOL.skip_proof")  # an old fact would read as new
    sess = _Sess(raw)

    def before_fails(*_a: Any) -> str:
        raise RuntimeError("Timeout waiting for the strict_before query")

    raw.strict_before = before_fails  # type: ignore[method-assign]
    _out, v = ss.guarded(sess, "TEXT", lambda: "out", kept=lambda _o: True)
    assert v.used_sorry is True and v.oracles is None
    if mode:
        assert sess.rolled_back == 1 and v.error_kind == "probe_failed" and v.rolled_back
        assert "query before the step failed" in (v.error or "")
    else:
        assert sess.rolled_back == 0 and v.error is None


# Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), through the real routes over
# stubbed backends:
#
# - IR-42: a document's post-report probe failure masked the strict verdict: the answer said
#   `success: true, error_kind: probe_failed` after check_document had reset the document
#   (reviewer R's `agR_u1`). The verdict now comes first.
# - IR-50: a step or chunk rolled back after its reads answered the discarded text's
#   `subgoals`, `proof_open` and `pending_qed`.
# - IR-51: "could not run" errors carried the Java stack trace.


def test_ir51_the_first_line_of_an_exception() -> None:
    assert ss._first_line(NOT_RUN) == "Timeout waiting for the strict_after query"  # pylint: disable=protected-access
    assert ss._first_line(RuntimeError()) == "RuntimeError"  # pylint: disable=protected-access
