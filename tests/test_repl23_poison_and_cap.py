"""REPL-23 (decision D11, with A4): a Py4J network error poisons the session (refused,
discarded, error_kind session_poisoned, next call 404); request timeouts are capped; the
Py4J read timeout is derived from the CONFIGURED budgets and outlasts every one of them."""

from __future__ import annotations

import concurrent.futures
import logging
from types import SimpleNamespace

import py4j.protocol
import pytest
from pydantic import ValidationError
from tests.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401  (fixture)

from server.app.api.v1.schemas.execution_models import (
    ChunkVerifyRequest,
    CommandRequest,
    DocumentLoadRequest,
)
from server.app.api.v1.schemas.fill_models import FillSorriesRequest
from server.app.core.config import Repl, Timeouts
from server.app.errors import SessionPoisoned
from server.app.gateway import backend_waits as bw


def test_the_invariant_every_budget_plus_grace_is_below_the_read_timeout() -> None:
    read = bw.derived_read_timeout_s()
    for name, budget in bw.jvm_budgets_s().items():
        if budget is not None:
            assert budget + Timeouts.BACKEND_GRACE_S < read, name
    assert bw.WATCHDOG_MARGIN_S >= 600  # covers the rows with no JVM budget (header, reset)
    assert read == Timeouts.REQUEST_CAP_S + 2 * Repl.SUBGOALS_TIMEOUT_S + Timeouts.BACKEND_GRACE_S + 600


def test_the_invariant_follows_a_configured_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Timeouts, "SESSION_CREATE", 7200.0, raising=False)
    read = bw.derived_read_timeout_s()
    assert read == 7200.0 + Timeouts.BACKEND_GRACE_S + bw.WATCHDOG_MARGIN_S
    assert 7200.0 + Timeouts.BACKEND_GRACE_S < read


def test_a_low_configured_read_timeout_is_raised_with_a_warning(monkeypatch, caplog) -> None:
    monkeypatch.setattr(Repl, "PY4J_READ_TIMEOUT", 5.0, raising=False)
    with caplog.at_level(logging.WARNING):
        assert bw.effective_read_timeout_s() == bw.derived_read_timeout_s()
    assert "below the derived" in caplog.text


def test_request_timeouts_are_capped() -> None:
    over = Timeouts.REQUEST_CAP_S + 1
    for build in (lambda: CommandRequest(command="by simp", timeout=over),
                  lambda: DocumentLoadRequest(text="theory T imports Main begin", timeout=over),
                  lambda: ChunkVerifyRequest(chunk="lemma x: True by simp", timeout=over),
                  lambda: FillSorriesRequest(text="theory T imports Main begin", load_timeout=over)):
        with pytest.raises(ValidationError):
            build()
    CommandRequest(command="by simp", timeout=Timeouts.REQUEST_CAP_S)  # the cap itself is fine


def test_a_py4j_network_error_poisons_and_refuses() -> None:
    fut: concurrent.futures.Future = concurrent.futures.Future()
    fut.set_exception(py4j.protocol.Py4JNetworkError("Answer from Java side is empty"))
    session = SimpleNamespace(poisoned=False)
    backend = SimpleNamespace(submit=lambda fn: fut)
    with pytest.raises(SessionPoisoned):
        bw.call_backend(backend, "s", lambda: None, timeout=1, session=session)  # type: ignore[arg-type]
    assert session.poisoned is True
    with pytest.raises(SessionPoisoned):  # refused before any submit
        bw.call_backend(SimpleNamespace(submit=lambda fn: pytest.fail("submitted")), "s",
                        lambda: None, timeout=1, session=session)  # type: ignore[arg-type]


def test_the_route_discards_a_poisoned_session_and_the_next_call_is_404(api):  # noqa: F811
    s = _session()

    def boom(*a, **kw):
        s.poisoned = True
        raise SessionPoisoned(bw.POISONED_TEXT)

    s.execute_command = boom  # type: ignore[method-assign]
    mgr = _Manager(s)
    c = api(mgr)
    body = c.post(f"/api/v1/sessions/{SID}/commands", json={"command": "by simp"}, headers=LEASE).json()
    assert body["success"] is False and body["error_kind"] == "session_poisoned"
    assert "state is unknown" in body["error"] and mgr.discarded == [SID]
    nxt = c.post(f"/api/v1/sessions/{SID}/commands", json={"command": "by simp"}, headers=LEASE)
    assert nxt.status_code == 404
