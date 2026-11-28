"""Every failed step, chunk and document answer states what it left and whether a retry helps
(``api/v1/outcomes.py``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from server.app.api.v1 import outcomes as oc


# The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
# failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
# (G27), a load's rejected header says the document was reset (G13), a timeout must be positive
# (G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
# has its state and retry (outcomes.py).

def _r(**kw: Any) -> Any:
    return SimpleNamespace(**{"in_node": False, "inserted": False, "timed_out": False, **kw})


V = SimpleNamespace(rolled_back=False, error=None, error_kind=None)


@pytest.mark.parametrize("result, override, want", [
    (_r(), "prover_died", ("discarded", "new_session")),
    (_r(in_node=True, inserted=True), None, ("kept", "change_input")),
    (_r(inserted=True, timed_out=True), None, ("rolled_back", "larger_timeout")),
    (_r(inserted=True), None, ("rolled_back", "change_input")),
    (_r(), None, ("unchanged", "change_input")),
])
def test_every_failed_step_has_a_state_and_a_retry(result: Any, override: Any, want: Any) -> None:
    assert oc.step_outcome(False, result, override, V) == want
    assert oc.step_outcome(True, result, None, V) == (None, None)


def test_a_chunk_and_a_document_outcome() -> None:
    assert oc.chunk_outcome(False, {"commands": [], "error": "not begun"}, None) == ("unchanged", "change_input")
    assert oc.chunk_outcome(False, {"commands": [{}], "timed_out": True}, None) == ("rolled_back", "larger_timeout")
    strict = SimpleNamespace(error="refused")
    assert oc.document_outcome(False, strict, None, {}, False) == ("reset", "change_input")
    assert oc.document_outcome(False, V, None, {"timed_out": True}, True) == ("kept", "larger_timeout")
    assert oc.document_outcome(False, V, None, {"timed_out": True}, False) == ("reset", "larger_timeout")
    text = oc.chunk_failure_text({"commands": [{"line": 3, "status": "failed"}]}, "Failed to apply")
    assert text.startswith("line 3: Failed to apply") and "rolled back" in text
