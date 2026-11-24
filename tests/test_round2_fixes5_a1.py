"""Fifth fix round A1 (SORRY6-2), as the replacement round left it: the client's fill docs point to
the one known-limits list (``client.fill_limits``, CONTRACT §5) and keep no copy. The fifth round's
record tests of SORRY6-1 went with the old harness record (round 2 fixes6 A6): under design A a
failed proof reads "could not be read" on a row and ``cannot_be_read`` on a lemma, as Isabelle
shows it.
"""
from __future__ import annotations

import inspect

from client.execution import ExecutionMixin


def test_sorry6_2_the_client_points_to_the_one_list_and_keeps_no_copy() -> None:
    """The client's fill docs point to the one known-limits list (CONTRACT §5) and name no field
    the replacement round removed (round 2 fixes6 A3)."""
    doc = inspect.getdoc(ExecutionMixin.fill_sorries) or ""
    flat = " ".join(doc.split())
    assert "Known limits, not seen" not in flat  # no second list
    assert "client.fill_limits.FILL_CHECK_LIMITS" in flat
    status = " ".join((inspect.getdoc(ExecutionMixin.fill_status) or "").split())
    for gone in ("lemma_rests_on", "depends_on", "may_rest_on", "awaiting_check"):
        assert gone not in flat and gone not in status, gone
