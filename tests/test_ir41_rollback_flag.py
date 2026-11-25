"""Round 3 review IR-41: only the step route (in the strict mode, O15 (a)) and the header step
(in both modes: a rejected header inserts nothing, Bug 55; audit F14) ask the backend to roll a
failed step back; a document load keeps Isabelle's errors (Q1)."""

from __future__ import annotations

import uuid
from typing import Any, List, Tuple

import pytest

from server.app.core.config import Server
from server.app.smallstep.session import _Isabelle_Session
from tests.test_readonly_mode_server_prep import _CLEAN, _FakeBackend, _FakeRaw


class _Raw(_FakeRaw):
    def __init__(self) -> None:
        super().__init__()
        self.flags: List[Tuple[str, bool]] = []

    def step(self, text: str, budget_ms: Any = None, rollback_failed: bool = False) -> Any:
        self.flags.append((text, rollback_failed))
        return _CLEAN


def _session() -> _Isabelle_Session:
    backend = _FakeBackend()
    backend.raw = _Raw()
    return _Isabelle_Session(session_id=uuid.uuid4(), session_theories=[],
                             session_field="HOL", backend=backend)


@pytest.mark.parametrize("strict", [True, False])
def test_the_rollback_flag_goes_to_steps_only(monkeypatch: pytest.MonkeyPatch, strict: bool) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", not strict)
    s = _session()
    s.load_document("lemma True by simp", thy_name="Scratch", imports=["Main"], report=False)
    flags = s.backend.raw.flags
    assert flags[0][0].startswith("theory Scratch") and flags[0][1] is True  # the header step
    assert flags[1] == ("lemma True by simp", False)  # the document body keeps its errors
    s.execute_command("lemma t: True by simp", timeout=5.0)
    assert flags[2] == ("lemma t: True by simp", strict)  # the step route: O15 (a)
