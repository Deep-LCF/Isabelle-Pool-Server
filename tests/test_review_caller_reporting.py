"""The reviewer's pass over the caller-reporting rounds (REVIEW_CALLER_REPORTING.md, CR-2 to
CR-6): the sweep's reset note reaches one answer, worded for it (CR-2); a failed restore and a
failed diagnostic answer with the contract's fields (CR-3, owner: a restore of an unknown
checkpoint is a 404); release says what it cancelled or discarded (CR-4); the lease and id
refusals say what helps (CR-5); a load's reset that never ran is the 504 it is (CR-6)."""

from __future__ import annotations

from typing import Any, Dict, Optional

import pytest
from pydantic import BaseModel

from server.app.api.v1 import outcomes
from server.app.api.v1.deps import require_lease_id
from server.app.api.v1.schemas import API_models
from server.app.core.config import Timeouts
from server.app.errors import (BackendRunningTimeout, BackendTimeout, Retry, SessionLeaseError,
                               SessionNotFound, SessionPoisoned, State)
from server.app.services import kept_runs, strict_steps
from server.app.services.internal_models import SessionExecutionError, SmallStepExecuteResult

from test_kept_runs import _kept_session
from test_memory_api import LEASE, SID, _Manager, _session  # noqa: F401  (harness)
from test_memory_api import api  # noqa: F401  pylint: disable=unused-import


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
    from test_document_sync import _DOC_V1  # pylint: disable=import-outside-toplevel

    s = _swept(monkeypatch)
    out = s.load_document(_DOC_V1, report=True).output
    assert "ISABELLE_KEEP_MAX_S" in out and "this load starts fresh" in out, out
