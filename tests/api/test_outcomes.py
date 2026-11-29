"""Every failed step, chunk and document answer states what it left and whether a retry helps
(``api/v1/outcomes.py``)."""

from __future__ import annotations

import importlib
import json
import pkgutil
from types import SimpleNamespace
from typing import Any, Dict, Literal, Optional, get_args, get_origin

import pytest
from pydantic import BaseModel

from server.app.api.v1 import outcomes as oc
from server.app.api.v1 import schemas
from server.app.api.v1.answers import exception_answer
from server.app.api.v1.deps import require_lease_id
from server.app.api.v1.schemas.answer_fields import ANSWER_RETRY
from server.app.errors import (
    BackendRunningTimeout,
    BackendTimeout,
    BigStepTimeCut,
    MemoryPressure,
    PoolExhausted,
    Retry,
    SessionLeaseError,
    SessionNotFound,
    SessionPoisoned,
    State,
    failure_body,
)
from server.app.smallstep.internal_models import SessionExecutionError, SmallStepExecuteResult
from server.app.strict import strict_steps
from tests.memory.test_memory_api import (  # noqa: F401  (harness)
    LEASE,
    SID,
    _Manager,
    _session,
    api,
)

# The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
# failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
# (G27), a load's rejected header says the document was reset (G13), a timeout must be positive
# (G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
# has its state and retry (outcomes.py).


def _r(**kw: Any) -> Any:
    return SimpleNamespace(**{"in_node": False, "inserted": False, "timed_out": False, **kw})


V = SimpleNamespace(rolled_back=False, error=None, error_kind=None)


@pytest.mark.parametrize(
    "result, override, want",
    [
        (_r(), "prover_died", ("discarded", "new_session")),
        (_r(in_node=True, inserted=True), None, ("kept", "change_input")),
        (_r(inserted=True, timed_out=True), None, ("rolled_back", "larger_timeout")),
        (_r(inserted=True), None, ("rolled_back", "change_input")),
        (_r(), None, ("unchanged", "change_input")),
    ],
)
def test_every_failed_step_has_a_state_and_a_retry(result: Any, override: Any, want: Any) -> None:
    assert oc.step_outcome(False, result, override, V) == want
    assert oc.step_outcome(True, result, None, V) == (None, None)


def test_a_chunk_and_a_document_outcome() -> None:
    assert oc.chunk_outcome(False, {"commands": [], "error": "not begun"}, None) == (
        "unchanged",
        "change_input",
    )
    assert oc.chunk_outcome(False, {"commands": [{}], "timed_out": True}, None) == (
        "rolled_back",
        "larger_timeout",
    )
    strict = SimpleNamespace(error="refused")
    assert oc.document_outcome(False, strict, None, {}, False) == ("reset", "change_input")
    assert oc.document_outcome(False, V, None, {"timed_out": True}, True) == (
        "kept",
        "larger_timeout",
    )
    assert oc.document_outcome(False, V, None, {"timed_out": True}, False) == (
        "reset",
        "larger_timeout",
    )
    text = oc.chunk_failure_text({"commands": [{"line": 3, "status": "failed"}]}, "Failed to apply")
    assert text.startswith("line 3: Failed to apply") and "rolled back" in text


# The owner's decisions on isolation round 2's open items (2026-11-20), server side.
#
# R3 (item 3): "it is up to the caller whether to retry, so no automatic retry should be allowed".
# The memory answers (503 ``memory_pressure``, 503 ``pool_full``, 503 ``bigstep_time_cut``) say
# ``retry: unknown`` (a new word: the server cannot tell whether a retry helps; the caller decides
# from the facts) with no ``retry_after_s`` and no ``Retry-After``; the server's own memory re-reads
# before a refusal are gone.
#
# R2 (item 2 (b)): a big-step build that timed out was cut short (503 ``bigstep_time_cut``) only
# when its waits took more than max(1 s, 5 % of the timeout).


def _answer(exc: Any) -> tuple[dict[str, Any], dict[str, str]]:
    resp = exception_answer(exc, "fallback")
    return json.loads(bytes(resp.body)), dict(resp.headers)


# ---- R3: the retry word `unknown`, the memory answers without a wait ---------------------------


def test_r3_the_contract_has_the_word_unknown():
    assert Retry("unknown") is Retry.UNKNOWN
    assert failure_body("x", "d", "unchanged", Retry.UNKNOWN)["retry"] == "unknown"
    assert "unknown" in ANSWER_RETRY


def test_r3_memory_pressure_says_unknown_with_no_wait():
    body, headers = _answer(
        MemoryPressure("no room", facts={"state": "critical", "retry_after_s": 5})
    )
    assert (body["error"], body["retry"]) == ("memory_pressure", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers
    assert body["memory_state"] == "critical"


def test_r3_pool_full_says_unknown_with_no_wait():
    body, headers = _answer(PoolExhausted("the pool is full"))
    assert (body["error"], body["retry"]) == ("pool_full", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers


def test_r3_bigstep_time_cut_says_unknown_with_no_wait():
    body, headers = _answer(BigStepTimeCut("cut", build_s=3.0, waited_s=9.0, timeout_s=12.0))
    assert (body["error"], body["retry"]) == ("bigstep_time_cut", "unknown")
    assert "retry_after_s" not in body and "retry-after" not in headers
    assert body["waited_s"] == 9.0


def test_r3_no_memory_answer_text_prescribes_a_wait():
    """The words a memory refusal carries leave the choice to the caller."""
    import inspect  # noqa: PLC0415

    from server.app.automation import sledgehammer_slots  # noqa: PLC0415
    from server.app.bigstep import build_verify  # noqa: PLC0415
    from server.app.memory import memory_policy  # noqa: PLC0415

    for mod in (memory_policy, sledgehammer_slots, build_verify):
        src = inspect.getsource(mod).lower()
        assert "try again later" not in src, mod.__name__
        assert "retry after {" not in src and "retry_after_s=int(" not in src, mod.__name__


# The reviewer's pass over the caller-reporting rounds (REVIEW_CALLER_REPORTING.md, CR-2 to
# CR-6): the sweep's reset note reaches one answer, worded for it (CR-2); a failed restore and a
# failed diagnostic answer with the contract's fields (CR-3, owner: a restore of an unknown
# checkpoint is a 404); release says what it cancelled or discarded (CR-4); the lease and id
# refusals say what helps (CR-5); a load's reset that never ran is the 504 it is (CR-6).

# ----- CR-3: restore and diagnostic ------------------------------------------------------------


def _contract(body: Dict[str, Any], error: str, state: str, retry: str) -> None:
    assert (body.get("error"), body.get("state"), body.get("retry")) == (error, state, retry), body
    assert body.get("detail"), body


def test_cr3_restoring_an_unknown_checkpoint_is_a_404_through_the_contract(api) -> None:  # noqa: F811
    r = api(_Manager(_session())).post(
        f"/api/v1/sessions/{SID}/checkpoints/7/restore", headers=LEASE
    )
    assert r.status_code == 404, r.text
    _contract(r.json(), "checkpoint_unknown", "unchanged", "never")
    assert "checkpoint 7" in r.json()["detail"]


def test_cr3_a_restore_the_backend_failed_says_the_state_is_unknown(api) -> None:  # noqa: F811
    sess = _session()
    sess.restore_checkpoint = lambda cp, **kw: SessionExecutionError(
        error="boom", execution_time=0.0
    )
    r = api(_Manager(sess)).post(f"/api/v1/sessions/{SID}/checkpoints/3/restore", headers=LEASE)
    assert r.status_code == 502, r.text
    _contract(r.json(), "backend_error", "unknown", "check_state")


def test_cr3_a_restore_that_applied_still_answers_success(api) -> None:  # noqa: F811
    sess = _session()
    sess.restore_checkpoint = lambda cp, **kw: True
    r = api(_Manager(sess)).post(f"/api/v1/sessions/{SID}/checkpoints/3/restore", headers=LEASE)
    assert r.status_code == 200 and r.json()["success"] is True, r.text


@pytest.mark.parametrize("timed_out, retry", [(False, "change_input"), (True, "larger_timeout")])
def test_cr3_a_failed_diagnostic_says_nothing_changed_and_what_helps(
    api,  # noqa: F811
    timed_out: bool,
    retry: str,
) -> None:
    sess = _session()
    sess.run_diagnostic = lambda cmd, timeout: SmallStepExecuteResult(
        success=False,
        output=None,
        error='Undefined fact: "nope"',
        subgoals=[],
        execution_time=0.1,
        timed_out=timed_out,
    )
    r = api(_Manager(sess)).post(
        f"/api/v1/sessions/{SID}/diagnostic", json={"command": "thm nope"}, headers=LEASE
    )
    body = r.json()
    assert r.status_code == 200 and body["success"] is False, r.text
    assert (body["state"], body["retry"]) == ("unchanged", retry), body


def _models() -> Dict[str, type]:
    """Every request and response model, of every schema module."""
    found: Dict[str, type] = {}
    for info in pkgutil.iter_modules(schemas.__path__):
        module = importlib.import_module(f"{schemas.__name__}.{info.name}")
        found.update(
            {
                n: c
                for n, c in vars(module).items()
                if isinstance(c, type) and issubclass(c, BaseModel) and c is not BaseModel
            }
        )
    return found


def _can_fail(field: Any) -> bool:
    """A ``success`` that can be false: not ``Literal[True]`` (a route whose every failure is a
    4xx or 5xx answer)."""
    return not (get_origin(field.annotation) is Literal and get_args(field.annotation) == (True,))


def test_cr3_every_answer_that_can_report_a_failure_says_why() -> None:
    """The guard on 2xx answers: a model with ``success`` or ``found`` has ``error``; one with
    ``success`` (a call that runs or changes something) also has ``state`` and ``retry``. A
    ``success`` that is always true reports no failure: its route answers each with a failure
    answer."""
    for name, model in _models().items():
        fields = model.model_fields
        can_fail = "success" in fields and _can_fail(fields["success"])
        if can_fail or "found" in fields:
            assert "error" in fields, name
        if can_fail:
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
        f"/api/v1/sessions/{SID}", headers=LEASE
    )
    body = r.json()
    assert r.status_code == 409 and body["error"] == "session_busy", r.text
    assert (
        "fill job was cancelled" in body["detail"] and body["fill_job"]["status"] == "cancelled"
    ), body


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


@pytest.mark.parametrize(
    "exc, unrun_safe",
    [
        (BackendRunningTimeout("ran past its wait"), True),  # it may have reset: unknown
        (BackendTimeout("not run"), False),  # the strict reset must happen
        (RuntimeError("boom"), True),
    ],
)
def test_cr6_every_other_reset_failure_still_discards(exc: BaseException, unrun_safe: bool) -> None:
    s = _Sess(exc)
    with pytest.raises(SessionPoisoned):
        strict_steps.reset_document(s, "a reset", unrun_safe=unrun_safe)
    assert s.poisoned and not s.reset_done
