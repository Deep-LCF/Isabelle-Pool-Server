"""IR-23, IR-29 (round 3 review; SRV-28 reopened; fix round V7).

- IR-23: a step that succeeds and whose post-step subgoal read poisons the session answered
  500 "discarded" while the session stayed in the pool: the `except Exception` around the
  read turned SessionPoisoned into a plain SessionError (reviewer C, `c_srv28_commands.py`).
- IR-29: a poisoned session that outlived a call could be released and handed out again.
- Nit: a fill step whose call poisoned the session was labelled `prover_died`.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, List

import pytest

from server.app.errors import SessionPoisoned
from server.app.sessions import session_manager_helpers
from server.app.fill import fill_sorries
from server.app.gateway.backend_waits import POISONED_TEXT
from server.app.errors import ERROR_KIND_SESSION_POISONED
from server.app.fill.fill_sorries import FillJobs
from server.app.sessions.session_manager import SessionManager
from server.app.sessions.session_class import MemoryAwareSession

from test_memory_api import LEASE, SID, _Backend, _Manager
from test_memory_api import api  # noqa: F401  pylint: disable=unused-import

CLEAN = SimpleNamespace(messages_json=lambda: "[]", statuses_json=lambda: '["ok"]',
                        total_output=lambda: "")


class _ReadPoisons(MemoryAwareSession):
    """The step succeeds; the post-step subgoal read poisons (reviewer C's case)."""

    def step(self, command: str, timeout: Any = None, **_kw: Any) -> Any:  # type: ignore[override]
        return CLEAN

    def open_subgoals(self, timeout: Any = None) -> List[str]:  # type: ignore[override]
        self.poisoned = True
        raise SessionPoisoned(POISONED_TEXT)


def _session(cls: Any = _ReadPoisons, sid: str = SID) -> Any:
    s = cls(session_id=uuid.UUID(sid), session_theories=[], loaded_theories=["x"],
            dependency_key="k", wrapper_theory=None, session_field="HOL", backend=_Backend(),
            task_group="default")
    s.entered_thy = "T"
    return s


def test_ir23_a_poisoned_post_step_read_raises_session_poisoned() -> None:
    with pytest.raises(SessionPoisoned):
        _session().execute_command("lemma x: True")


def test_ir23_the_route_discards_the_session_on_that_call(api: Any) -> None:  # noqa: F811
    mgr = _Manager(_session())
    r = api(mgr).post(f"/api/v1/sessions/{SID}/commands", json={"command": "lemma x: True"},
                      headers=LEASE)
    body = r.json()  # the memory hook sees the poisoning now: its answer, as for a dead prover
    assert body.get("error_kind") == ERROR_KIND_SESSION_POISONED and body["success"] is False, r.text
    assert mgr.discarded  # on this call (before: 500, and discarded only on the next call)


def _manager(*sessions: Any) -> Any:
    mgr = SessionManager.__new__(SessionManager)
    mgr._lock = threading.Lock()  # pylint: disable=protected-access
    mgr._lru = OrderedDict((s.session_id, s) for s in sessions)  # pylint: disable=protected-access
    mgr.idle_timeout, mgr.max_lease_age = 3600.0, 3600.0
    mgr.memory_management_enabled = False
    mgr.gateway = None
    mgr.fill = FillJobs(mgr)  # the pool's fill job registry (no job)
    return mgr


def test_ir29_a_poisoned_session_is_never_handed_out_again() -> None:
    poisoned = _session(MemoryAwareSession, "22222222-2222-2222-2222-222222222222")
    healthy = _session(MemoryAwareSession, "33333333-3333-3333-3333-333333333333")
    mgr = _manager(healthy, poisoned)  # the scan takes the most recent first
    key = mgr.build_dependency_key(None, "HOL")
    poisoned.dependency_key = healthy.dependency_key = key
    poisoned.poisoned = True
    with mgr._lock:  # pylint: disable=protected-access
        got = mgr._find_and_lease_session_locked(lease_id="l1", theories=None, field="HOL")  # pylint: disable=protected-access
    assert got is healthy and not poisoned.leased


def test_ir29_the_sweep_discards_a_released_poisoned_session(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _session(MemoryAwareSession)
    s.poisoned = True
    seen: List[str] = []
    monkeypatch.setattr(session_manager_helpers, "discard_state_unknown",
                        lambda sess, m, why: seen.append(why))
    asyncio.run(_manager(s).cleanup_once())
    assert seen == ["poisoned and released"]


def test_ir29_releasing_a_poisoned_session_discards_it(api: Any) -> None:  # noqa: F811
    s = _session(MemoryAwareSession)

    class _Releasing(_Manager):
        def release_session(self, session_id: Any, lease_id: str) -> bool:
            s.release_lease()
            return True

    mgr = _Releasing(s)
    s.acquire_lease("lease-1")
    s.poisoned = True
    r = api(mgr).post(f"/api/v1/sessions/{SID}/release", headers=LEASE)
    assert r.status_code == 200 and mgr.discarded == [SID], r.text


def test_the_fill_job_names_a_poisoning(monkeypatch: pytest.MonkeyPatch) -> None:
    from test_fill_job import _cmd, _run_job, _Session  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(fill_sorries, "run_with_memory_hooks",
                        lambda call, sess, mgr: (None, ERROR_KIND_SESSION_POISONED))
    _, job = _run_job(_Session({}), [_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=12)],
                      "lemma a: A sorry\n")
    row = job.to_dict()["results"][0]
    assert ERROR_KIND_SESSION_POISONED in job.error and row["outcome"] == "error"  # a sentence (G19)
