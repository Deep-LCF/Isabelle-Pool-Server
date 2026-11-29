"""A Py4J network error poisons the session (``gateway/backend_waits.py``): the call is refused and
every route, the sweep and the release discard the session, which is never handed out again."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from types import SimpleNamespace
from typing import Any, List

import py4j.protocol
import pytest

from server.app.errors import ERROR_KIND_SESSION_POISONED, SessionPoisoned
from server.app.gateway import backend_waits as bw
from server.app.gateway.backend_waits import discard_if_poisoned
from server.app.main import app

from tests.memory.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401  (fixture)


# REPL-23 (decision D11, with A4): a Py4J network error poisons the session (refused,
# discarded, error_kind session_poisoned, next call 404); request timeouts are capped; the
# Py4J read timeout is derived from the CONFIGURED budgets and outlasts every one of them.


def test_a_py4j_network_error_poisons_and_refuses() -> None:
    fut: concurrent.futures.Future = concurrent.futures.Future()
    fut.set_exception(py4j.protocol.Py4JNetworkError("Answer from Java side is empty"))
    session = SimpleNamespace(poisoned=False)
    backend = SimpleNamespace(submit=lambda fn: fut)
    with pytest.raises(SessionPoisoned):
        bw.call_backend(backend, "s", lambda: None, timeout=1, session=session)  # type: ignore[arg-type]
    assert session.poisoned is True
    with pytest.raises(SessionPoisoned):  # refused before any submit
        bw.call_backend(
            SimpleNamespace(submit=lambda fn: pytest.fail("submitted")),
            "s",
            lambda: None,
            timeout=1,
            session=session,
        )  # type: ignore[arg-type]


def test_the_route_discards_a_poisoned_session_and_the_next_call_is_404(api):  # noqa: F811
    s = _session()

    def boom(*a, **kw):
        s.poisoned = True
        raise SessionPoisoned(bw.POISONED_TEXT)

    s.execute_command = boom  # type: ignore[method-assign]
    mgr = _Manager(s)
    c = api(mgr)
    body = c.post(
        f"/api/v1/sessions/{SID}/commands", json={"command": "by simp"}, headers=LEASE
    ).json()
    assert body["success"] is False and body["error_kind"] == "session_poisoned"
    assert "state is unknown" in body["error"] and mgr.discarded == [SID]
    nxt = c.post(f"/api/v1/sessions/{SID}/commands", json={"command": "by simp"}, headers=LEASE)
    assert nxt.status_code == 404


# SRV-28 (round 3, U7; IR-8): a poisoned session (a Py4J network error during a call,
# REPL-23) is discarded whichever route meets the error, and the answer says why: 404 with
# ``error_kind: session_poisoned``. Before, only the routes with the memory hooks discarded;
# elsewhere the caller got 404 "discarded" while the session stayed in the pool. The callers
# without a request (the fill job, a fill sibling, the kept-run sweep) discard too.

READ_ROUTES = [
    ("get", "state", None),
    ("get", "subgoals", None),
    ("get", "facts/local", None),
    ("get", "facts/global", None),
    ("get", "source", None),
    ("post", "checkpoints", {}),
    ("post", "checkpoints/1/restore", {}),
    ("post", "rollback", {}),
    ("post", "diagnostic", {"command": "thm refl"}),
    ("get", "goals?line=1", None),
    ("get", "hover?line=1&col=1", None),
    ("get", "command_at_line?line=1", None),
]


def _network_error(_fn: Any) -> "concurrent.futures.Future[Any]":
    fut: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
    fut.set_exception(py4j.protocol.Py4JNetworkError("connection gone"))
    return fut


def _poisoning_session() -> Any:
    sess = _session()
    sess.backend.submit = _network_error  # the call itself poisons the session (REPL-23)
    sess.checkpoints[1] = 0.0  # so the restore reaches the backend
    return sess


@pytest.mark.parametrize("method,tail,body", READ_ROUTES, ids=[r[1] for r in READ_ROUTES])
def test_every_route_discards_a_session_its_call_poisoned(
    api,
    monkeypatch,  # noqa: F811
    method: str,
    tail: str,
    body: Any,
) -> None:
    manager = _Manager(_poisoning_session())
    monkeypatch.setattr(app.state, "session_manager", manager, raising=False)
    client = api(manager)
    url = f"/api/v1/sessions/{SID}/{tail}"
    r = (
        client.get(url, headers=LEASE)
        if method == "get"
        else client.post(url, json=body, headers=LEASE)
    )
    assert r.status_code == 404, r.text
    assert r.json().get("error_kind") == ERROR_KIND_SESSION_POISONED, r.text
    assert manager.discarded == [SID]


def test_a_session_poisoned_earlier_answers_session_poisoned(api, monkeypatch) -> None:  # noqa: F811
    sess = _session()
    sess.poisoned = True
    manager = _Manager(sess)
    monkeypatch.setattr(app.state, "session_manager", manager, raising=False)
    r = api(manager).get(f"/api/v1/sessions/{SID}/source", headers=LEASE)
    assert r.status_code == 404 and r.json().get("error_kind") == ERROR_KIND_SESSION_POISONED
    assert manager.discarded == [SID]


def test_the_tip_sledgehammer_names_the_poisoning(api, monkeypatch) -> None:  # noqa: F811
    manager = _Manager(_poisoning_session())
    monkeypatch.setattr(app.state, "session_manager", manager, raising=False)
    r = api(manager).post(
        f"/api/v1/sessions/{SID}/sledgehammer", json={"timeout_s": 1}, headers=LEASE
    )
    body = r.json()
    assert body["success"] is False and "state is unknown" in body["raw_output"], body
    assert manager.discarded == [SID]


class _Discards:
    gateway = None  # the pool's gateway JVM: none in this fake

    def __init__(self) -> None:
        self.discarded: List[str] = []

    def discard_dead(self, session_id: Any, reason: str = "prover_died") -> bool:
        self.discarded.append(f"{session_id}:{reason}")
        return True


def test_callers_without_a_request_discard_a_poisoned_session() -> None:
    sess, manager = _session(), _Discards()
    assert discard_if_poisoned(SessionPoisoned("x"), sess, manager, "fill job") is True
    assert manager.discarded == [f"{SID}:{ERROR_KIND_SESSION_POISONED}"]
    assert discard_if_poisoned(RuntimeError("other"), sess, manager, "fill job") is False
    assert len(manager.discarded) == 1


def test_the_kept_run_sweep_discards_a_poisoned_session(monkeypatch) -> None:
    """The sweep resets an overdue kept run under the lock; a poisoned reset used to be
    logged and retried every sweep (IR-8 via A7)."""
    from server.app.sessions import sweep  # pylint: disable=import-outside-toplevel
    from server.app.sessions.session_manager import SessionManager  # pylint: disable=import-outside-toplevel
    from server.app.smallstep import kept_runs  # pylint: disable=import-outside-toplevel

    sess, seen = _session(), []

    def _poisoned_stop(_s: Any) -> bool:
        raise SessionPoisoned("x")

    monkeypatch.setattr(kept_runs, "overdue", lambda s, now=None: True)
    monkeypatch.setattr(kept_runs, "stop_kept_run", _poisoned_stop)
    monkeypatch.setattr(
        sweep,
        "discard_if_poisoned",
        lambda exc, s, m, why: seen.append((type(exc).__name__, why)) or True,
    )
    helper = SessionManager()
    helper._lru = {sess.session_id: sess}  # pylint: disable=protected-access
    asyncio.run(helper.sweep._stop_overdue_kept_runs(0.0))  # pylint: disable=protected-access
    assert seen == [("SessionPoisoned", "kept-run reset")]
