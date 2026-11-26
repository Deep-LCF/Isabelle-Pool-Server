"""The prover-end state's organisation (CLAUDE.md, "Code organisation"): every session keeps its
prover's end state as a required typed field, so a session without it is refused, never served a
throwaway state; a gateway end marks a fill job through the one place that reads the job's
record (``services.reap.ended_job``), with no cross-reference of the fill mixin on the manager's
helpers."""
from __future__ import annotations

import uuid
from typing import Any, List

import pytest

from server.app.memory import memory_hooks
from server.app.services.session_manager_helpers import SessionManagerHelpersMixin


class _NoState:
    """A session fake that keeps no prover end state."""

    session_id = uuid.uuid4()


class _Mgr:
    gateway = None  # the pool's gateway JVM: none in this fake

    def __init__(self) -> None:
        self.discarded: List[Any] = []

    def discard_dead(self, sid: Any, reason: str = "prover_died") -> bool:
        self.discarded.append(sid)
        return True


def test_a_session_without_its_prover_state_is_refused() -> None:
    with pytest.raises(AttributeError):
        memory_hooks.run_with_memory_hooks(lambda: "x", _NoState(), _Mgr())
    with pytest.raises(AttributeError):
        memory_hooks.window(_NoState())


def test_the_helpers_declare_no_fill_cross_reference() -> None:
    assert "mark_job_memory_error" not in vars(SessionManagerHelpersMixin).get(
        "__annotations__", {})
