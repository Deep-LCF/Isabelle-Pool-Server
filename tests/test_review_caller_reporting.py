"""The reviewer's pass over the caller-reporting rounds (REVIEW_CALLER_REPORTING.md, CR-2 to
CR-6): the sweep's reset note reaches one answer, worded for it (CR-2); a failed restore and a
failed diagnostic answer with the contract's fields (CR-3, owner: a restore of an unknown
checkpoint is a 404); release says what it cancelled or discarded (CR-4); the lease and id
refusals say what helps (CR-5); a load's reset that never ran is the 504 it is (CR-6)."""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any, Dict, Optional

import pytest
from pydantic import BaseModel

from server.app.api.v1 import outcomes
from server.app.api.v1.deps import require_lease_id
from server.app.api.v1 import schemas
from server.app.core.config import Timeouts
from server.app.errors import (BackendRunningTimeout, BackendTimeout, Retry, SessionLeaseError,
                               SessionNotFound, SessionPoisoned, State)
from server.app.smallstep import kept_runs
from server.app.strict import strict_steps
from server.app.smallstep.internal_models import SessionExecutionError, SmallStepExecuteResult

from tests.smallstep.test_kept_runs import _kept_session
from tests.memory.test_memory_api import LEASE, SID, _Manager, _session  # noqa: F401  (harness)
from tests.memory.test_memory_api import api  # noqa: F401  pylint: disable=unused-import


# ----- CR-2: the sweep's reset note ------------------------------------------------------------

def _swept(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(Timeouts, "KEEP_MAX_S", 20.0)
    s = _kept_session()
    assert kept_runs.stop_kept_run(s) is True
    return s


def test_cr2_a_failed_step_carries_the_reset_once_worded_for_a_step(monkeypatch) -> None:
    s = _swept(monkeypatch)
    note = outcomes.session_note(s, State.KEPT.value, None, None)
    assert note and "ISABELLE_KEEP_MAX_S" in note and "enter the theory again" in note, note
    assert "this load starts fresh" not in note
    assert outcomes.session_note(s, State.KEPT.value, None, None) is None  # once, not until a load


def test_cr2_enter_theory_carries_the_reset_and_clears_it(monkeypatch) -> None:
    s = _swept(monkeypatch)
    note = outcomes.enter_note(s)
    assert note and "ISABELLE_KEEP_MAX_S" in note and "empty document" in note, note
    assert outcomes.enter_note(s) is None
    assert outcomes.session_note(s, State.KEPT.value, None, None) is None


def test_cr2_the_load_still_says_it_starts_fresh(monkeypatch) -> None:
    from tests.smallstep.test_document_sync import _DOC_V1  # pylint: disable=import-outside-toplevel

    s = _swept(monkeypatch)
    out = s.load_document(_DOC_V1, report=True).output
    assert "ISABELLE_KEEP_MAX_S" in out and "this load starts fresh" in out, out


# ----- CR-3: restore and diagnostic ------------------------------------------------------------

def _contract(body: Dict[str, Any], error: str, state: str, retry: str) -> None:
    assert (body.get("error"), body.get("state"), body.get("retry")) == (error, state, retry), body
    assert body.get("detail"), body


def test_cr3_restoring_an_unknown_checkpoint_is_a_404_through_the_contract(api) -> None:  # noqa: F811
    r = api(_Manager(_session())).post(f"/api/v1/sessions/{SID}/checkpoints/7/restore", headers=LEASE)
    assert r.status_code == 404, r.text
    _contract(r.json(), "checkpoint_unknown", "unchanged", "never")
    assert "checkpoint 7" in r.json()["detail"]


def test_cr3_a_restore_the_backend_failed_says_the_state_is_unknown(api) -> None:  # noqa: F811
    sess = _session()
    sess.restore_checkpoint = lambda cp, **kw: SessionExecutionError(error="boom", execution_time=0.0)
    r = api(_Manager(sess)).post(f"/api/v1/sessions/{SID}/checkpoints/3/restore", headers=LEASE)
    assert r.status_code == 502, r.text
    _contract(r.json(), "backend_error", "unknown", "check_state")


def test_cr3_a_restore_that_applied_still_answers_success(api) -> None:  # noqa: F811
    sess = _session()
    sess.restore_checkpoint = lambda cp, **kw: True
    r = api(_Manager(sess)).post(f"/api/v1/sessions/{SID}/checkpoints/3/restore", headers=LEASE)
    assert r.status_code == 200 and r.json()["success"] is True, r.text


@pytest.mark.parametrize("timed_out, retry", [(False, "change_input"), (True, "larger_timeout")])
def test_cr3_a_failed_diagnostic_says_nothing_changed_and_what_helps(api, timed_out: bool,  # noqa: F811
                                                                     retry: str) -> None:
    sess = _session()
    sess.run_diagnostic = lambda cmd, timeout: SmallStepExecuteResult(
        success=False, output=None, error="Undefined fact: \"nope\"", subgoals=[],
        execution_time=0.1, timed_out=timed_out)
    r = api(_Manager(sess)).post(f"/api/v1/sessions/{SID}/diagnostic", json={"command": "thm nope"},
                                 headers=LEASE)
    body = r.json()
    assert r.status_code == 200 and body["success"] is False, r.text
    assert (body["state"], body["retry"]) == ("unchanged", retry), body


def _models() -> Dict[str, type]:
    """Every request and response model, of every schema module."""
    found: Dict[str, type] = {}
    for info in pkgutil.iter_modules(schemas.__path__):
        module = importlib.import_module(f"{schemas.__name__}.{info.name}")
        found.update({n: c for n, c in vars(module).items()
                      if isinstance(c, type) and issubclass(c, BaseModel) and c is not BaseModel})
    return found


def test_cr3_every_answer_that_can_report_a_failure_says_why() -> None:
    """The guard on 2xx answers: a model with ``success`` or ``found`` has ``error``; one with
    ``success`` (a call that runs or changes something) also has ``state`` and ``retry``."""
    for name, model in _models().items():
        fields = model.model_fields
        if "success" in fields or "found" in fields:
            assert "error" in fields, name
        if "success" in fields:
            assert {"state", "retry"} <= set(fields), name


# ----- CR-4: release ---------------------------------------------------------------------------

class _Releasing(_Manager):
    def __init__(self, session: Any, job: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(session)
        self.job = job

    def release_session(self, session_id: Any, lease_id: str) -> bool:
        self.session.release_lease()
        return True

    async def cancel_job(self, session_id: Any, session: Any = None, **_kw: Any) -> bool:
        if self.job is None:
            return False
        self.job["status"] = "cancelled"
        return True

    def fill_status(self, session_id: Any) -> Optional[Dict[str, Any]]:
        return self.job

    def close_session(self, session_id: Any, **kw: Any) -> bool:
        return True


def test_cr4_release_reports_the_fill_job_it_cancelled(api) -> None:  # noqa: F811
    job = {"status": "running", "filled": 1, "results": [{"outcome": "proved"}]}
    r = api(_Releasing(_session(), job)).post(f"/api/v1/sessions/{SID}/release", headers=LEASE)
    body = r.json()
    assert r.status_code == 200 and body["success"] is True, r.text
    assert body["fill_job"]["status"] == "cancelled" and body["fill_job"]["filled"] == 1, body
    assert "cancelled" in body["note"], body


def test_cr4_release_of_a_poisoned_session_says_it_was_discarded(api) -> None:  # noqa: F811
    sess = _session()
    sess.acquire_lease("lease-1")
    sess.poisoned = True
    mgr = _Releasing(sess)
    r = api(mgr).post(f"/api/v1/sessions/{SID}/release", headers=LEASE)
    body = r.json()
    assert r.status_code == 200 and mgr.discarded == [SID], r.text
    assert "discarded" in body["note"] and "new session" in body["note"], body
    assert "fill_job" not in body


def test_cr4_close_reports_the_fill_job_it_cancelled(api) -> None:  # noqa: F811
    job = {"status": "running", "filled": 0, "results": []}
    r = api(_Releasing(_session(), job)).delete(f"/api/v1/sessions/{SID}", headers=LEASE)
    body = r.json()
    assert r.status_code == 200 and body["fill_job"]["status"] == "cancelled", r.text
    assert "cancelled" in body["note"], body


def test_cr4_a_close_still_busy_after_cancelling_says_the_job_was_cancelled(api) -> None:  # noqa: F811
    from server.app.errors import SessionBusyError  # pylint: disable=import-outside-toplevel

    class _Busy(_Releasing):
        def close_session(self, session_id: Any, **kw: Any) -> bool:
            raise SessionBusyError("Session is busy and cannot be closed")

    r = api(_Busy(_session(), {"status": "running", "filled": 0})).delete(
        f"/api/v1/sessions/{SID}", headers=LEASE)
    body = r.json()
    assert r.status_code == 409 and body["error"] == "session_busy", r.text
    assert "fill job was cancelled" in body["detail"] and body["fill_job"]["status"] == "cancelled", body


def test_cr4_a_plain_release_says_nothing_more(api) -> None:  # noqa: F811
    r = api(_Releasing(_session())).post(f"/api/v1/sessions/{SID}/release", headers=LEASE)
    assert r.json() == {"success": True, "session_id": SID}, r.text


# ----- CR-5: lease and id refusals -------------------------------------------------------------

def test_cr5_a_missing_lease_header_says_send_it() -> None:
    with pytest.raises(SessionLeaseError) as exc:
        require_lease_id(None)
    assert exc.value.retry == Retry.CHANGE_INPUT and "X-Lease-Id" in str(exc.value)


def test_cr5_the_session_s_lease_refusals_say_what_helps() -> None:
    s = _session()
    with pytest.raises(SessionLeaseError) as exc:
        s.require_lease("lease-1")  # not leased (released, or never)
    assert exc.value.retry == Retry.NEW_SESSION
    s.acquire_lease("lease-1")
    with pytest.raises(SessionLeaseError) as exc:
        s.require_lease(None)
    assert exc.value.retry == Retry.CHANGE_INPUT
    with pytest.raises(SessionLeaseError) as exc:
        s.require_lease("someone-else")
    assert exc.value.retry == Retry.NEVER
    with pytest.raises(SessionLeaseError) as exc:
        s.acquire_lease("lease-2")
    assert "lease-1" not in str(exc.value)  # never another client's lease id


def test_cr5_a_bad_session_id_names_no_internal_function() -> None:
    from server.app.sessions.session_manager import SessionManager  # pylint: disable=import-outside-toplevel

    with pytest.raises(SessionNotFound) as exc:
        SessionManager()._normalize_session_id("not-a-uuid")
    assert "server.app" not in str(exc.value) and "not-a-uuid" in str(exc.value)


# ----- CR-6: the load's reset ------------------------------------------------------------------

class _Sess:
    def __init__(self, exc: BaseException) -> None:
        self.exc, self.poisoned, self.reset_done = exc, False, False

    def _call_backend(self, fn: Any, timeout: float) -> Any:
        raise self.exc

    def _reset_bookkeeping(self) -> None:
        self.reset_done = True


def test_cr6_a_load_s_reset_that_never_ran_is_a_plain_timeout() -> None:
    s = _Sess(BackendTimeout("waited behind a running call; not run"))
    with pytest.raises(BackendTimeout) as exc:
        strict_steps.reset_document(s, "the load's reset", unrun_safe=True)
    assert not isinstance(exc.value, SessionPoisoned) and not s.poisoned


@pytest.mark.parametrize("exc, unrun_safe", [
    (BackendRunningTimeout("ran past its wait"), True),   # it may have reset: unknown
    (BackendTimeout("not run"), False),                     # the strict reset must happen
    (RuntimeError("boom"), True),
])
def test_cr6_every_other_reset_failure_still_discards(exc: BaseException, unrun_safe: bool) -> None:
    s = _Sess(exc)
    with pytest.raises(SessionPoisoned):
        strict_steps.reset_document(s, "a reset", unrun_safe=unrun_safe)
    assert s.poisoned and not s.reset_done
