"""Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), against a fake backend:

- IR-45: a failed permissive step stays in the document, so its flags come from PIDE's text
  (the door "step"), not from nothing;
- IR-46: a strict reset that raises poisons the session instead of leaving the refused text;
- IR-48: a wait that expires while the backend runs leaves an unchecked text: the strict
  mode discards the session; permissive keeps O8's 504;
- IR-49: a failed pre-step query means the walk cannot tell old facts from new: a check that
  could not run (strict: rolled back; permissive: `used_sorry`, `oracles: null`).
"""

from __future__ import annotations

from typing import Any

import pytest

from server.app.core.config import Server
from server.app.errors import BackendRunningTimeout, SessionPoisoned
from server.app.services import strict_steps as ss
from tests.test_srv33_strict_steps import HOST, _Raw, _Sess

SORRY_STEP = "sorry\t1\nunnamed\t1"  # strict_after on the kept text: a sorry, an unnamed goal


@pytest.fixture(params=[False, True], ids=["permissive", "strict"])
def mode(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", not request.param)
    return bool(request.param)


def test_ir45_a_failed_permissive_step_reads_its_flags_from_pides_text(mode: bool) -> None:
    raw = _Raw(HOST, SORRY_STEP)
    out, v = ss.guarded(_Sess(raw), "lemma \"P\" sorry", lambda: "out", kept=lambda _o: False,
                        ok=lambda _o: False,
                        in_node=lambda _o: not mode)  # the backend's word (IR-60)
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
