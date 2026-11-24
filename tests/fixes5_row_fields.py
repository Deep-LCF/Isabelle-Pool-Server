"""The fifth fix round's C3 row fields, as the server side states them, for the MCP tests
(``BUILDER_BRIEF_ROUND2_FIXES5.md`` C3; owner Q8-4). Not a test module.

Every fill row and every split leaf carries ``tried`` (bool), ``cut_by`` (null, or an end word of
``server/app/services/fill_ends.py`` naming what cut some of the row's work: the row untried, an
untried leaf, a skipped isar retry) and ``final_check_refused`` (bool). The server's own helper
writes them; the LSP reads only them. Until that side is merged, the MCP tests that run the
server's own fill job on fakes get them from here: ``add_row_fields`` sets a field only where the
body lacks it, so once the server writes the fields its own words win and this module changes
nothing (it can then be removed).

The words are derived from what the server writes today (this file is a fake of the server, so it
may read the server's own row texts; the LSP never does): a row ``skipped`` or ``pending`` was not
tried; ``max_total_s`` in an untried row's reason, or ``fill_splits.DEADLINE`` in a tried one's,
is the budget's cut; an untried row's other cut is the job's ``stopped_by`` (``job_error`` for a
job that failed by itself); "the final check of patched_text refused" in a row's reason is the
final check's refusal (``fill_final.drop`` and ``settle``)."""
from __future__ import annotations

from typing import Any, Dict, Optional

import pytest

from server.app.services import fill_final, fill_results, fill_rows
from server.app.services.fill_ends import CheckCause
from server.app.services.fill_splits import DEADLINE, OUTCOME_SKIPPED

UNTRIED = (OUTCOME_SKIPPED, "pending")
REFUSED = "the final check of patched_text refused"
BUDGET = CheckCause.MAX_TOTAL_S.value


def _cut_by(body: Dict[str, Any], row: Dict[str, Any], tried: bool) -> Optional[str]:
    reason = str(row.get("reason") or "")
    if (not tried and BUDGET in reason) or DEADLINE in reason:
        return BUDGET
    if tried:
        return None
    if body.get("stopped_by"):
        return str(body["stopped_by"])
    if body.get("status") == "error":
        return CheckCause.JOB_ERROR.value
    return None


def _fields(body: Dict[str, Any], row: Dict[str, Any]) -> None:
    tried = row.get("outcome") not in UNTRIED
    row.setdefault("tried", tried)
    row.setdefault("cut_by", _cut_by(body, row, tried))
    row.setdefault("final_check_refused", REFUSED in str(row.get("reason") or ""))


def add_row_fields(body: Dict[str, Any]) -> Dict[str, Any]:
    """``body`` (changed in place, and returned) with the C3 fields on every row and leaf that
    lacks them."""
    for row in body.get("results") or []:
        _fields(body, row)
        for leaf in row.get("leaves") or []:
            _fields(body, leaf)
    return body


def set_row(row: Dict[str, Any], **fields: Any) -> Dict[str, Any]:
    """One row's C3 fields as a test states them, where the server has not written them."""
    for key, value in fields.items():
        row.setdefault(key, value)
    return row


def ended_fields(record: Dict[str, Any]) -> Dict[str, Any]:
    """The 404 record of an end (``fill_rows.ended_record``) with the C3 fields: a row the end
    left untried names the end's word (``stopped_by``)."""
    add_row_fields(record)
    for row in record.get("results") or []:
        for part in [row, *(row.get("leaves") or [])]:
            if part.get("tried") is False and part.get("cut_by") is None:
                part["cut_by"] = record.get("stopped_by")
    return record


@pytest.fixture(name="c3_row_fields")
def _c3_row_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's status body and its 404 record carry the C3 fields (see the module)."""
    status_body, ended = fill_results.status_body, fill_rows.ended_record
    monkeypatch.setattr(fill_results, "status_body",
                        lambda *a, **k: add_row_fields(status_body(*a, **k)))
    for mod in (fill_rows, fill_final):
        monkeypatch.setattr(mod, "ended_record", lambda *a, **k: ended_fields(ended(*a, **k)))
